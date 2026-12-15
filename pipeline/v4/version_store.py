#!/usr/bin/env python3
"""Immutable per-version video/audio/subtitle/broll snapshot store (backward-compatible with legacy runs)."""
from __future__ import annotations

import json
import pathlib
import re
import shutil
from typing import Any

from .common import atomic_write_json, utc_now_iso

VERSION_ARTIFACTS = (
    "final.mp4",
    "voice.wav",
    "voice_meta.json",
    "subtitles_aligned.json",
    "subtitle_overrides.json",
    "subtitle_style.json",
    "audio_mix.json",
    "disclaimer.json",
    "broll_plan.json",
    "avatar_chunks_manifest.json",
    "script.json",
    "audio_qa.json",
    "verify_result.json",
    "contact.jpg",
)


def _read_json(p: pathlib.Path) -> dict[str, Any] | None:
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def list_video_versions(run_dir: pathlib.Path) -> list[dict[str, Any]]:
    """Discover all valid video versions (supports both versions/vN/ and legacy final_vN.mp4 / final.mp4)."""
    versions: list[dict[str, Any]] = []
    vroot = run_dir / "versions"
    if vroot.is_dir():
        found_nums: list[int] = []
        for sub in vroot.iterdir():
            m = re.fullmatch(r"v(\d+)", sub.name)
            if m and sub.is_dir() and (sub / "final.mp4").is_file():
                found_nums.append(int(m.group(1)))
        for num in sorted(found_nums):
            vdir = vroot / f"v{num}"
            mp4 = vdir / "final.mp4"
            meta = _read_json(vdir / "version_meta.json") or {}
            versions.append({
                "version": f"v{num}",
                "version_num": num,
                "file": f"versions/v{num}/final.mp4",
                "voice_file": f"versions/v{num}/voice.wav" if (vdir / "voice.wav").is_file() else ("voice.wav" if (run_dir / "voice.wav").is_file() else None),
                "size_mb": round(mp4.stat().st_size / (1024 * 1024), 2),
                "created_at": meta.get("created_at"),
                "rework_summary": meta.get("rework_summary"),
                "has_snapshot": True,
            })

    if versions:
        return versions

    # Backward compatibility for legacy / Phase 0 directories (read-only, never modifies legacy files)
    for num in range(1, 10):
        fname = f"final_v{num}.mp4"
        p = run_dir / fname
        if p.is_file():
            versions.append({
                "version": f"v{num}",
                "version_num": num,
                "file": fname,
                "voice_file": f"voice_v{num}.wav" if (run_dir / f"voice_v{num}.wav").is_file() else ("voice.wav" if (run_dir / "voice.wav").is_file() else None),
                "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
                "created_at": None,
                "rework_summary": None,
                "has_snapshot": False,
            })
    if not versions and (run_dir / "final.mp4").is_file():
        p = run_dir / "final.mp4"
        versions.append({
            "version": "v1",
            "version_num": 1,
            "file": "final.mp4",
            "voice_file": "voice.wav" if (run_dir / "voice.wav").is_file() else None,
            "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
            "created_at": None,
            "rework_summary": None,
            "has_snapshot": False,
        })
    return versions


def latest_version_num(run_dir: pathlib.Path) -> int:
    vs = list_video_versions(run_dir)
    return max((v["version_num"] for v in vs), default=0)


