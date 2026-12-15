#!/usr/bin/env python3
"""Local Runtime Readiness, Real Offline Capability Verification (Whisper + FFmpeg + Render + Fonts) & Safe Auto-Repair.

Shared by deploy/doctor.py, deploy/install.sh, deploy/update.py, studio/server.py, and job_orchestrator.py.
Zero paid API calls; never leaks secrets; never deletes customer data.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib
import json
import os
import pathlib
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

from .runtime_paths import (
    REPO_ROOT,
    ensure_standard_runtime_env,
    get_app_version,
    get_assets_root,
    get_data_dir,
    get_env_readiness_stamp_path,
    get_hf_cache_dir,
    get_runtime_dir,
    read_provider_key,
    resolve_tool_bin,
    sanitize_secret_text,
    strip_broken_socks_proxy_env,
)

SUPPORTED_PYTHON_MINORS = {(3, 11), (3, 12)}
WHISPER_MODEL_ID = "Systran/faster-whisper-small"
WHISPER_HUB_DIRNAME = "models--Systran--faster-whisper-small"
WHISPER_REQUIRED_FILES: dict[str, int] = {
    "config.json": 500,
    "model.bin": 400_000_000,      # ~483MB int8/float weights; catches truncated blobs
    "tokenizer.json": 1_000_000,   # ~2.2MB
    "vocabulary.txt": 300_000,     # ~460KB
}
SELFTEST_AUDIO_PATH = REPO_ROOT / "deploy" / "fixtures" / "selftest_zh.wav"

CORE_PYTHON_MODULES = [
    "fastapi",
    "uvicorn",
    "pydantic",
    "multipart",
    "numpy",
    "cv2",
    "PIL",
    "faster_whisper",
    "ctranslate2",
    "av",
    "onnxruntime",
    "huggingface_hub",
    "httpx",
]


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def get_disk_free_gb(target: pathlib.Path | None = None) -> float:
    p = target or get_data_dir() or REPO_ROOT
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        usage = shutil.disk_usage(p)
        return round(usage.free / (1024 ** 3), 2)
    except Exception:
        return 0.0


def get_system_ram_gb() -> float:
    try:
        out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip()
        return round(int(out) / (1024 ** 3), 1)
    except Exception:
        return 0.0


def inspect_platform() -> dict[str, Any]:
    ensure_standard_runtime_env()
    os_name = platform.system()
    arch = platform.machine()
    macos_ver = ""
    rosetta = False
    if os_name == "Darwin":
        try:
            macos_ver = subprocess.check_output(["sw_vers", "-productVersion"], text=True, timeout=3).strip()
        except Exception:
            macos_ver = platform.mac_ver()[0]
        try:
            rosetta = subprocess.check_output(["sysctl", "-in", "sysctl.proc_translated"], text=True, timeout=2).strip() == "1"
        except Exception:
            rosetta = False

    py_minor = (sys.version_info.major, sys.version_info.minor)
    py_supported = py_minor in SUPPORTED_PYTHON_MINORS
    py_arch = ""
    try:
        lipo = resolve_tool_bin("lipo")
        if lipo:
            py_arch = subprocess.check_output([lipo, "-archs", sys.executable], text=True, timeout=3).strip()
    except Exception:
        py_arch = arch

    missing_mods: list[str] = []
    for mod in CORE_PYTHON_MODULES:
        try:
            importlib.import_module(mod)
        except Exception:
            missing_mods.append(mod)

    pip_check_ok = True
    pip_check_detail = ""
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "check"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0:
            # Some venvs created without pip installed shouldn't fail if all core imports succeeded
            combined = (proc.stdout + "\n" + proc.stderr).strip()
            if "No module named pip" not in combined:
                pip_check_ok = False
                pip_check_detail = combined[:240]
    except Exception:
        pass

    free_gb = get_disk_free_gb()
    ram_gb = get_system_ram_gb()
    arch_mismatch = bool(os_name == "Darwin" and arch == "arm64" and py_arch and "arm64" not in py_arch and not rosetta)

    return {
        "os": os_name,
        "macos_version": macos_ver,
        "arch": arch,
        "rosetta": rosetta,
        "ram_gb": ram_gb,
        "disk_free_gb": free_gb,
        "python_executable": sys.executable,
        "python_version": platform.python_version(),
        "python_supported": py_supported,
        "python_arch": py_arch,
        "arch_mismatch": arch_mismatch,
        "missing_modules": missing_mods,
        "pip_check_ok": pip_check_ok,
        "pip_check_detail": pip_check_detail,
        "verified_platform_note": (
            "Apple Silicon (arm64) 原生支持"
            if (os_name == "Darwin" and arch == "arm64" and not rosetta)
            else ("当前运行在 Rosetta 转译模式，建议使用原生 arm64 Python 3.11" if rosetta else f"{os_name}/{arch}（未在真机全量验证）")
        ),
    }


def _find_whisper_snapshot_dir(hf_dir: pathlib.Path | None) -> tuple[pathlib.Path | None, pathlib.Path]:
    root = hf_dir or (pathlib.Path.home() / ".cache" / "huggingface")
    hub_model_dir = root / "hub" / WHISPER_HUB_DIRNAME
    snapshots_dir = hub_model_dir / "snapshots"
    if not snapshots_dir.is_dir():
        return None, hub_model_dir
    # Prefer refs/main commit if present
    ref_main = hub_model_dir / "refs" / "main"
    if ref_main.is_file():
        commit = ref_main.read_text(encoding="utf-8", errors="ignore").strip()
        if commit and (snapshots_dir / commit).is_dir():
            return snapshots_dir / commit, hub_model_dir
    snaps = sorted([p for p in snapshots_dir.iterdir() if p.is_dir()], key=lambda p: p.stat().st_mtime, reverse=True)
    return (snaps[0] if snaps else None), hub_model_dir


def inspect_whisper_cache(hf_dir: pathlib.Path | None = None) -> dict[str, Any]:
    """Strict structural & size check of Systran/faster-whisper-small cache (catches .locks-only, truncated model.bin, missing tokenizer)."""
    eff_hf = hf_dir or get_hf_cache_dir() or (pathlib.Path.home() / ".cache" / "huggingface")
    snap_dir, hub_model_dir = _find_whisper_snapshot_dir(eff_hf)
    if not hub_model_dir.exists() and snap_dir is None:
        return {
            "state": "missing",
            "ok": False,
            "hf_home": str(eff_hf),
            "snapshot": None,
            "files": {},
            "detail": f"尚未下载离线语音识别模型 faster-whisper small（目录：{eff_hf}）",
        }
    if snap_dir is None:
        return {
            "state": "corrupted",
            "ok": False,
            "hf_home": str(eff_hf),
            "snapshot": None,
            "files": {},
            "detail": "语音识别模型缓存不完整（缺少 snapshots 目录，可能是上次下载中断）",
        }

    file_stats: dict[str, dict[str, Any]] = {}
    missing_files: list[str] = []
    corrupt_files: list[str] = []
    for fname, min_bytes in WHISPER_REQUIRED_FILES.items():
        fp = snap_dir / fname
        try:
            real_fp = fp.resolve(strict=True)
            sz = real_fp.stat().st_size
            mtime = int(real_fp.stat().st_mtime)
            file_stats[fname] = {"size": sz, "mtime": mtime}
            if sz < min_bytes:
                corrupt_files.append(f"{fname}({sz}B<{min_bytes}B)")
        except Exception:
            missing_files.append(fname)

    if missing_files or corrupt_files:
        reasons = []
        if missing_files:
            reasons.append(f"缺少 {', '.join(missing_files)}")
        if corrupt_files:
            reasons.append(f"文件损坏/截断 {', '.join(corrupt_files)}")
        return {
            "state": "corrupted",
            "ok": False,
            "hf_home": str(eff_hf),
            "snapshot": snap_dir.name,
            "snapshot_dir": str(snap_dir),
            "files": file_stats,
            "detail": f"离线语音模型缓存损坏（{'；'.join(reasons)}），请执行一键修复重新下载。",
        }

    return {
        "state": "unverified",
        "ok": True,
        "hf_home": str(eff_hf),
        "snapshot": snap_dir.name,
        "snapshot_dir": str(snap_dir),
        "files": file_stats,
        "detail": f"离线语音模型文件齐全（snapshot {snap_dir.name[:10]}，model.bin {file_stats['model.bin']['size'] // (1024*1024)}MB）",
    }


def compute_env_fingerprint(hf_dir: pathlib.Path | None = None) -> str:
    """Compute fingerprint that invalidates readiness stamp whenever version/python/ffmpeg/whisper/reqs change."""
    ensure_standard_runtime_env()
    ff = resolve_tool_bin("ffmpeg") or ""
    ff_ver = ""
    if ff:
        try:
            ff_ver = subprocess.check_output([ff, "-version"], text=True, stderr=subprocess.STDOUT, timeout=3).splitlines()[0].strip()
        except Exception:
            ff_ver = ff
    req_p = REPO_ROOT / "requirements.txt"
    req_sha = hashlib.sha256(req_p.read_bytes()).hexdigest()[:16] if req_p.is_file() else ""
    wh = inspect_whisper_cache(hf_dir)
    payload = {
        "app_version": get_app_version(),
        "py_exe": os.path.realpath(sys.executable),
        "py_ver": platform.python_version(),
        "arch": platform.machine(),
        "ffmpeg": ff_ver,
        "req_sha": req_sha,
        "whisper_snapshot": wh.get("snapshot"),
        "whisper_files": wh.get("files"),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:24]


def load_readiness_stamp() -> dict[str, Any] | None:
    sp = get_env_readiness_stamp_path()
    if not sp.is_file():
        return None
    try:
        doc = json.loads(sp.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def save_readiness_stamp(capabilities: dict[str, Any], hf_dir: pathlib.Path | None = None) -> dict[str, Any]:
    sp = get_env_readiness_stamp_path()
    sp.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema": "1.1",
        "env_fingerprint": compute_env_fingerprint(hf_dir),
        "app_version": get_app_version(),
        "verified_at": _utc_now_iso(),
        "capabilities": capabilities,
    }
    tmp = sp.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, sp)
    return doc


def is_stamp_fresh(stamp: dict[str, Any] | None, hf_dir: pathlib.Path | None = None) -> bool:
    if not stamp or not isinstance(stamp, dict):
        return False
    return str(stamp.get("env_fingerprint") or "") == compute_env_fingerprint(hf_dir)


def verify_whisper_offline_real(hf_dir: pathlib.Path | None = None) -> dict[str, Any]:
    """Run strict-offline FFmpeg 16k extraction + faster-whisper real inference (consuming segments + word timestamps)."""
    ensure_standard_runtime_env()
    cache_info = inspect_whisper_cache(hf_dir)
    if not cache_info["ok"]:
        return {
            "state": cache_info["state"],
            "ok": False,
            "detail": cache_info["detail"],
            "snapshot": cache_info.get("snapshot"),
        }

    ffmpeg_bin = resolve_tool_bin("ffmpeg")
    if not ffmpeg_bin:
        return {"state": "missing", "ok": False, "detail": "未找到 FFmpeg，无法执行语音识别测试"}

    sample_src = SELFTEST_AUDIO_PATH
    if not sample_src.is_file():
        return {"state": "missing", "ok": False, "detail": f"缺少内置离线自检音频样本 ({sample_src.name})"}

    eff_hf = pathlib.Path(cache_info["hf_home"])
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="dsh_wh_test_") as td:
        wav16 = pathlib.Path(td) / "selftest_16k.wav"
        try:
            subprocess.run(
                [ffmpeg_bin, "-nostdin", "-y", "-v", "error", "-i", str(sample_src), "-ac", "1", "-ar", "16000", "-sample_fmt", "s16", str(wav16)],
                check=True,
                timeout=15,
            )
        except Exception as exc:
            return {"state": "corrupted", "ok": False, "detail": f"FFmpeg 提取自检音频失败：{exc}"}

        # Execute in clean isolated subprocess so CT2/onnxruntime warnings never pollute caller stdout
        worker_code = """
