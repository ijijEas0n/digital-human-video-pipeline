#!/usr/bin/env python3
"""Digital Human Video Studio — Self-Check & Troubleshooting Doctor (human + JSON modes)."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.common import load_profile, load_voice_preset
from pipeline.v4.runtime_paths import (
    ensure_data_layout,
    get_app_version,
    get_assets_root,
    get_data_dir,
    get_hf_cache_dir,
    get_runs_root,
    is_standalone_mode,
    read_provider_key,
)


def _check_cmd(name: str) -> tuple[bool, str]:
    path = shutil.which(name)
    if not path:
        return False, f"未安装 {name}"
    try:
        out = subprocess.check_output([path, "-version"], text=True, stderr=subprocess.STDOUT, timeout=5)
        first = (out.splitlines() or [""])[0].strip()
        return True, f"{path} ({first[:60]})"
    except Exception:
        return True, path


def _check_imports() -> tuple[bool, str]:
    required = ["fastapi", "uvicorn", "pydantic", "cv2", "PIL", "numpy", "faster_whisper"]
    missing = []
    for mod in required:
        try:
            importlib.import_module(mod)
        except Exception:
            missing.append(mod)
    if missing:
        return False, f"缺少 Python 依赖: {', '.join(missing)}"
    return True, f"核心依赖完整 ({sys.executable}, Python {sys.version.split()[0]})"


def _check_whisper_model() -> tuple[bool, str]:
    hf_dir = get_hf_cache_dir()
    if hf_dir is not None:
        os.environ["HF_HOME"] = str(hf_dir)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ.pop("ALL_PROXY", None)
    os.environ.pop("all_proxy", None)
    try:
        from faster_whisper import WhisperModel

        WhisperModel("small", device="cpu", compute_type="int8", local_files_only=True)
        return True, f"faster-whisper small 本地离线模型就绪 ({hf_dir or '默认 HF 缓存'})"
    except Exception as e:
        return False, f"未检测到离线 faster-whisper small 模型（{e}）"


def _check_assets(profile: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []

    broll_idx = pathlib.Path(profile["paths"]["broll_index"])
    broll_valid = 0
    broll_total = 0
    if broll_idx.is_file():
        try:
            items = json.loads(broll_idx.read_text(encoding="utf-8"))
            broll_total = len(items)
            broll_valid = sum(
                1 for x in items if x.get("prefer", False) and x.get("file") and pathlib.Path(x["file"]).is_file()
            )
        except Exception:
            pass
    results.append({
        "name": "broll_library",
        "label": "实拍 B-roll 素材库",
        "status": "ok" if broll_valid >= 16 else "fail",
        "detail": f"可用素材 {broll_valid} 条（索引共 {broll_total} 条，需 >= 16 条）",
        "fix": "运行素材导入或重建脚本：python scripts/asset_pack.py import --pack <素材包.tar.gz> 或 python scripts/rebuild_broll_starter.py",
    })

    ava_dir = pathlib.Path(profile["paths"]["avatar_base_dir"])
    ava_files = sorted(p.name for p in ava_dir.glob("*.mp4")) if ava_dir.is_dir() else []
    needed_bases = sorted({
        c["file"]
        for rot in (profile.get("avatar_rotation_pairs") or [])
        for c in (rot.get("clips") or [])
        if c.get("file")
    })
    missing_bases = [f for f in needed_bases if f not in ava_files]
    results.append({
        "name": "avatar_bases",
        "label": "数字人底片",
        "status": "ok" if len(ava_files) >= 1 and not missing_bases else ("warn" if len(ava_files) >= 1 else "fail"),
        "detail": (
            f"已就绪 {len(ava_files)} 段底片 ({ava_dir})"
            if not missing_bases
            else f"已找到 {len(ava_files)} 段，缺少轮换配置中的底片：{', '.join(missing_bases)} ({ava_dir})"
        ),
        "fix": f"导入已授权素材包，或将数字人底片 .mp4 放入 {ava_dir}",
    })

    cta_path = pathlib.Path(profile["paths"]["cta_avatar"])
    results.append({
        "name": "cta_avatar",
        "label": "结尾关注头像",
        "status": "ok" if cta_path.is_file() else "warn",
        "detail": f"已就绪 ({cta_path})" if cta_path.is_file() else f"未找到 {cta_path}（合成结尾将不显示圆形头像）",
        "fix": f"将头像图片复制到 {cta_path}",
    })

    bgm_list = profile["paths"].get("bgm_pool") or []
    bgm_ok = bool(bgm_list and pathlib.Path(bgm_list[0]).is_file())
    results.append({
        "name": "bgm",
        "label": "背景音乐 (BGM)",
        "status": "ok" if bgm_ok else "warn",
        "detail": f"已就绪 ({bgm_list[0]})" if bgm_ok else f"未找到 {bgm_list[0] if bgm_list else 'bgm_soft.wav'}",
        "fix": "导入素材包或运行 python scripts/rebuild_broll_starter.py 自动生成柔和 BGM",
    })
    return results


def _check_providers(profile: dict[str, Any], check_network: bool) -> list[dict[str, Any]]:
    vp = load_voice_preset(profile)
    voice_id = str(vp.get("voice_id") or "")
    webapp_id = str((profile.get("runninghub") or {}).get("webapp_id") or "")
    out: list[dict[str, Any]] = []

    active_ls = str(profile.get("lipsync_provider") or "runninghub").strip().lower()
    labels = {
        "atlascloud": "Atlas Cloud（写稿主模型）",
        "deepseek": "DeepSeek（精修/回退）",
        "minimax": "MiniMax（语音合成）",
        "wavespeed": "WaveSpeedAI（官方 LatentSync 对口型）" if active_ls == "wavespeed" else "WaveSpeedAI（备选对口型）",
        "runninghub": "RunningHub（数字人口型）" if active_ls == "runninghub" else "RunningHub（备选对口型）",
    }
    for pid, label in labels.items():
        key = read_provider_key(pid)
        if not key:
            out.append({
                "name": f"provider_{pid}",
                "label": label,
                "status": "warn",
                "detail": "尚未配置 API Key（打开工作台 → 左侧「设置」页面填入即可）",
                "fix": "在工作台「设置与 API 配置」页面填写你自己的 API Key 并点击「测连通」",
            })
            continue

        if not check_network:
            extra = f"（当前音色 ID: {voice_id}）" if pid == "minimax" else ""
            out.append({
                "name": f"provider_{pid}",
                "label": label,
                "status": "ok",
                "detail": f"已配置本机密钥{extra}",
                "fix": "",
            })
            continue

        # Live read-only ¥0 connectivity check
        try:
            if pid == "minimax":
                req = urllib.request.Request(
                    "https://api.minimaxi.com/v1/get_voice",
                    data=json.dumps({"voice_type": "all"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=12) as resp:
                    d = json.loads(resp.read().decode("utf-8"))
                br = d.get("base_resp") or {}
                if br.get("status_code") not in (None, 0):
                    out.append({"name": f"provider_{pid}", "label": label, "status": "fail", "detail": f"鉴权失败: {br}", "fix": "核对 MiniMax API Key"})
                    continue
                all_ids = {
                    str(it["voice_id"])
                    for b in ("system_voice", "voice_cloning", "voice_generation")
                    for it in (d.get(b) or [])
                    if isinstance(it, dict) and it.get("voice_id")
                }
                if voice_id in all_ids:
                    out.append({"name": f"provider_{pid}", "label": label, "status": "ok", "detail": f"连通正常，音色「{voice_id}」已在本账号下可用", "fix": ""})
                else:
                    out.append({
                        "name": f"provider_{pid}",
                        "label": label,
                        "status": "fail",
                        "detail": f"密钥有效，但当前音色「{voice_id}」不在你的 MiniMax 账号下（MiniMax 克隆音色仅限克隆者本人账号调用）",
                        "fix": "运行 python scripts/clone_minimax_voice.py --source <授权音频或底片> 克隆到自己账号，或在设置页填入本账号已有 voice_id",
                    })
            elif pid == "wavespeed":
                req = urllib.request.Request(
                    "https://api.wavespeed.ai/api/v3/balance",
                    headers={"Authorization": f"Bearer {key}", "User-Agent": "dsh-doctor/1.0"},
                    method="GET",
                )
                with urllib.request.urlopen(req, timeout=12) as resp:
                    d = json.loads(resp.read().decode("utf-8"))
                if d.get("code") != 200:
                    out.append({"name": f"provider_{pid}", "label": label, "status": "fail", "detail": f"鉴权失败: {d.get('message')}", "fix": "核对 WaveSpeed API Key"})
                    continue
                bal_usd = float((d.get("data") or {}).get("balance") or 0.0)
                status = "ok" if bal_usd >= 0.5 else "warn"
                out.append({
                    "name": f"provider_{pid}",
                    "label": label,
                    "status": status,
                    "detail": f"余额 ${bal_usd:.2f}（约 ¥{bal_usd * 7.25:.2f}）· 官方 Serverless LatentSync",
                    "fix": "" if status == "ok" else "请确保 WaveSpeed 余额充足（支持支付宝充值）",
                })
            elif pid == "runninghub":
                req = urllib.request.Request(
                    "https://www.runninghub.cn/uc/openapi/accountStatus",
                    data=json.dumps({"apikey": key}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Host": "www.runninghub.cn"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=12) as resp:
                    d = json.loads(resp.read().decode("utf-8"))
                if d.get("code") != 0:
                    out.append({"name": f"provider_{pid}", "label": label, "status": "fail", "detail": f"鉴权失败: {d.get('msg')}", "fix": "核对 RunningHub API Key"})
                    continue
                bal = float((d.get("data") or {}).get("remainMoney") or 0.0)
                wf_ok = True
                if webapp_id:
                    wr = urllib.request.Request(
                        f"https://www.runninghub.cn/api/webapp/apiCallDemo?apiKey={urllib.parse.quote(key)}&webappId={urllib.parse.quote(webapp_id)}",
                        headers={"Host": "www.runninghub.cn"},
                        method="GET",
                    )
                    with urllib.request.urlopen(wr, timeout=12) as wresp:
                        wd = json.loads(wresp.read().decode("utf-8"))
                    wf_ok = wd.get("code") == 0
                status = "ok" if (wf_ok and bal >= 1.5) else "warn"
                out.append({
                    "name": f"provider_{pid}",
                    "label": label,
                    "status": status,
                    "detail": f"余额 ¥{bal:.2f} · 口型工作流({webapp_id}){'可用' if wf_ok else '不可用'}",
                    "fix": "" if status == "ok" else "请确保 RunningHub 余额充足（单条视频约 ¥1.2）",
                })
            elif pid == "atlascloud":
                req = urllib.request.Request(
                    "https://api.atlascloud.ai/v1/models",
                    headers={"Authorization": f"Bearer {key}", "User-Agent": "dsh-doctor/1.0"},
                    method="GET",
                )
                with urllib.request.urlopen(req, timeout=12) as resp:
                    d = json.loads(resp.read().decode("utf-8"))
                out.append({"name": f"provider_{pid}", "label": label, "status": "ok", "detail": f"连通正常（可见 {len(d.get('data') or [])} 个模型）", "fix": ""})
            elif pid == "deepseek":
                req = urllib.request.Request(
                    "https://api.deepseek.com/models",
                    headers={"Authorization": f"Bearer {key}"},
                    method="GET",
                )
                with urllib.request.urlopen(req, timeout=12) as resp:
                    d = json.loads(resp.read().decode("utf-8"))
                out.append({"name": f"provider_{pid}", "label": label, "status": "ok", "detail": f"连通正常（可见 {len(d.get('data') or [])} 个模型）", "fix": ""})
        except Exception as e:
            out.append({"name": f"provider_{pid}", "label": label, "status": "fail", "detail": f"网络检测失败: {e}", "fix": "检查网络或代理设置及 API Key"})
    return out


def run_doctor(check_network: bool = False, port: int = 8790) -> dict[str, Any]:
    if is_standalone_mode():
        ensure_data_layout()
    profile = load_profile()
    checks: list[dict[str, Any]] = []

    ff_ok, ff_msg = _check_cmd("ffmpeg")
    checks.append({"name": "ffmpeg", "label": "FFmpeg 音视频引擎", "status": "ok" if ff_ok else "fail", "detail": ff_msg, "fix": "brew install ffmpeg"})

    fp_ok, fp_msg = _check_cmd("ffprobe")
    checks.append({"name": "ffprobe", "label": "FFprobe 媒体检测", "status": "ok" if fp_ok else "fail", "detail": fp_msg, "fix": "brew install ffmpeg"})

    py_ok, py_msg = _check_imports()
    checks.append({"name": "python_deps", "label": "Python 独立运行环境", "status": "ok" if py_ok else "fail", "detail": py_msg, "fix": "重新运行 install.sh 安装依赖"})

    dist_idx = REPO_ROOT / "studio" / "web" / "dist" / "index.html"
    dist_js = list((REPO_ROOT / "studio" / "web" / "dist" / "assets").glob("*.js")) if (REPO_ROOT / "studio" / "web" / "dist" / "assets").is_dir() else []
    dist_ok = dist_idx.is_file() and len(dist_js) > 0
    checks.append({
        "name": "frontend_dist",
        "label": "前端正式构建产物",
        "status": "ok" if dist_ok else "fail",
        "detail": f"已就绪 ({dist_idx}, {len(dist_js)} JS bundle)" if dist_ok else f"缺少正式构建产物或 assets/*.js ({dist_idx})",
        "fix": "进入 studio/web 执行 npm ci && npm run build，或通过官方 Release 包安装",
    })

    wh_ok, wh_msg = _check_whisper_model()
    checks.append({
        "name": "whisper_model",
        "label": "Whisper 离线字幕对齐模型",
        "status": "ok" if wh_ok else "fail",
        "detail": wh_msg,
        "fix": "执行 HF_HUB_OFFLINE=0 python -c \"from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8')\"",
    })

    checks.extend(_check_assets(profile))
    checks.extend(_check_providers(profile, check_network=check_network))

    # Service status check
    svc_status = "warn"
    svc_detail = f"本地服务当前未启动 (http://127.0.0.1:{port})"
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/video/health", timeout=3) as resp:
            hd = json.loads(resp.read().decode("utf-8"))
        if hd.get("ok"):
            svc_status = "ok"
            svc_detail = f"服务运行正常 · v{hd.get('version')} · 进行中制作任务 {hd.get('active_production_jobs', 0)} 个"
    except Exception:
        pass
    checks.append({
        "name": "service_health",
        "label": "工作台服务状态",
        "status": svc_status,
        "detail": svc_detail,
        "fix": "双击「启动数字人口播工作台.command」或运行 deploy/start.sh",
    })

    fail_cnt = sum(1 for c in checks if c["status"] == "fail")
    warn_cnt = sum(1 for c in checks if c["status"] == "warn")
    return {
        "ok": fail_cnt == 0,
        "version": get_app_version(),
        "standalone_mode": is_standalone_mode(),
        "app_dir": str(REPO_ROOT),
        "data_dir": str(get_data_dir() or REPO_ROOT),
        "assets_dir": str(get_assets_root()),
        "runs_dir": str(get_runs_root()),
        "summary": {"total": len(checks), "fail": fail_cnt, "warn": warn_cnt},
        "checks": checks,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Digital Human Studio self-check & diagnostics")
    ap.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    ap.add_argument("--check-network", action="store_true", help="Also run free read-only API connectivity checks")
    ap.add_argument("--port", type=int, default=int(os.environ.get("DSH_PORT", "8790")))
    args = ap.parse_args()

    rep = run_doctor(check_network=args.check_network, port=args.port)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"=== 数字人口播工作台自检报告 (v{rep['version']}) ===")
        print(f"程序目录: {rep['app_dir']}")
        print(f"数据目录: {rep['data_dir']}")
        print("")
        icons = {"ok": "[PASS]", "warn": "[WARN]", "fail": "[FAIL]"}
        for c in rep["checks"]:
            print(f"{icons.get(c['status'], '[INFO]')} {c['label']}: {c['detail']}")
            if c["status"] != "ok" and c.get("fix"):
                print(f"       -> 建议处理: {c['fix']}")
        print("")
        s = rep["summary"]
        print(f"汇总: 共 {s['total']} 项 · 失败 {s['fail']} 项 · 提醒 {s['warn']} 项")
    sys.exit(0 if rep["ok"] else 1)


if __name__ == "__main__":
    main()