def snapshot_current_to_version(
    run_dir: pathlib.Path,
    version_num: int,
    rework_summary: dict[str, Any] | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Atomically snapshot current run_dir deliverables into versions/v{version_num}/."""
    vdir = run_dir / "versions" / f"v{version_num}"
    if vdir.exists() and not overwrite:
        raise FileExistsError(f"Version v{version_num} already exists in {run_dir.name}")
    tmp_dir = run_dir / "versions" / f".v{version_num}.staging"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    try:
        for fname in VERSION_ARTIFACTS:
            src = run_dir / fname
            if src.is_file():
                shutil.copy2(src, tmp_dir / fname)
                copied.append(fname)
        if "final.mp4" not in copied:
            raise FileNotFoundError(f"Cannot snapshot v{version_num}: final.mp4 missing")
        meta = {
            "version": f"v{version_num}",
            "version_num": version_num,
            "created_at": utc_now_iso(),
            "files": copied,
            "rework_summary": rework_summary,
        }
        atomic_write_json(tmp_dir / "version_meta.json", meta)
        if vdir.exists():
            shutil.rmtree(vdir)
        tmp_dir.replace(vdir)
        return meta
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def ensure_v1_snapshot_if_missing(run_dir: pathlib.Path) -> None:
    """Before mutating a run during rework, preserve existing final.mp4 as versions/v1 if no snapshot exists."""
    if not (run_dir / "versions" / "v1" / "final.mp4").is_file() and (run_dir / "final.mp4").is_file():
        snapshot_current_to_version(run_dir, 1, rework_summary={"origin": "initial_v1"})


def apply_subtitle_overrides(
    subtitles_aligned: dict[str, Any] | None,
    overrides: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Overlay display-only subtitle corrections without mutating locked script.json."""
    if not subtitles_aligned:
        return None
    if not overrides or not overrides.get("items"):
        return subtitles_aligned
    out = json.loads(json.dumps(subtitles_aligned))
    subs = out.get("subtitles") or []
    by_idx: dict[int, str] = {}
    for item in overrides["items"]:
        idx = item.get("sub_idx")
        new_text = item.get("new_text")
        if isinstance(idx, int) and 0 <= idx < len(subs) and isinstance(new_text, str):
            by_idx[idx] = new_text
    for idx, txt in by_idx.items():
        subs[idx]["text"] = txt
        subs[idx]["overridden"] = True
    out["has_overrides"] = bool(by_idx)
    return out


def get_version_bundle(run_dir: pathlib.Path, version: str | None = None) -> dict[str, Any]:
    """Return consistent version-aligned video, audio, subtitles, broll, script, and QA data."""
    versions = list_video_versions(run_dir)
    if not versions:
        return {
            "version": None,
            "file": None,
            "voice_file": "voice.wav" if (run_dir / "voice.wav").is_file() else None,
            "voice_meta": _read_json(run_dir / "voice_meta.json"),
            "subtitles_aligned": apply_subtitle_overrides(
                _read_json(run_dir / "subtitles_aligned.json"),
                _read_json(run_dir / "subtitle_overrides.json"),
            ),
            "subtitle_overrides": _read_json(run_dir / "subtitle_overrides.json"),
            "subtitle_style": _read_json(run_dir / "subtitle_style.json"),
            "audio_mix": _read_json(run_dir / "audio_mix.json"),
            "disclaimer": _read_json(run_dir / "disclaimer.json"),
            "broll_plan": _read_json(run_dir / "broll_plan.json"),
            "audio_qa": _read_json(run_dir / "audio_qa.json"),
            "verify_result": _read_json(run_dir / "verify_result.json"),
            "script": _read_json(run_dir / "script.json"),
        }

    chosen = versions[-1]
    if version:
        match = next((v for v in versions if v["version"] == version), None)
        if match:
            chosen = match

    if chosen["has_snapshot"]:
        vdir = run_dir / "versions" / chosen["version"]
        subs = _read_json(vdir / "subtitles_aligned.json") or _read_json(run_dir / "subtitles_aligned.json")
        ov = _read_json(vdir / "subtitle_overrides.json")
        return {
            "version": chosen["version"],
            "version_num": chosen["version_num"],
            "file": chosen["file"],
            "voice_file": chosen["voice_file"],
            "voice_meta": _read_json(vdir / "voice_meta.json") or _read_json(run_dir / "voice_meta.json"),
            "subtitles_aligned": apply_subtitle_overrides(subs, ov),
            "subtitle_overrides": ov,
            "subtitle_style": _read_json(vdir / "subtitle_style.json") or _read_json(run_dir / "subtitle_style.json"),
            "audio_mix": _read_json(vdir / "audio_mix.json") or _read_json(run_dir / "audio_mix.json"),
            "disclaimer": _read_json(vdir / "disclaimer.json") or _read_json(run_dir / "disclaimer.json"),
            "broll_plan": _read_json(vdir / "broll_plan.json") or _read_json(run_dir / "broll_plan.json"),
            "audio_qa": _read_json(vdir / "audio_qa.json") or _read_json(run_dir / "audio_qa.json"),
            "verify_result": _read_json(vdir / "verify_result.json") or _read_json(run_dir / "verify_result.json"),
            "script": _read_json(vdir / "script.json") or _read_json(run_dir / "script.json"),
        }

    # Legacy fallback (e.g. Phase 0 t05_copy with final_v1.mp4 / final_v2.mp4)
    vnum = chosen["version_num"]
    subs = _read_json(run_dir / f"subtitles_aligned_v{vnum}.json") or _read_json(run_dir / "subtitles_aligned.json")
    ov = _read_json(run_dir / f"subtitle_overrides_v{vnum}.json") or _read_json(run_dir / "subtitle_overrides.json")
    return {
        "version": chosen["version"],
        "version_num": vnum,
        "file": chosen["file"],
        "voice_file": chosen["voice_file"],
        "voice_meta": _read_json(run_dir / f"voice_meta_v{vnum}.json") or _read_json(run_dir / "voice_meta.json"),
        "subtitles_aligned": apply_subtitle_overrides(subs, ov),
        "subtitle_overrides": ov,
        "subtitle_style": _read_json(run_dir / "subtitle_style.json"),
        "audio_mix": _read_json(run_dir / "audio_mix.json"),
        "disclaimer": _read_json(run_dir / "disclaimer.json"),
        "broll_plan": _read_json(run_dir / f"broll_plan_v{vnum}.json") or _read_json(run_dir / "broll_plan.json"),
        "audio_qa": _read_json(run_dir / f"audio_qa_v{vnum}.json") or _read_json(run_dir / "audio_qa.json"),
        "verify_result": _read_json(run_dir / f"verify_result_v{vnum}.json") or _read_json(run_dir / "verify_result.json"),
        "script": _read_json(run_dir / "script.json"),
    }


def resolve_version_video_path(run_dir: pathlib.Path, version: str | None = None) -> tuple[str, pathlib.Path]:
    versions = list_video_versions(run_dir)
    if not versions:
        raise FileNotFoundError("No rendered video found")
    chosen = versions[-1]
    if version:
        match = next((v for v in versions if v["version"] == version), None)
        if not match:
            raise FileNotFoundError(f"Video version not found: {version}")
        chosen = match
    p = (run_dir / chosen["file"]).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Video file missing: {p}")
    return chosen["version"], p
