#!/usr/bin/env python3
"""Shared config, state machine, TTS sanitizer, and audio diagnostics for v4 pipeline."""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import wave
from typing import Any

import numpy as np

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_PROFILE_PATH = REPO_ROOT / "configs/account_baoyan.json"

PIPELINE_STEPS = [
    "script",   # Step 1-2: script.json validated & ready
    "audio",    # Step 3: MiniMax TTS + FredTalk mastering + Whisper alignment + Audio QA
    "broll",    # Step 4: Anti-dup 16-shot B-roll plan + preview sheet
    "lipsync",  # Step 5: Avatar base rotation + Sparse 5-anchor LatentSync
    "render",   # Step 6: render.py 0dB mix + verify + 12-frame contact sheet
]


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def resolve_repo_path(p: str | pathlib.Path) -> pathlib.Path:
    path = pathlib.Path(p).expanduser()
    if path.is_absolute():
        return path
    return (REPO_ROOT / path).resolve()


def load_profile(profile_path: str | pathlib.Path | None = None) -> dict[str, Any]:
    path = resolve_repo_path(profile_path or DEFAULT_PROFILE_PATH)
    return json.loads(path.read_text(encoding="utf-8"))


def load_voice_preset(profile: dict[str, Any]) -> dict[str, Any]:
    vp_path = resolve_repo_path(profile["voice_preset"])
    return json.loads(vp_path.read_text(encoding="utf-8"))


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


def init_or_load_state(run_dir: pathlib.Path, topic_id: str | None = None, profile_id: str | None = None) -> dict[str, Any]:
    run_dir.mkdir(parents=True, exist_ok=True)
    sp = state_path(run_dir)
    if sp.is_file():
        return json.loads(sp.read_text(encoding="utf-8"))
    state = {
        "schema_version": "v4.1",
        "topic_id": topic_id or run_dir.name,
        "profile_id": profile_id or "baoyan_xuejie",
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
        "overall_status": "pending",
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
    save_state(run_dir, state)
    return state


def save_state(run_dir: pathlib.Path, state: dict[str, Any]) -> None:
    state["updated_at"] = utc_now_iso()
    costs = state.setdefault("cost_cny", {})
    costs["total"] = round(
        float(costs.get("minimax_est", 0.0))
        + float(costs.get("runninghub_actual", 0.0))
        + float(costs.get("deepseek_est", 0.0)),
        4,
    )
    # Derive overall status for workbench badges
    statuses = [state["steps"][s]["status"] for s in PIPELINE_STEPS if s in state["steps"]]
    if any(st == "failed" for st in statuses):
        state["overall_status"] = "failed"
    elif any(st == "running" for st in statuses):
        state["overall_status"] = "running"
    elif all(st == "done" for st in statuses):
        state["overall_status"] = "done"
    elif any(st == "waiting_review" for st in statuses):
        state["overall_status"] = "waiting_review"
    else:
        state["overall_status"] = "in_progress" if any(st == "done" for st in statuses) else "pending"
    state_path(run_dir).write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def set_step_status(
    run_dir: pathlib.Path,
    step: str,
    status: str,
    summary: dict[str, Any] | None = None,
    error: str | None = None,
    cost_update: dict[str, float] | None = None,
) -> dict[str, Any]:
    state = init_or_load_state(run_dir)
    entry = state["steps"].setdefault(step, {"status": "pending", "updated_at": None, "summary": {}, "error": None})
    entry["status"] = status
    entry["updated_at"] = utc_now_iso()
    if summary is not None:
        entry["summary"] = summary
    entry["error"] = error
    if cost_update:
        for k, v in cost_update.items():
            state["cost_cny"][k] = round(float(v), 4)
    save_state(run_dir, state)
    return state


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


def validate_script_dict(script: dict[str, Any], profile: dict[str, Any]) -> list[str]:
    """Return a list of validation errors (empty list == valid)."""
    errors: list[str] = []
    segs = script.get("segments") or []
    expected_ids = [f"seg_{i:02d}" for i in range(1, 15)]
    actual_ids = [s.get("id") for s in segs]
    if actual_ids != expected_ids:
        errors.append(f"Expected 14 segments seg_01..seg_14, got {len(actual_ids)}: {actual_ids[:5]}...")

    title = script.get("title_recommended") or {}
    if not title.get("line1") or not title.get("line2"):
        errors.append("Missing title_recommended.line1 or line2")

    full_text = "".join(str(s.get("text", "")) for s in segs)
    zh_chars = len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z]", full_text))
    if zh_chars < 260 or zh_chars > 620:
        errors.append(f"Total text length {zh_chars} chars outside safe range [260, 620]")

    banned = profile.get("banned_words") or []
    hits = [w for w in banned if w in full_text]
    if hits:
        errors.append(f"Contains banned absolute words: {hits}")

    for s in segs:
        if PAUSE_TAG_RE.search(str(s.get("text", ""))):
            errors.append(f"{s.get('id')} contains raw pause tag <#...#> in display text")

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
