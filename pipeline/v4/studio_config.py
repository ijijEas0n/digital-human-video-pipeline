#!/usr/bin/env python3
"""Configurable Studio settings loader (paths, budgets, QA thresholds, speed tiers)."""
from __future__ import annotations

import json
import os
import pathlib
from typing import Any

from .common import REPO_ROOT, atomic_write_json
from .runtime_paths import (
    get_default_export_dir,
    get_livestreams_root,
    get_settings_path,
    is_standalone_mode,
)

DEFAULT_SETTINGS_PATH = REPO_ROOT / "configs/studio_settings.json"

FALLBACK_SETTINGS: dict[str, Any] = {
    "schema_version": "1.0",
    "transcript_roots": [],
    "export_dir": "~/Desktop",
    "budgets": {
        "single_video_cap_cny": 3.0,
        "batch_cap_cny": 20.0,
        "rework_confirm_threshold_cny": 1.0,
    },
    "concurrency": {
        "max_concurrent_jobs": 2,
        "max_audio_heal_retries": 2,
    },
    "speed_tiers": {
        "slow": 1.04,
        "normal": 1.09,
        "fast": 1.13,
    },
    "time_lock": {
        "min_gap_sec": 0.08,
        "max_atempo_ratio": 1.08,
    },
    "subtitle_style": {
        "font": "songti_bold",
        "font_size": 67,
        "center_y": 1495,
    },
    "audio_mix": {
        "voice_gain_db": 0.0,
        "bgm_gain_db": -32.0,
        "bgm_muted": False,
    },
    "disclaimer": {
        "enabled": True,
        "lines": [
            "本内容为个人经验分享 不构成录取承诺",
            "具体政策以各院校官方通知为准",
            "本视频部分采用AI技术",
        ],
    },
    "audio_qa": {
        "hard_rms_min_db": -18.5,
        "hard_rms_max_db": -13.5,
        "soft_rms_min_db": -17.5,
        "soft_rms_max_db": -14.2,
        "hard_min_match_ratio": 0.45,
        "dual_trigger_low_db": -8.7,
        "dual_trigger_hf_spike": 0.82,
        "soft_low_db": -8.6,
        "soft_hf_spike": 0.78,
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_studio_settings(path: pathlib.Path | None = None) -> dict[str, Any]:
    cfg_path = path or get_settings_path()
    settings = dict(FALLBACK_SETTINGS)
    if is_standalone_mode():
        settings["export_dir"] = str(get_default_export_dir())
    # Always inherit repo defaults first when standalone config file does not exist yet
    if cfg_path != DEFAULT_SETTINGS_PATH and DEFAULT_SETTINGS_PATH.is_file():
        try:
            repo_defaults = json.loads(DEFAULT_SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(repo_defaults, dict):
                settings = _deep_merge(settings, repo_defaults)
                if is_standalone_mode():
                    settings["export_dir"] = str(get_default_export_dir())
        except Exception:
            pass
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                settings = _deep_merge(settings, loaded)
        except Exception:
            pass
    env_roots = os.environ.get("STUDIO_TRANSCRIPT_ROOTS", "").strip()
    if env_roots:
        settings["transcript_roots"] = [p.strip() for p in env_roots.split(os.pathsep) if p.strip()]
    else:
        roots = [str(p).strip() for p in (settings.get("transcript_roots") or []) if str(p).strip()]
        live_root = str(get_livestreams_root())
        if live_root not in roots:
            roots.insert(0, live_root)
        if not is_standalone_mode() and str(REPO_ROOT) not in roots:
            roots.append(str(REPO_ROOT))
        settings["transcript_roots"] = roots
    env_export = os.environ.get("STUDIO_EXPORT_DIR", "").strip()
    if env_export:
        settings["export_dir"] = env_export
    return settings


def get_transcript_roots(settings: dict[str, Any] | None = None) -> list[pathlib.Path]:
    cfg = settings or load_studio_settings()
    return [pathlib.Path(p).expanduser() for p in (cfg.get("transcript_roots") or [])]


def get_export_dir(settings: dict[str, Any] | None = None) -> pathlib.Path:
    cfg = settings or load_studio_settings()
    return pathlib.Path(cfg.get("export_dir") or str(get_default_export_dir())).expanduser().resolve()


ALLOWED_SUBTITLE_FONTS = ("songti_bold", "songti_regular", "bold")


def normalize_subtitle_style(raw: dict[str, Any] | None, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    base = dict(FALLBACK_SETTINGS["subtitle_style"])
    if isinstance(fallback, dict):
        base.update({k: v for k, v in fallback.items() if v is not None})
    if isinstance(raw, dict):
        if raw.get("font") in ALLOWED_SUBTITLE_FONTS:
            base["font"] = str(raw["font"])
        if raw.get("font_size") is not None:
            base["font_size"] = max(48, min(88, int(round(float(raw["font_size"])))))
        if raw.get("center_y") is not None:
            base["center_y"] = max(1080, min(1555, int(round(float(raw["center_y"])))))
    return base


def save_default_subtitle_style(style: dict[str, Any], path: pathlib.Path | None = None) -> dict[str, Any]:
    cfg_path = path or get_settings_path()
    existing = {}
    if cfg_path.is_file():
        try:
            existing = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    norm = normalize_subtitle_style(style, fallback=existing.get("subtitle_style"))
    existing["subtitle_style"] = norm
    atomic_write_json(cfg_path, existing)
    return norm


def normalize_audio_mix(raw: dict[str, Any] | None, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    base = dict(FALLBACK_SETTINGS["audio_mix"])
    if isinstance(fallback, dict):
        base.update({k: v for k, v in fallback.items() if v is not None})
    if isinstance(raw, dict):
        if raw.get("voice_gain_db") is not None:
            base["voice_gain_db"] = round(max(-6.0, min(4.0, float(raw["voice_gain_db"]))), 1)
        if raw.get("bgm_gain_db") is not None:
            base["bgm_gain_db"] = round(max(-50.0, min(-16.0, float(raw["bgm_gain_db"]))), 1)
        if raw.get("bgm_muted") is not None:
            base["bgm_muted"] = bool(raw["bgm_muted"])
    return base


def save_default_audio_mix(mix: dict[str, Any], path: pathlib.Path | None = None) -> dict[str, Any]:
    cfg_path = path or get_settings_path()
    existing = {}
    if cfg_path.is_file():
        try:
            existing = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    norm = normalize_audio_mix(mix, fallback=existing.get("audio_mix"))
    existing["audio_mix"] = norm
    atomic_write_json(cfg_path, existing)
    return norm


def normalize_disclaimer(raw: dict[str, Any] | None, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    base_enabled = True
    base_lines = list(FALLBACK_SETTINGS["disclaimer"]["lines"])
    if isinstance(fallback, dict):
        if fallback.get("enabled") is not None:
            base_enabled = bool(fallback["enabled"])
        if isinstance(fallback.get("lines"), list):
            base_lines = [str(x).strip()[:40] for x in fallback["lines"] if str(x).strip()][:3]
    if isinstance(raw, dict):
        if raw.get("enabled") is not None:
            base_enabled = bool(raw["enabled"])
        if isinstance(raw.get("lines"), list):
            base_lines = [str(x).strip()[:40] for x in raw["lines"] if str(x).strip()][:3]
    return {"enabled": base_enabled, "lines": base_lines}


def save_default_disclaimer(disc: dict[str, Any], path: pathlib.Path | None = None) -> dict[str, Any]:
    cfg_path = path or get_settings_path()
    existing = {}
    if cfg_path.is_file():
        try:
            existing = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    norm = normalize_disclaimer(disc, fallback=existing.get("disclaimer"))
    existing["disclaimer"] = norm
    atomic_write_json(cfg_path, existing)
    return norm
