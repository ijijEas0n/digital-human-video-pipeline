#!/usr/bin/env python3
"""Shared config, state machine, TTS sanitizer, and audio diagnostics for v4 pipeline."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import tempfile
import threading
import wave
from typing import Any

import numpy as np

from .runtime_paths import (
    REPO_ROOT,
    get_assets_root,
    get_profile_override_path,
    get_python_executable,
    get_voice_override_path,
    is_standalone_mode,
)

DEFAULT_PROFILE_PATH = REPO_ROOT / "configs/account_baoyan.json"

PIPELINE_STEPS = [
    "script",   # Step 1-2: script.json validated & ready
    "audio",    # Step 3: MiniMax TTS + FredTalk mastering + Whisper alignment + Audio QA
    "broll",    # Step 4: Anti-dup 16-shot B-roll plan + preview sheet
    "lipsync",  # Step 5: Avatar base rotation + Sparse 5-anchor LatentSync
    "render",   # Step 6: render.py 0dB mix + verify + 12-frame contact sheet
]

REVIEW_STATUSES = {
    "script_pending",
    "script_rejected",
    "producing",
    "audio_review_pending",
    "video_pending",
    "reworking",
    "approved",
    "failed",
}

_STATE_LOCKS_GUARD = threading.Lock()
_STATE_LOCKS: dict[str, threading.Lock] = {}


def _get_run_lock(run_dir: pathlib.Path) -> threading.Lock:
    key = str(run_dir.resolve())
    with _STATE_LOCKS_GUARD:
        lk = _STATE_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _STATE_LOCKS[key] = lk
        return lk


def atomic_write_text(path: pathlib.Path, text: str) -> None:
    """Crash-safe atomic write via temp file in same directory + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def atomic_write_json(path: pathlib.Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def compute_script_hash(script: dict[str, Any]) -> str:
    """Deterministic fingerprint of spoken script content, title, visual structure, chapters, and cards."""
    canonical: dict[str, Any] = {
        "title": script.get("title_recommended") or {},
        "tagline": script.get("tagline") or "",
        "segments": [
            {
                "id": s.get("id"),
                "text": s.get("text", ""),
                "visual_type": s.get("visual_type"),
                "guide_text": s.get("guide_text"),
                **(
                    {"card_spec": s.get("card_spec")}
                    if s.get("card_spec") is not None
                    else {}
                ),
            }
            for s in (script.get("segments") or [])
        ],
    }
    if script.get("duration_tier"):
        canonical["duration_tier"] = script.get("duration_tier")
    if script.get("chapters"):
        canonical["chapters"] = script.get("chapters")
    if script.get("paragraphs"):
        canonical["paragraphs"] = script.get("paragraphs")
    if script.get("title_hold_sec") is not None:
        canonical["title_hold_sec"] = script.get("title_hold_sec")
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def compute_file_sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def resolve_repo_path(p: str | pathlib.Path) -> pathlib.Path:
    path = pathlib.Path(p).expanduser()
    if path.is_absolute():
        return path
    return (REPO_ROOT / path).resolve()


def _deep_merge_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_dict(out[k], v)
        else:
            out[k] = v
    return out


def _resolve_asset_path(raw_val: str, assets_root: pathlib.Path) -> str:
    p = pathlib.Path(raw_val).expanduser()
    if p.is_absolute():
        return str(p)
    # Map portable "assets/..." paths into active assets_root (data/assets in standalone mode, REPO_ROOT/assets in dev mode)
    norm = raw_val.lstrip("./")
    if norm == "assets":
        return str(assets_root.resolve())
    if norm.startswith("assets/"):
        rel = norm[len("assets/"):]
        return str((assets_root / rel).resolve())
    return str((REPO_ROOT / p).resolve())


def load_profile(profile_path: str | pathlib.Path | None = None) -> dict[str, Any]:
    path = resolve_repo_path(profile_path or DEFAULT_PROFILE_PATH)
    prof = json.loads(path.read_text(encoding="utf-8"))

    # Merge optional customer profile override from DATA_DIR/config/account_profile.json (or local dev override)
    ov_path = get_profile_override_path() or (REPO_ROOT / "configs" / ".account_profile_local.json")
    has_explicit_lipsync = False
    if profile_path is None and ov_path and ov_path.is_file():
        try:
            ov = json.loads(ov_path.read_text(encoding="utf-8"))
            if isinstance(ov, dict):
                if ov.get("lipsync_provider"):
                    has_explicit_lipsync = True
                prof = _deep_merge_dict(prof, ov)
        except Exception:
            pass

    # Safety fallback for legacy V1.0 customer data directories mounted without running migrate_data.py:
    # if no explicit lipsync_provider override exists, and customer only configured RunningHub (no WaveSpeed),
    # keep RunningHub active instead of silently breaking production by defaulting to WaveSpeed.
    if profile_path is None and not has_explicit_lipsync and is_standalone_mode():
        from .runtime_paths import read_provider_key as _rpk

        if _rpk("runninghub") and not _rpk("wavespeed"):
            prof["lipsync_provider"] = "runninghub"
            prof.setdefault("lipsync_provider_source", "migrated_v1_0_runninghub")

    assets_root = get_assets_root()
    paths = dict(prof.get("paths") or {})
    for key in ("broll_dir", "broll_index", "broll_usage", "avatar_base_dir", "cta_avatar"):
        val = str(paths.get(key) or "").strip()
        if val:
            resolved = _resolve_asset_path(val, assets_root)
            # Graceful dev fallback if assets/avatar_bases not populated yet in dev repo checkout
            if not is_standalone_mode() and key == "avatar_base_dir" and not pathlib.Path(resolved).is_dir():
                legacy_dir = pathlib.Path.home() / "Desktop" / "数字人底片_去字"
                if legacy_dir.is_dir():
                    resolved = str(legacy_dir)
            if not is_standalone_mode() and key == "cta_avatar" and not pathlib.Path(resolved).is_file():
                legacy_ava = pathlib.Path.home() / "Desktop" / "头像.jpg"
                if legacy_ava.is_file():
                    resolved = str(legacy_ava)
            paths[key] = resolved

    raw_bgm = paths.get("bgm_pool") or []
    paths["bgm_pool"] = [_resolve_asset_path(str(x), assets_root) for x in raw_bgm if str(x).strip()]

    py_exe = get_python_executable()
    for py_key in ("venv_main_python", "venv_audio_python"):
        raw_py = str(paths.get(py_key) or "").strip()
        if not raw_py or raw_py == "auto" or not pathlib.Path(raw_py).expanduser().is_file():
            resolved_py = py_exe
            if py_key == "venv_audio_python" and not is_standalone_mode():
                import importlib.util
                if importlib.util.find_spec("faster_whisper") is None:
                    dev_audio_py = pathlib.Path.home() / "dsh_cache" / ".venv_audio" / "bin" / "python"
                    if dev_audio_py.is_file():
                        resolved_py = str(dev_audio_py)
            paths[py_key] = resolved_py

    prof["paths"] = paths
    return prof


def load_voice_preset(profile: dict[str, Any]) -> dict[str, Any]:
    vp_path = resolve_repo_path(profile["voice_preset"])
    vp = json.loads(vp_path.read_text(encoding="utf-8"))
    ov_path = get_voice_override_path() or (REPO_ROOT / "configs" / ".voice_preset_local.json")
    if ov_path and ov_path.is_file():
        try:
            ov = json.loads(ov_path.read_text(encoding="utf-8"))
            if isinstance(ov, dict):
                # Allow customer voice_id / speed / model override while strictly protecting v4 audio red lines
                for safe_k in ("voice_id", "speed", "model"):
                    if ov.get(safe_k) not in (None, ""):
                        vp[safe_k] = ov[safe_k]
                vp["voice_modify"] = None
        except Exception:
            pass
    return vp


def load_env_key(env_file: str | pathlib.Path, key_name: str) -> str:
    env_val = os.environ.get(key_name, "").strip()
    if env_val:
        return env_val
    p = pathlib.Path(env_file).expanduser()
    if not p.is_file():
        raise RuntimeError(f"Secret file not found: {p} (needed {key_name})")
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.replace("export ", "", 1).split("=", 1)
        if k.strip() == key_name:
            return v.strip().strip("\"'")
    raise RuntimeError(f"{key_name} not found in {p}")


def clear_proxy_env() -> None:
    os.environ.pop("ALL_PROXY", None)
    os.environ.pop("all_proxy", None)


# ---------------------------------------------------------------------------
# Workbench-compatible state.json State Machine
# ---------------------------------------------------------------------------

def state_path(run_dir: pathlib.Path) -> pathlib.Path:
    return run_dir / "state.json"


def read_state_readonly(run_dir: pathlib.Path) -> dict[str, Any] | None:
    """Read state.json without creating or mutating any files (safe for legacy archive dirs)."""
    sp = state_path(run_dir)
    if not sp.is_file():
        return None
    try:
        return json.loads(sp.read_text(encoding="utf-8"))
    except Exception:
        return None


def is_legacy_archived_state(state: dict[str, Any] | None) -> bool:
    """Legacy runs lack explicit review_status or are marked is_archived=True."""
    if not state:
        return True
    if state.get("is_archived") is True:
        return True
    if not state.get("review_status"):
        return True
    return False


def init_or_load_state(
    run_dir: pathlib.Path,
    topic_id: str | None = None,
    profile_id: str | None = None,
    review_status: str | None = None,
    source: dict[str, Any] | None = None,
    is_archived: bool | None = None,
) -> dict[str, Any]:
    run_dir.mkdir(parents=True, exist_ok=True)
    with _get_run_lock(run_dir):
        sp = state_path(run_dir)
        if sp.is_file():
            state = json.loads(sp.read_text(encoding="utf-8"))
            dirty = False
            if review_status and not state.get("review_status"):
                state["review_status"] = review_status
                dirty = True
            if source and not state.get("source"):
                state["source"] = source
                dirty = True
            if is_archived is not None and "is_archived" not in state:
                state["is_archived"] = is_archived
                dirty = True
            if dirty:
                _save_state_unlocked(run_dir, state)
            return state
        state: dict[str, Any] = {
            "schema_version": "v4.2",
            "topic_id": topic_id or run_dir.name,
            "profile_id": profile_id or "baoyan_xuejie",
            "created_at": utc_now_iso(),
            "updated_at": utc_now_iso(),
            "overall_status": "pending",
            "review_status": review_status or "script_pending",
            "is_archived": bool(is_archived) if is_archived is not None else False,
            "source": source or {},
            "script_rev": 1,
            "approved_script_rev": None,
            "approved_script_hash": None,
            "script_locked": False,
            "video_version": 0,
            "approved_video_version": None,
            "approved_at": None,
            "exported_path": None,
            "active_job": None,
            "error_info": None,
            "rework_history": [],
            "external_tasks": [],
            "cost_cny": {
                "minimax_est": 0.0,
                "runninghub_actual": 0.0,
                "deepseek_est": 0.0,
                "total": 0.0,
            },
            "steps": {
                s: {"status": "pending", "updated_at": None, "summary": {}, "error": None}
                for s in PIPELINE_STEPS
            },
        }
        _save_state_unlocked(run_dir, state)
        return state


def _save_state_unlocked(run_dir: pathlib.Path, state: dict[str, Any]) -> None:
    state["updated_at"] = utc_now_iso()
    costs = state.setdefault("cost_cny", {})
    costs["total"] = round(
        float(costs.get("minimax_est", 0.0))
        + float(costs.get("wavespeed_actual", 0.0))
        + float(costs.get("runninghub_actual", 0.0))
        + float(costs.get("deepseek_est", 0.0)),
        4,
    )
    # Derive overall machine status for workbench badges
    statuses = [state["steps"][s]["status"] for s in PIPELINE_STEPS if s in state.get("steps", {})]
    if any(st == "failed" for st in statuses):
        state["overall_status"] = "failed"
    elif any(st == "running" for st in statuses):
        state["overall_status"] = "running"
    elif statuses and all(st == "done" for st in statuses):
        state["overall_status"] = "done"
    elif any(st == "waiting_review" for st in statuses):
        state["overall_status"] = "waiting_review"
    else:
        state["overall_status"] = "in_progress" if any(st == "done" for st in statuses) else "pending"
    atomic_write_json(state_path(run_dir), state)


def save_state(run_dir: pathlib.Path, state: dict[str, Any]) -> None:
    with _get_run_lock(run_dir):
        _save_state_unlocked(run_dir, state)


def update_state_atomic(run_dir: pathlib.Path, mutator: Any) -> dict[str, Any]:
    """Thread-safe atomic read-modify-write on state.json."""
    with _get_run_lock(run_dir):
        sp = state_path(run_dir)
        state = json.loads(sp.read_text(encoding="utf-8")) if sp.is_file() else {}
        if not state:
            state = {
                "schema_version": "v4.2",
                "topic_id": run_dir.name,
                "profile_id": "baoyan_xuejie",
                "created_at": utc_now_iso(),
                "updated_at": utc_now_iso(),
                "overall_status": "pending",
                "cost_cny": {"minimax_est": 0.0, "runninghub_actual": 0.0, "deepseek_est": 0.0, "total": 0.0},
                "steps": {s: {"status": "pending", "updated_at": None, "summary": {}, "error": None} for s in PIPELINE_STEPS},
            }
        mutator(state)
        _save_state_unlocked(run_dir, state)
        return state


def set_step_status(
    run_dir: pathlib.Path,
    step: str,
    status: str,
    summary: dict[str, Any] | None = None,
    error: str | None = None,
    cost_update: dict[str, float] | None = None,
) -> dict[str, Any]:
    def _mut(state: dict[str, Any]) -> None:
        steps = state.setdefault("steps", {})
        entry = steps.setdefault(step, {"status": "pending", "updated_at": None, "summary": {}, "error": None})
        entry["status"] = status
        entry["updated_at"] = utc_now_iso()
        if summary is not None:
            entry["summary"] = summary
        entry["error"] = error
        if cost_update:
            costs = state.setdefault("cost_cny", {})
            for k, v in cost_update.items():
                costs[k] = round(float(v), 4)

    return update_state_atomic(run_dir, _mut)


# ---------------------------------------------------------------------------
# TTS Text Sanitization & Script Validation
# ---------------------------------------------------------------------------

PAUSE_TAG_RE = re.compile(r"<#\s*[\d.]+\s*#>")


def normalize_tts_text(text: str, pron_map: dict[str, str]) -> str:
    """Apply pronunciation map and eliminate high-risk pause+exclamation pitch glitch triggers."""
    out = text
    # Remove any explicit <#0.xx#> pause tags right before exclamation clauses (root cause of MiniMax falsetto glitch)
    out = PAUSE_TAG_RE.sub("", out)
    # Apply pronunciation replacements longest-key first
    for src in sorted(pron_map.keys(), key=len, reverse=True):
        dst = pron_map[src]
        # Avoid replacing inside already-normalized words; word boundary for pure ASCII keys
        if re.fullmatch(r"[A-Za-z0-9]+", src):
            out = re.sub(rf"(?<![A-Za-z0-9]){re.escape(src)}(?![A-Za-z0-9])", dst, out)
        else:
            out = out.replace(src, dst)
    # Soften exclamation marks to period/comma where appropriate? Keep natural punctuation, just clean double punct
    out = re.sub(r"[，,]{2,}", "，", out)
    return out.strip()


def validate_script_dict(
    script: dict[str, Any],
    profile: dict[str, Any],
    *,
    allow_deleted_segments: bool = False,
) -> list[str]:
    """Return a list of validation errors (empty list == valid). Supports both v4.2 14-seg, v5.0 multi-duration & post-delete rework."""
    from .script_structure import (
        VALID_CARD_TEMPLATES,
        VALID_VISUAL_TYPES,
        resolve_script_structure,
    )

    errors: list[str] = []
    segs = script.get("segments") or []
    st = resolve_script_structure(script, profile)
    tier = st["duration_tier"]
    spec = st["tier_spec"]

    has_deleted = bool(allow_deleted_segments or script.get("rework_deleted_segments"))
    min_segs, max_segs = spec["seg_count_range"]
    actual_ids = [s.get("id") for s in segs]

    if has_deleted:
        # Post-delete rework script: allow fewer/non-contiguous segment IDs as long as unique, well-formed, and >= 3 segs
        if len(segs) < 3:
            errors.append(f"删句后正文至少需保留 3 句（当前仅剩 {len(segs)} 句）")
        if len(set(actual_ids)) != len(actual_ids) or any(not isinstance(x, str) or not x.startswith("seg_") for x in actual_ids):
            errors.append(f"段落编号存在重复或格式错误: {actual_ids[:6]}")
        if isinstance(script.get("paragraphs"), list) and script.get("paragraphs"):
            covered = [sid for p in st["paragraphs"] for sid in (p.get("seg_ids") or [])]
            if covered != actual_ids:
                errors.append(f"段落分组与当前句子编号未对齐（{len(covered)} vs {len(actual_ids)}）")
    elif st["is_legacy_v4"] or (tier == "short" and not script.get("paragraphs")):
        expected_ids = [f"seg_{i:02d}" for i in range(1, 15)]
        if actual_ids != expected_ids:
            errors.append(f"短片文案应包含 14 句（seg_01..seg_14），当前为 {len(actual_ids)} 句")
    else:
        if not (min_segs <= len(segs) <= max_segs):
            errors.append(f"当前「{tier}」档位需要 {min_segs}–{max_segs} 句，实际为 {len(segs)} 句")
        expected_ids = [f"seg_{i:02d}" for i in range(1, len(segs) + 1)]
        if actual_ids != expected_ids:
            errors.append(f"句子编号必须连续（seg_01..seg_{len(segs):02d}）")

        # Validate paragraph coverage when explicit paragraphs are provided
        if isinstance(script.get("paragraphs"), list) and script.get("paragraphs"):
            covered = []
            for p in st["paragraphs"]:
                covered.extend(p["seg_ids"])
            if covered != expected_ids:
                errors.append(
                    f"段落分组必须按顺序完整覆盖全部句子（已覆盖 {len(covered)} / {len(expected_ids)}）"
                )

    title = script.get("title_recommended") or {}
    if not title.get("line1") or not title.get("line2"):
        errors.append("请补全顶部主标题（第 1 行和第 2 行不能为空）")

    full_text = "".join(str(s.get("text", "")) for s in segs)
    zh_chars = len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z]", full_text))
    safe_min, safe_max = spec["safe_chars_range"]
    if has_deleted:
        safe_min = max(60, safe_min - 180)
    if zh_chars < safe_min or zh_chars > safe_max:
        errors.append(f"全文有效字数为 {zh_chars} 字，超出安全范围 [{safe_min}, {safe_max}] 字")

    banned = profile.get("banned_words") or []
    hit_details: list[str] = []
    for w in banned:
        if not w or w not in full_text:
            continue
        seg_locs = [f"第{idx}句" for idx, s in enumerate(segs, 1) if w in str(s.get("text", ""))]
        loc_txt = f"（{'、'.join(seg_locs[:3])}）" if seg_locs else ""
        hit_details.append(f"「{w}」{loc_txt}")
    if hit_details:
        errors.append(f"包含平台禁用绝对化词汇：{'、'.join(hit_details)}，请改写后再保存")

    for idx, s in enumerate(segs, 1):
        sid = s.get("id")
        if PAUSE_TAG_RE.search(str(s.get("text", ""))):
            errors.append(f"第{idx}句（{sid}）包含原始停顿标签 <#...#>，请删除后再保存")
        vt = s.get("visual_type")
        if vt is not None and vt not in VALID_VISUAL_TYPES:
            errors.append(f"第{idx}句（{sid}）的画面类型「{vt}」无效")
        if vt == "info_card":
            cs = s.get("card_spec")
            if not isinstance(cs, dict) or cs.get("template") not in VALID_CARD_TEMPLATES:
                errors.append(f"第{idx}句（{sid}）为信息卡画面，但缺少合法的信息卡模板配置")

    return errors