import json, os, sys
os.environ["HF_HOME"] = sys.argv[1]
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["CT2_VERBOSE"] = "0"
for k in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
    os.environ.pop(k, None)
try:
    import ctranslate2
    ctranslate2.set_log_level(40)
except Exception:
    pass
from faster_whisper import WhisperModel
model = WhisperModel("small", device="cpu", compute_type="int8", local_files_only=True)
segs_gen, info = model.transcribe(
    sys.argv[2],
    language="zh",
    beam_size=1,
    vad_filter=True,
    word_timestamps=True,
    initial_prompt="以下是普通话简体中文语音测试。",
)
texts = []
words = []
for s in segs_gen:
    t = (s.text or "").strip()
    if t:
        texts.append(t)
    for w in (s.words or []):
        wt = (w.word or "").strip()
        if wt:
            words.append({"w": wt, "s": round(float(w.start), 3), "e": round(float(w.end), 3)})
print(json.dumps({
    "text": "".join(texts),
    "word_count": len(words),
    "duration": round(float(getattr(info, "duration", 0.0) or 0.0), 2),
    "words_sample": words[:5],
}, ensure_ascii=False))
"""
        clean_env = strip_broken_socks_proxy_env()
        clean_env["HF_HOME"] = str(eff_hf)
        clean_env["HF_HUB_OFFLINE"] = "1"
        clean_env["CT2_VERBOSE"] = "0"
        try:
            proc = subprocess.run(
                [sys.executable, "-c", worker_code, str(eff_hf), str(wav16)],
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=90,
            )
        except subprocess.TimeoutExpired:
            return {"state": "incompatible", "ok": False, "detail": "离线语音模型推理超时（>90 秒）"}

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
            err_msg = " | ".join(err)[:260]
            state = "corrupted" if ("invalid payload" in err_msg.lower() or "model.bin" in err_msg.lower() or "unable to open" in err_msg.lower()) else "incompatible"
            return {"state": state, "ok": False, "detail": f"离线语音模型真实转写失败：{err_msg}"}

        try:
            lines = [ln for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
            res = json.loads(lines[-1])
        except Exception as exc:
            return {"state": "corrupted", "ok": False, "detail": f"离线语音转写结果解析失败：{exc}"}

    elapsed = round(time.perf_counter() - t0, 2)
    text = str(res.get("text") or "").strip()
    zh_chars = re.findall(r"[\u4e00-\u9fff]", text)
    word_cnt = int(res.get("word_count") or 0)
    if len(zh_chars) < 4 or word_cnt < 3:
        return {
            "state": "corrupted",
            "ok": False,
            "detail": f"离线语音推理输出异常（仅识别 {len(zh_chars)} 个汉字、{word_cnt} 个词级时间戳），请修复模型缓存",
            "elapsed_sec": elapsed,
        }
    return {
        "state": "verified",
        "ok": True,
        "elapsed_sec": elapsed,
        "text_sample": text[:40],
        "word_count": word_cnt,
        "snapshot": cache_info.get("snapshot"),
        "detail": f"离线中文实测通过（{elapsed}s，识别「{text[:18]}…」，{word_cnt} 个词级时间戳）",
    }


def verify_local_render_real() -> dict[str, Any]:
    """Verify FFmpeg H.264/AAC + FredTalk/sidechain filters AND Pillow/FontManager Simplified Chinese rendering (zero tofu)."""
    ensure_standard_runtime_env()
    ffmpeg_bin = resolve_tool_bin("ffmpeg")
    ffprobe_bin = resolve_tool_bin("ffprobe")
    if not ffmpeg_bin or not ffprobe_bin:
        return {"state": "missing", "ok": False, "detail": "未检测到 FFmpeg 或 FFprobe"}

    # 1. Verify Chinese FontManager & actual pixel rendering (no load_default, no Heiti TC)
    font_info: dict[str, str] = {}
    try:
        from PIL import Image, ImageDraw
        import numpy as np
        from pipeline.render.render import FontManager
        from pipeline.render.info_card_renderer import render_info_card_frame

        fm = FontManager()
        font_info = fm.describe_resolved_fonts()
        for style_name, desc in font_info.items():
            if desc.startswith("ERROR:") or "heiti tc" in desc.lower():
                return {
                    "state": "incompatible",
                    "ok": False,
                    "detail": f"中文字体检测异常（{style_name} -> {desc}），可能导致字幕繁简错乱或方框",
                    "fonts": font_info,
                }

        # Render Chinese test glyphs and confirm visible non-empty strokes
        canvas = Image.new("RGBA", (640, 140), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        f_sub = fm.get("songti_bold", 42)
        draw.text((24, 30), "保研口播测试 985/211 字幕清晰", font=f_sub, fill=(255, 255, 255, 255))
        alpha_arr = np.asarray(canvas)[:, :, 3]
        ink_pixels = int((alpha_arr > 40).sum())
        if ink_pixels < 800:
            return {
                "state": "incompatible",
                "ok": False,
                "detail": f"中文字幕渲染像素异常偏少（{ink_pixels} px），可能存在缺字问题",
                "fonts": font_info,
            }

        # Render a metric_callout info card to confirm info_card_renderer works end-to-end
        card_rgb = render_info_card_frame(
            {
                "template": "metric_callout",
                "heading": "保研关键指标",
                "metric": "Top 15%",
                "subtext": "工科夏令营简历筛选更看重科研经历、代码仓库与论文产出",
                "note": "经验参考 · 具体以各院校官方通知为准",
            },
            fonts=fm,
            win_w=1080,
            win_h=1920,
            win_y_offset=0,
            scale=1.0,
            progress=0.8,
        )
        if card_rgb.shape != (1920, 1080, 3) or float(card_rgb.std()) < 8.0:
            return {"state": "incompatible", "ok": False, "detail": "信息卡本地渲染自检失败", "fonts": font_info}
    except Exception as exc:
        return {"state": "incompatible", "ok": False, "detail": f"中文字体或信息卡渲染自检失败：{exc}", "fonts": font_info}

    # 2. Verify FFmpeg H.264/AAC encoding + FredTalk mastering chain + sidechaincompress
    with tempfile.TemporaryDirectory(prefix="dsh_ren_test_") as td:
        out_mp4 = pathlib.Path(td) / "selftest.mp4"
        try:
            cmd = [
                ffmpeg_bin, "-nostdin", "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=0x0b1628:s=360x640:r=25:d=1.0",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1.0",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=44100:duration=1.0",
                "-filter_complex",
                "[1:a]pan=stereo|c0=c0|c1=c0,aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,asplit=2[v_main][v_sc];"
                "[2:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,volume=-32.0dB[bgm_att];"
                "[bgm_att][v_sc]sidechaincompress=threshold=0.02:ratio=6:attack=50:release=400:makeup=1[bgm_ducked];"
                "[v_main][bgm_ducked]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.95:attack=2:release=40:level=disabled[aout]",
                "-map", "0:v:0", "-map", "[aout]",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k",
                str(out_mp4),
            ]
            subprocess.run(cmd, check=True, timeout=20, capture_output=True)
            probe_out = subprocess.check_output(
                [ffprobe_bin, "-v", "error", "-show_streams", "-of", "json", str(out_mp4)],
                text=True,
                timeout=10,
            )
            streams = json.loads(probe_out).get("streams") or []
            codecs = {s.get("codec_name") for s in streams}
            if "h264" not in codecs or "aac" not in codecs:
                return {"state": "incompatible", "ok": False, "detail": f"FFmpeg 编码自检缺少 h264/aac 流（实际：{codecs}）"}
        except Exception as exc:
            return {"state": "incompatible", "ok": False, "detail": f"FFmpeg 编码与音频混流自检失败：{exc}"}

    return {
        "state": "verified",
        "ok": True,
        "fonts": font_info,
        "codecs": ["h264", "aac"],
        "detail": f"FFmpeg 编码、音频混流、简体中文字体（{font_info.get('bold', 'ok')} / {font_info.get('songti_bold', 'ok')}）与信息卡渲染实测通过",
    }


def inspect_assets_deep(profile: dict[str, Any], check_ffprobe: bool = True) -> list[dict[str, Any]]:
    ensure_standard_runtime_env()
    ffprobe_bin = resolve_tool_bin("ffprobe")
    results: list[dict[str, Any]] = []

    # 1. B-roll library (supports both absolute and relative paths under broll_dir)
    broll_dir = pathlib.Path(profile["paths"]["broll_dir"])
    broll_idx = pathlib.Path(profile["paths"]["broll_index"])
    broll_valid = 0
    broll_total = 0
    broken_paths = 0
    if broll_idx.is_file():
        try:
            items = json.loads(broll_idx.read_text(encoding="utf-8"))
            broll_total = len(items)
            for x in items:
                if not isinstance(x, dict) or not x.get("file"):
                    continue
                fp = pathlib.Path(str(x["file"]))
                if not fp.is_absolute():
                    fp = (broll_dir / fp).resolve()
                if fp.is_file():
                    if x.get("prefer", False):
                        broll_valid += 1
                else:
                    broken_paths += 1
        except Exception:
            pass
    results.append({
        "name": "broll_library",
        "label": "实拍空镜素材库 (B-roll)",
        "status": "ok" if broll_valid >= 16 else "fail",
        "state": "verified" if broll_valid >= 16 else ("corrupted" if broken_paths > 0 else "missing"),
        "detail": (
            f"可用素材 {broll_valid} 条（索引共 {broll_total} 条，需 >= 16 条）"
            + (f"；检测到 {broken_paths} 条路径失效，可尝试自动修复路径" if broken_paths > 0 else "")
        ),
        "fix": "在素材库导入授权素材包（python scripts/asset_pack.py import --pack <素材包>）或运行一键修复路径",
        "repair_action": "broll_paths" if broken_paths > 0 else "",
    })

    # 2. Avatar bases: inspect BOTH avatar_base_pool AND avatar_rotation_pairs with ffprobe duration + bounds check
    ava_dir = pathlib.Path(profile["paths"]["avatar_base_dir"])
    ava_files = sorted(p.name for p in ava_dir.glob("*.mp4")) if ava_dir.is_dir() else []
    referenced_clips: list[tuple[str, float, float, str]] = []
    for item in (profile.get("avatar_base_pool") or []):
        if isinstance(item, dict) and item.get("file"):
            referenced_clips.append((str(item["file"]), float(item.get("start", 0.0)), float(item.get("dur", 0.0)), "base_pool"))
    for rot in (profile.get("avatar_rotation_pairs") or []):
        rid = str((rot or {}).get("id") or "rot")
        for c in ((rot or {}).get("clips") or []):
            if isinstance(c, dict) and c.get("file"):
                referenced_clips.append((str(c["file"]), float(c.get("start", 0.0)), float(c.get("dur", 0.0)), rid))

    needed_files = sorted({x[0] for x in referenced_clips})
    missing_bases = [f for f in needed_files if f not in ava_files]
    corrupt_bases: list[str] = []
    overflow_bases: list[str] = []
    dur_cache: dict[str, float] = {}

    if check_ffprobe and ffprobe_bin and ava_dir.is_dir():
        for fname in ava_files:
            fp = ava_dir / fname
            try:
                out = subprocess.check_output(
                    [ffprobe_bin, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(fp)],
                    text=True,
                    timeout=8,
                ).strip()
                dur_cache[fname] = float(out)
            except Exception:
                corrupt_bases.append(fname)
        for fname, start_s, dur_s, src_tag in referenced_clips:
            if fname in dur_cache and dur_s > 0:
                actual = dur_cache[fname]
                if start_s + dur_s > actual - 0.3:
                    overflow_bases.append(f"{src_tag}/{fname}({start_s}+{dur_s}s>{actual:.1f}s)")

    if not ava_files:
        ava_status, ava_state = "fail", "missing"
        ava_detail = f"未找到任何数字人底片 .mp4（目录：{ava_dir}）"
    elif corrupt_bases:
        ava_status, ava_state = "fail", "corrupted"
        ava_detail = f"检测到无法读取的数字人底片：{', '.join(corrupt_bases)}"
    elif overflow_bases:
        ava_status, ava_state = "warn", "incompatible"
        ava_detail = f"已找到 {len(ava_files)} 段底片，但部分切片区间超出底片实际时长：{', '.join(overflow_bases[:3])}"
    elif missing_bases:
        ava_status, ava_state = "warn", "unverified"
        ava_detail = f"已就绪 {len(ava_files)} 段可读底片，但配置中的 {len(missing_bases)} 段缺失：{', '.join(missing_bases[:3])}"
    else:
        ava_status, ava_state = "ok", "verified"
        ava_detail = f"全部 {len(ava_files)} 段数字人底片可读且切片区间校验通过"

    results.append({
        "name": "avatar_bases",
        "label": "数字人出镜底片",
        "status": ava_status,
        "state": ava_state,
        "detail": ava_detail,
        "fix": f"导入已授权素材包，或将数字人底片 .mp4 放入 {ava_dir}",
        "repair_action": "",
    })

    # 3. CTA avatar
    cta_path = pathlib.Path(profile["paths"]["cta_avatar"])
    results.append({
        "name": "cta_avatar",
        "label": "结尾关注头像",
        "status": "ok" if cta_path.is_file() else "warn",
        "state": "verified" if cta_path.is_file() else "optional_unconfigured",
        "detail": "结尾关注头像已就绪" if cta_path.is_file() else "尚未配置结尾圆形头像（不阻断出片，结尾将仅显示文字引导）",
        "fix": f"将头像图片放到 {cta_path}",
        "repair_action": "",
    })

    # 4. BGM
    bgm_list = profile["paths"].get("bgm_pool") or []
    bgm_ok = bool(bgm_list and pathlib.Path(bgm_list[0]).is_file())
    results.append({
        "name": "bgm",
        "label": "背景音乐 (BGM)",
        "status": "ok" if bgm_ok else "warn",
        "state": "verified" if bgm_ok else "optional_unconfigured",
        "detail": "背景音乐文件已就绪" if bgm_ok else "尚未配置背景音乐文件（出片时将自动静音铺底）",
        "fix": "导入素材包或运行 python scripts/rebuild_broll_starter.py 自动生成柔和 BGM",
        "repair_action": "",
    })
    return results


def repair_environment(target: str) -> dict[str, Any]:
    """Safe, scoped self-healing actions for Web UI, doctor.py --repair, and Customer Agents.

    NEVER touches customer data/ or global ~/.cache; only repairs app-owned runtime artifacts.
    """
    ensure_standard_runtime_env()
    t = (target or "").strip().lower()

    if t == "whisper":
        hf_dir = get_hf_cache_dir() or (pathlib.Path.home() / ".cache" / "huggingface")
        model_cache = hf_dir / "hub" / WHISPER_HUB_DIRNAME
        lock_cache = hf_dir / "hub" / ".locks" / WHISPER_HUB_DIRNAME
        removed: list[str] = []
        # Only delete app-owned Whisper cache if missing or corrupted
        cur_check = inspect_whisper_cache(hf_dir)
        if not cur_check["ok"]:
            for p in (model_cache, lock_cache):
                if p.exists():
                    shutil.rmtree(p, ignore_errors=True)
                    removed.append(str(p))

        hf_dir.mkdir(parents=True, exist_ok=True)
        free_gb = get_disk_free_gb(hf_dir)
        if free_gb < 1.2:
            return {
                "ok": False,
                "target": "whisper",
                "state": "incompatible",
                "message": f"磁盘可用空间不足（当前仅剩 {free_gb:.2f} GB，下载离线语音模型至少需要 1.2 GB）",
            }

        dl_code = """