# ---------------------------------------------------------------------------
# Acoustic & Spectral Diagnostics (Zero-bloat Audio QA)
# ---------------------------------------------------------------------------

def analyze_wav_metrics(wav_path: str | pathlib.Path) -> dict[str, Any]:
    with wave.open(str(wav_path), "rb") as wf:
        sr, ch, nf = wf.getframerate(), wf.getnchannels(), wf.getnframes()
        x = np.frombuffer(wf.readframes(nf), dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    dur = len(x) / float(sr)
    rms_db = float(20 * np.log10(np.sqrt(np.mean(x**2)) + 1e-12))
    peak_db = float(20 * np.log10(np.max(np.abs(x)) + 1e-12))
    clips = int(np.sum(np.abs(x) >= 0.999))

    spec = np.abs(np.fft.rfft(x)) ** 2
    freqs = np.fft.rfftfreq(len(x), 1.0 / sr)
    tot = float(np.sum(spec)) + 1e-12

    def band(lo: float, hi: float) -> float:
        m = (freqs >= lo) & (freqs < hi)
        return round(float(10 * np.log10(np.sum(spec[m]) / tot + 1e-12)), 2)

    # 100ms sliding window HF ratio detector (catches sudden falsetto / metallic squeak glitches)
    step = int(sr * 0.1)
    max_hf = 0.0
    max_hf_t = 0.0
    for i in range(0, max(1, len(x) - step), step):
        seg = x[i : i + step]
        if float(np.sqrt(np.mean(seg**2))) < 0.025:
            continue
        sp = np.abs(np.fft.rfft(seg)) ** 2
        fr = np.fft.rfftfreq(len(seg), 1.0 / sr)
        hf = float(np.sum(sp[(fr >= 2500) & (fr < 8000)]) / (np.sum(sp) + 1e-12))
        if hf > max_hf:
            max_hf = hf
            max_hf_t = i / float(sr)

    return {
        "duration_sec": round(dur, 3),
        "rms_db": round(rms_db, 2),
        "peak_db": round(peak_db, 2),
        "clips": clips,
        "bands_db": {
            "low_80_250": band(80, 250),
            "mid_250_1k": band(250, 1000),
            "pres_1k_3k": band(1000, 3000),
            "crisp_3k_6.5k": band(3000, 6500),
            "air_6.5k_14k": band(6500, 14000),
        },
        "max_hf_spike": round(max_hf, 3),
        "max_hf_spike_at_sec": round(max_hf_t, 2),
    }


def analyze_wav_windows(wav_path: str | pathlib.Path, window_sec: float = 15.0) -> list[dict[str, Any]]:
    """Compute per-window loudness/clipping metrics across the entire WAV (not just first 16s)."""
    with wave.open(str(wav_path), "rb") as wf:
        sr, ch, nf = wf.getframerate(), wf.getnchannels(), wf.getnframes()
        x = np.frombuffer(wf.readframes(nf), dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    win_n = max(1, int(round(window_sec * sr)))
    total_n = len(x)
    windows: list[dict[str, Any]] = []
    pos = 0
    idx = 1
    while pos < total_n:
        end = min(total_n, pos + win_n)
        seg = x[pos:end]
        if len(seg) < int(0.5 * sr) and windows:
            # Merge tiny trailing tail (<0.5s) into last window
            prev = windows[-1]
            prev_s = int(round(prev["start_sec"] * sr))
            seg = x[prev_s:end]
            rms_db = float(20 * np.log10(np.sqrt(np.mean(seg**2)) + 1e-12))
            peak_db = float(20 * np.log10(np.max(np.abs(seg)) + 1e-12))
            clips = int(np.sum(np.abs(seg) >= 0.999))
            prev["end_sec"] = round(end / float(sr), 2)
            prev["rms_db"] = round(rms_db, 2)
            prev["peak_db"] = round(peak_db, 2)
            prev["clips"] = clips
            break
        rms_db = float(20 * np.log10(np.sqrt(np.mean(seg**2)) + 1e-12))
        peak_db = float(20 * np.log10(np.max(np.abs(seg)) + 1e-12))
        clips = int(np.sum(np.abs(seg) >= 0.999))
        windows.append({
            "window": idx,
            "start_sec": round(pos / float(sr), 2),
            "end_sec": round(end / float(sr), 2),
            "rms_db": round(rms_db, 2),
            "peak_db": round(peak_db, 2),
            "clips": clips,
        })
        pos = end
        idx += 1
    return windows