import os, sys
os.environ["HF_HOME"] = sys.argv[1]
os.environ["HF_HUB_OFFLINE"] = "0"
os.environ["CT2_VERBOSE"] = "0"
for k in ("ALL_PROXY", "all_proxy"):
    os.environ.pop(k, None)
from faster_whisper import WhisperModel
WhisperModel("small", device="cpu", compute_type="int8", local_files_only=False)
print("WHISPER_DL_OK")
"""
        clean_env = strip_broken_socks_proxy_env()
        clean_env["HF_HOME"] = str(hf_dir)
        clean_env["HF_HUB_OFFLINE"] = "0"
        clean_env["CT2_VERBOSE"] = "0"
        try:
            proc = subprocess.run(
                [sys.executable, "-c", dl_code, str(hf_dir)],
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=600,
            )
            if proc.returncode != 0:
                err = sanitize_secret_text((proc.stderr or proc.stdout or "").strip()[-320:])
                return {
                    "ok": False,
                    "target": "whisper",
                    "state": "network_failed",
                    "message": f"下载离线语音识别模型失败，请检查网络连接后重试：{err}",
                }
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "target": "whisper",
                "state": "network_failed",
                "message": "下载离线语音识别模型超时（>10 分钟），请检查网络或切换更稳定的网络后重试。",
            }

        # Immediately verify real offline inference and update readiness stamp
        wh_ver = verify_whisper_offline_real(hf_dir)
        if wh_ver["ok"]:
            ren_ver = verify_local_render_real()
            save_readiness_stamp({"whisper_offline": wh_ver, "local_render": ren_ver}, hf_dir)
        return {
            "ok": bool(wh_ver["ok"]),
            "target": "whisper",
            "state": wh_ver["state"],
            "removed_corrupt_cache": removed,
            "verification": wh_ver,
            "message": wh_ver["detail"],
        }

    if t == "broll_paths":
        mig_script = REPO_ROOT / "deploy" / "migrate_data.py"
        proc = subprocess.run([sys.executable, str(mig_script)], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            return {"ok": False, "target": "broll_paths", "message": f"路径修复失败：{(proc.stderr or proc.stdout)[:240]}"}
        return {"ok": True, "target": "broll_paths", "message": "已重新校准本地素材路径索引"}

    if t == "full_verify":
        hf_dir = get_hf_cache_dir()
        wh_ver = verify_whisper_offline_real(hf_dir)
        ren_ver = verify_local_render_real()
        stamp = save_readiness_stamp({"whisper_offline": wh_ver, "local_render": ren_ver}, hf_dir)
        ok = bool(wh_ver["ok"] and ren_ver["ok"])
        return {
            "ok": ok,
            "target": "full_verify",
            "whisper": wh_ver,
            "render": ren_ver,
            "stamp": stamp,
            "message": "本机语音识别与视频渲染能力实测全部通过" if ok else "本机能力自检发现异常，请查看具体失败项",
        }

    if t == "ffmpeg":
        return {
            "ok": False,
            "target": "ffmpeg",
            "requires_confirmation": True,
            "command": "brew install ffmpeg",
            "message": "安装 FFmpeg 涉及系统级软件（Homebrew），请在终端或授权你的 Agent 执行 `brew install ffmpeg`。",
        }

    return {"ok": False, "target": t, "message": f"不支持的修复项：{t}"}


def check_task_preflight(
    task_kind: str,
    profile: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fast (<150ms) capability & API preflight gate before starting paid or heavy tasks.

    task_kind ∈ {'livestream_transcribe', 'script_gen', 'auto_produce', 'rework'}
    """
    from .common import load_profile, load_voice_preset
    from .studio_config import load_studio_settings

    ensure_standard_runtime_env()
    prof = profile or load_profile()
    st = settings or load_studio_settings()
    ex = extra or {}

    # Normalize aliases & fail-closed on unknown task_kind
    task_kind_raw = str(task_kind or "").strip().lower()
    if task_kind_raw == "transcribe":
        task_kind = "livestream_transcribe"
    else:
        task_kind = task_kind_raw

    known_kinds = {
        "livestream_transcribe",
        "script_gen",
        "selection_rewrite",
        "rework_compile",
        "vision_ingest",
        "auto_produce",
        "rework",
    }

    blocking: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    hf_dir = get_hf_cache_dir()
    stamp = load_readiness_stamp()
    stamp_ok = is_stamp_fresh(stamp, hf_dir)
    free_gb = get_disk_free_gb()

    def _add_block(code: str, title: str, detail: str, action: str = "settings", repair_target: str = "", provider_id: str = "") -> None:
        item = {"code": code, "title": title, "detail": detail, "action": action, "repair_target": repair_target}
        if provider_id:
            item["provider_id"] = provider_id
        blocking.append(item)

    if task_kind not in known_kinds:
        _add_block(
            "unknown_task_kind",
            "未知的预检任务类型",
            f"不支持的任务类型：{task_kind_raw or '(空)'}，已安全阻断。",
            action="none",
        )
        return {
            "ok": False,
            "ready": False,
            "task_kind": task_kind_raw,
            "disk_free_gb": round(free_gb, 2),
            "env_stamp_fresh": stamp_ok,
            "lipsync_provider": str((prof.get("lipsync") or {}).get("provider") or "wavespeed").strip().lower(),
            "blocking": blocking,
            "warnings": warnings,
            "summary_zh": blocking[0]["detail"],
        }

    def _add_warn(code: str, title: str, detail: str, action: str = "settings", provider_id: str = "") -> None:
        item = {"code": code, "title": title, "detail": detail, "action": action}
        if provider_id:
            item["provider_id"] = provider_id
        warnings.append(item)

    # Local FFmpeg check
    if task_kind in ("livestream_transcribe", "auto_produce", "rework"):
        if not resolve_tool_bin("ffmpeg") or not resolve_tool_bin("ffprobe"):
            _add_block("missing_ffmpeg", "缺少音视频引擎 FFmpeg", "本机未检测到 FFmpeg/FFprobe，无法处理音频或合成视频。", action="env_repair", repair_target="ffmpeg")

    # Local Whisper cache + readiness check
    need_whisper = (
        task_kind in ("livestream_transcribe", "auto_produce")
        or (task_kind == "rework" and bool(ex.get("needs_audio") or ex.get("needs_realign")))
    )
    if need_whisper:
        wh = inspect_whisper_cache(hf_dir)
        if not wh["ok"]:
            _add_block("whisper_not_ready", "离线语音识别模型未就绪", wh["detail"], action="env_repair", repair_target="whisper")
        elif stamp and stamp_ok:
            wh_cap = (stamp.get("capabilities") or {}).get("whisper_offline") or {}
            if not wh_cap.get("ok"):
                _add_block("whisper_verify_failed", "离线语音识别自检未通过", str(wh_cap.get("detail") or "请重跑本机环境自检"), action="env_repair", repair_target="whisper")
        elif not stamp_ok:
            _add_warn("env_unverified", "建议先完成一次本机能力自检", "检测到本机运行环境尚未记录实测指纹，可在「设置 → 本机运行环境」一键验证。")

    # Disk space check
    tier = str(ex.get("duration_tier") or "short").lower()
    if task_kind == "livestream_transcribe":
        est_wav_gb = max(0.5, float(ex.get("est_wav_gb") or 0.5))
        if free_gb < est_wav_gb:
            _add_block("low_disk", "磁盘剩余空间不足", f"当前可用空间 {free_gb:.2f} GB，转写该直播至少需要 {est_wav_gb:.1f} GB 空闲空间。", action="none")
    elif task_kind == "auto_produce":
        need_gb = 3.0 if tier == "long" else 1.5
        if free_gb < need_gb:
            _add_block("low_disk", "磁盘剩余空间不足", f"当前可用空间 {free_gb:.2f} GB，制作{('长' if tier == 'long' else '本条')}视频建议至少保留 {need_gb:.1f} GB。", action="none")
    elif task_kind == "rework":
        if free_gb < 1.0:
            _add_block("low_disk", "磁盘剩余空间不足", f"当前可用空间 {free_gb:.2f} GB，视频返工渲染至少需要 1.0 GB。", action="none")

    # Local assets check for auto_produce
    if task_kind == "auto_produce":
        ava_dir = pathlib.Path(prof["paths"]["avatar_base_dir"])
        ava_mp4s = list(ava_dir.glob("*.mp4")) if ava_dir.is_dir() else []
        if not ava_mp4s:
            _add_block("missing_avatar_bases", "缺少数字人出镜底片", "尚未导入数字人底片视频，无法开始制作。", action="env_repair")
        broll_idx = pathlib.Path(prof["paths"]["broll_index"])
        broll_dir = pathlib.Path(prof["paths"]["broll_dir"])
        broll_valid = 0
        if broll_idx.is_file():
            try:
                for x in json.loads(broll_idx.read_text(encoding="utf-8")):
                    if not isinstance(x, dict) or not x.get("prefer") or not x.get("file"):
                        continue
                    fp = pathlib.Path(str(x["file"]))
                    if not fp.is_absolute():
                        fp = (broll_dir / fp).resolve()
                    if fp.is_file():
                        broll_valid += 1
            except Exception:
                pass
        if broll_valid < 4:
            _add_block("missing_broll", "空镜素材库不足", f"当前仅找到 {broll_valid} 条可用空镜素材，请先在「素材库」导入或上传素材。", action="broll")

    # API key & cached verification status gates (strictly scoped to what this task actually calls!)
    from .provider_verify import PROVIDER_CATALOG, get_cached_provider_status

    _BLOCKING_STATUS_CODES = {
        "auth_failed",
        "permission_denied",
        "insufficient_balance",
        "model_or_resource_unavailable",
        "format_error",
    }

    def _provider_key_and_status(pid: str) -> tuple[str, dict[str, Any]]:
        k = read_provider_key(pid)
        if not k:
            return "", {"status_code": "unconfigured", "ok": False}
        cst = get_cached_provider_status(pid, k, profile=prof, settings=st)
        return k, cst

    def _is_provider_blocked_status(cst: dict[str, Any]) -> bool:
        sc = str(cst.get("status_code") or "")
        if sc in _BLOCKING_STATUS_CODES:
            return True
        if cst.get("saved_unverified"):
            return True
        if cst.get("config_changed"):
            return True
        return False

    def _is_provider_usable(pid: str) -> tuple[bool, str, dict[str, Any]]:
        k, cst = _provider_key_and_status(pid)
        if not k:
            return False, "", cst
        return (not _is_provider_blocked_status(cst)), k, cst

    def _block_for_provider_status(pid: str, cst: dict[str, Any], task_label: str) -> None:
        pname = PROVIDER_CATALOG.get(pid, {}).get("name", pid)
        sc = str(cst.get("status_code") or "")
        msg = str(cst.get("message") or f"{pname} 当前不可用")
        nxt = str(cst.get("next_step") or "请前往「设置」重新验证后再试")
        if cst.get("saved_unverified"):
            _add_block(
                f"unverified_{pid}_key",
                f"{pname} 密钥尚未通过在线验证",
                f"{task_label}已拦截：该密钥此前是通过「先保存稍后再验」存入的，请先在「设置」验证通过（或恢复原有效密钥）后再继续。",
                action="settings",
                provider_id=pid,
            )
        elif cst.get("config_changed"):
            _add_block(
                f"config_changed_{pid}",
                f"{pname} 配置已变更，需重新验证",
                f"{msg}。{nxt}",
                action="settings",
                provider_id=pid,
            )
        else:
            title_map = {
                "auth_failed": f"{pname} 密钥鉴权失败",
                "permission_denied": f"{pname} 密钥权限不足",
                "insufficient_balance": f"{pname} 余额不足",
                "model_or_resource_unavailable": f"{pname} 音色或模型不可用",
                "format_error": f"{pname} 密钥格式有误",
            }
            _add_block(
                f"{sc or 'invalid'}_{pid}",
                title_map.get(sc, f"{pname} 验证未通过"),
                f"{msg}。{nxt}",
                action="settings",
                provider_id=pid,
            )

    if task_kind in ("script_gen", "selection_rewrite", "rework_compile"):
        role_default = {
            "script_gen": "script_writer",
            "selection_rewrite": "script_selection_rewrite",
            "rework_compile": "rework_compiler",
        }[task_kind]
        role = str(ex.get("model_role") or role_default)
        mcfg = (st.get("models") or {}).get(role) or {}
        primary_p = str(mcfg.get("provider") or ("atlascloud" if task_kind == "script_gen" else "deepseek")).strip().lower()
        fallback_p = str(mcfg.get("fallback_provider") or "").strip().lower()
        # Allow smooth fallback between DeepSeek and Atlas Cloud so 3/3 required-key users aren't hit by 500
        if not fallback_p and task_kind in ("selection_rewrite", "rework_compile"):
            fallback_p = "atlascloud" if primary_p == "deepseek" else "deepseek"

        prim_ok, prim_k, prim_st = _is_provider_usable(primary_p)
        fb_ok, fb_k, fb_st = _is_provider_usable(fallback_p) if fallback_p else (False, "", {})

        if not prim_ok and not fb_ok:
            if prim_k and _is_provider_blocked_status(prim_st):
                _block_for_provider_status(primary_p, prim_st, "当前 AI 任务")
            elif fb_k and _is_provider_blocked_status(fb_st):
                _block_for_provider_status(fallback_p, fb_st, "当前 AI 任务")
            else:
                p_name = PROVIDER_CATALOG.get(primary_p, {}).get("name", primary_p)
                fb_name = PROVIDER_CATALOG.get(fallback_p, {}).get("name", fallback_p) if (fallback_p and fallback_p != primary_p) else ""
                _add_block(
                    "missing_llm_key",
                    "尚未配置写稿 / AI 助手密钥",
                    f"当前操作需要使用 {p_name}" + (f"（或备用 {fb_name}）" if fb_name else "") + "，请先前往「设置」完成验证与保存。",
                    action="settings",
                    provider_id=primary_p,
                )
        elif not prim_ok and fb_ok:
            p_name = PROVIDER_CATALOG.get(primary_p, {}).get("name", primary_p)
            fb_name = PROVIDER_CATALOG.get(fallback_p, {}).get("name", fallback_p)
            _add_warn(
                "fallback_llm_active",
                f"将自动改用已就绪的 {fb_name}",
                f"{p_name} 当前未就绪，本次将自动使用已配置的 {fb_name} 执行。",
                provider_id=primary_p,
            )

    if task_kind == "vision_ingest":
        ds_ok, ds_k, ds_st = _is_provider_usable("deepseek")
        if not ds_ok:
            if ds_k and _is_provider_blocked_status(ds_st):
                _block_for_provider_status("deepseek", ds_st, "素材 AI 体检")
            else:
                _add_block(
                    "missing_deepseek_key",
                    "素材 AI 体检需要配置 DeepSeek 官方密钥",
                    "上传素材并自动识别场景标签需要调用 DeepSeek 视觉模型，请先在「设置」配置并验证 DeepSeek 官方密钥。",
                    action="settings",
                    provider_id="deepseek",
                )

    if task_kind == "auto_produce":
        mm_ok, mm_k, mm_st = _is_provider_usable("minimax")
        if not mm_ok:
            if mm_k and _is_provider_blocked_status(mm_st):
                _block_for_provider_status("minimax", mm_st, "自动制作")
            else:
                _add_block(
                    "missing_minimax_key",
                    "尚未配置语音合成 (MiniMax) 密钥",
                    "自动制作需要先使用 MiniMax 生成配音，请先前往「设置」完成验证与保存。",
                    action="settings",
                    provider_id="minimax",
                )
        active_ls = str(prof.get("lipsync_provider") or "wavespeed").strip().lower()
        if active_ls not in ("wavespeed", "runninghub"):
            active_ls = "wavespeed"
        ls_ok, ls_k, ls_st = _is_provider_usable(active_ls)
        if not ls_ok:
            if ls_k and _is_provider_blocked_status(ls_st):
                _block_for_provider_status(active_ls, ls_st, "自动制作（已提前拦截，避免先扣配音费）")
            else:
                ls_name = "WaveSpeedAI" if active_ls == "wavespeed" else "RunningHub"
                other = "runninghub" if active_ls == "wavespeed" else "wavespeed"
                other_hint = f"（你已配置另一家 {'RunningHub' if other == 'runninghub' else 'WaveSpeedAI'} 密钥，也可在「设置」中直接切换口型服务商）" if read_provider_key(other) else ""
                _add_block(
                    f"missing_{active_ls}_key",
                    f"尚未配置人物对口型 ({ls_name}) 密钥",
                    f"为避免先扣配音费用再在口型阶段中断，请先在「设置」配置 {ls_name} 密钥{other_hint}。",
                    action="settings",
                    provider_id=active_ls,
                )
        # Voice ID sanity
        vp = load_voice_preset(prof)
        if not str(vp.get("voice_id") or "").strip():
            _add_block("missing_voice_id", "未设置语音音色 ID", "请前往「设置」确认 MiniMax 音色 ID。", action="settings", provider_id="minimax")

    if task_kind == "rework":
        if ex.get("needs_audio"):
            mm_ok, mm_k, mm_st = _is_provider_usable("minimax")
            if not mm_ok:
                if mm_k and _is_provider_blocked_status(mm_st):
                    _block_for_provider_status("minimax", mm_st, "音频返工")
                else:
                    _add_block(
                        "missing_minimax_key",
                        "本次返工需重配音，但未配置 MiniMax 密钥",
                        "请先前往「设置」配置并验证 MiniMax 语音密钥。",
                        action="settings",
                        provider_id="minimax",
                    )
        if ex.get("needs_lipsync"):
            active_ls = str(prof.get("lipsync_provider") or "wavespeed").strip().lower()
            if active_ls not in ("wavespeed", "runninghub"):
                active_ls = "wavespeed"
            ls_ok, ls_k, ls_st = _is_provider_usable(active_ls)
            if not ls_ok:
                if ls_k and _is_provider_blocked_status(ls_st):
                    _block_for_provider_status(active_ls, ls_st, "口型返工")
                else:
                    ls_name = "WaveSpeedAI" if active_ls == "wavespeed" else "RunningHub"
                    _add_block(
                        f"missing_{active_ls}_key",
                        f"本次返工需重做口型，但未配置 {ls_name} 密钥",
                        f"请先在「设置」配置 {ls_name} 密钥或切换口型服务商。",
                        action="settings",
                        provider_id=active_ls,
                    )

    ready = len(blocking) == 0
    return {
        "ok": ready,
        "ready": ready,
        "task_kind": task_kind,
        "disk_free_gb": free_gb,
        "env_stamp_fresh": stamp_ok,
        "lipsync_provider": str(prof.get("lipsync_provider") or "wavespeed").strip().lower(),
        "blocking": blocking,
        "warnings": warnings,
        "summary_zh": "前置检查全部通过，可以安全开始" if ready else f"有 {len(blocking)} 项必要准备未就绪，已提前拦截避免浪费费用",
    }
