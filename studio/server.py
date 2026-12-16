#!/usr/bin/env python3
"""FastAPI backend for the 2D Digital Human Video Pipeline Workbench (/api/video/*)."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from contextlib import asynccontextmanager
from typing import Any

import cv2
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.broll_manager import (
    load_broll_index,
    merge_vetted_fresh_into_index,
    vision_ingest_asset,
)
from pipeline.v4.common import (
    atomic_write_json,
    compute_script_hash,
    is_legacy_archived_state,
    load_profile,
    load_voice_preset,
    read_state_readonly,
    update_state_atomic,
    utc_now_iso,
)
from pipeline.v4.runtime_paths import (
    ensure_data_layout,
    get_app_version,
    get_data_dir,
    get_default_export_dir,
    get_hf_cache_dir,
    get_livestreams_root,
    get_profile_override_path,
    get_provider_secret_write_path,
    get_repo_script_examples_path,
    get_runs_root,
    get_script_examples_path,
    get_settings_path,
    get_thumb_cache_dir,
    get_voice_override_path,
    is_standalone_mode,
    read_provider_key,
    read_provider_key_with_source,
)
from pipeline.v4.env_readiness import (
    check_task_preflight,
    inspect_whisper_cache,
    is_stamp_fresh,
    load_readiness_stamp,
    repair_environment,
)
from pipeline.v4.provider_verify import (
    PROVIDER_CATALOG,
    backup_provider_secret_before_overwrite,
    compute_provider_requirements,
    delete_provider_secret,
    get_cached_provider_status,
    mask_key,
    restore_provider_secret_backup,
    sanitize_and_validate_key_input,
    save_provider_status_entry,
    verify_provider_key_live,
    write_provider_secret_atomic,
)
from pipeline.v4.job_orchestrator import (
    VARIANT_ANGLES,
    StudioJobManager,
    is_allowed_transcript_path,
    list_registered_transcript_paths,
    load_cached_derivative_angles,
    load_livestream_pool,
    save_cached_derivative_angles,
)
from pipeline.v4.livestream_transcriber import (
    MEDIA_EXTENSIONS,
    LivestreamTranscribeManager,
    cleanup_livestream_item,
    count_linked_runs,
    is_valid_transcript_lines,
    load_transcribe_meta_index,
    sanitize_live_name,
)
from pipeline.v4.rework_engine import (
    build_consolidated_rework_plan,
    compile_natural_language_rework,
    locate_at_time,
    validate_and_normalize_rework_item,
)
from pipeline.v4.script_rewrite import (
    rewrite_full_script_candidate,
    rewrite_selection_candidate,
    save_script_with_rev_guard,
    suggest_selection_rewrite_options,
    validate_editable_script,
)
from pipeline.v4.script_structure import (
    DEFAULT_DURATION_TIERS,
    estimate_production_metrics,
    normalize_duration_tier,
    resolve_script_structure,
)
from pipeline.v4.step_audio import run_audio_step
from pipeline.v4.step_script_gen import (
    _extract_transcript_excerpt,
    check_topics_capacity,
    generate_script_three_stage,
    suggest_derivative_angles,
)
from pipeline.v4.studio_config import (
    get_export_dir,
    get_transcript_roots,
    load_studio_settings,
    normalize_audio_mix,
    normalize_disclaimer,
    normalize_subtitle_style,
    save_default_audio_mix,
    save_default_disclaimer,
    save_default_subtitle_style,
)
from pipeline.v4.version_store import (
    get_version_bundle,
    latest_version_num,
    list_video_versions,
    resolve_version_video_path,
)

RUNS_ROOT = get_runs_root()
THUMB_CACHE_DIR = get_thumb_cache_dir()
EXAMPLES_PATH = REPO_ROOT / "configs/script_examples.json"
WEB_DIST_DIR = REPO_ROOT / "studio" / "web" / "dist"

JOB_MANAGER = StudioJobManager(RUNS_ROOT)
TRANSCRIBE_MANAGER = LivestreamTranscribeManager()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if is_standalone_mode():
        ensure_data_layout()
    recovered = JOB_MANAGER.recover_orphaned_jobs()
    if recovered:
        print(f"[studio] Recovered {len(recovered)} orphaned jobs on startup: {recovered}", flush=True)
    rec_tr = TRANSCRIBE_MANAGER.recover_orphaned_transcriptions()
    if rec_tr:
        print(f"[studio] Cleared {rec_tr} stale dead-PID transcription job(s) on startup", flush=True)
    yield


app = FastAPI(title="Digital Human 2D Pipeline Studio", version="4.2", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _read_json(p: pathlib.Path) -> dict[str, Any] | None:
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _encode_run_id(run_dir: pathlib.Path) -> str:
    rel = run_dir.resolve().relative_to(RUNS_ROOT.resolve())
    return "__".join(rel.parts)


def _resolve_run_dir(run_id: str) -> pathlib.Path:
    if (
        not run_id
        or len(run_id) > 240
        or "/" in run_id
        or "\\" in run_id
        or ".." in run_id
        or any(ord(ch) < 32 for ch in run_id)
    ):
        raise HTTPException(status_code=400, detail="无效的任务编号")
    root_resolved = RUNS_ROOT.resolve()
    parts = [p for p in run_id.split("__") if p]
    if parts:
        candidate = (RUNS_ROOT / pathlib.Path(*parts)).resolve()
        if str(candidate).startswith(str(root_resolved) + os.sep) and candidate.is_dir():
            return candidate
    # Fallback: match discovered run directories verbatim (rescues batches whose folder name contains '__')
    for d in _discover_run_dirs():
        if _encode_run_id(d) == run_id:
            return d
    raise HTTPException(status_code=404, detail=f"未找到任务: {run_id}")


def _discover_run_dirs() -> list[pathlib.Path]:
    if not RUNS_ROOT.is_dir():
        return []
    found: list[pathlib.Path] = []
    seen: set[pathlib.Path] = set()
    for p in RUNS_ROOT.rglob("state.json"):
        d = p.parent.resolve()
        rel_parts = d.relative_to(RUNS_ROOT).parts
        if any(part.startswith("_") or part.startswith(".") or part == "versions" for part in rel_parts):
            continue
        if d not in seen:
            found.append(d)
            seen.add(d)
    for name in ("script.json", "topic.json"):
        for p in RUNS_ROOT.rglob(name):
            d = p.parent.resolve()
            rel_parts = d.relative_to(RUNS_ROOT).parts
            if any(part.startswith("_") or part.startswith(".") or part == "versions" for part in rel_parts):
                continue
            if d not in seen:
                found.append(d)
                seen.add(d)
    # Historical Phase 0 isolated copy (read-only archive experience)
    p0_copy = (RUNS_ROOT / "_phase0_exp/t05_copy").resolve()
    if p0_copy.is_dir() and p0_copy not in seen:
        found.append(p0_copy)
        seen.add(p0_copy)
    def _dir_birth_ts(d: pathlib.Path) -> float:
        st = d.stat()
        return float(getattr(st, "st_birthtime", st.st_ctime))

    found.sort(key=lambda d: (_dir_birth_ts(d), str(d)), reverse=True)
    return found


KNOWN_LINE_RANGES: dict[str, list[list[int]]] = {
    "t05_ai_transfer": [[110, 130], [1705, 1770], [2040, 2075], [3260, 3295]],
    "t05_copy": [[110, 130], [1705, 1770], [2040, 2075], [3260, 3295]],
    "deepseek_benchmark_t05_ai_transfer": [[110, 130], [1705, 1770], [2040, 2075], [3260, 3295]],
    "deepseek_benchmark_t04": [[1230, 1335], [2080, 2105], [2425, 2460]],
    "deepseek_benchmark_t04_v2": [[1230, 1335], [2080, 2105], [2425, 2460]],
    "deepseek_benchmark_t06_internship_trap": [[995, 1025], [1915, 1995]],
    "deepseek_benchmark_t07_parents_top985": [[2625, 2725]],
}


def _load_source_quotes(run_dir: pathlib.Path, topic: dict[str, Any], state: dict[str, Any] | None) -> dict[str, Any]:
    src = (state or {}).get("source") or {}
    raw_tp = src.get("transcript_path") or topic.get("transcript")
    tpath = pathlib.Path(str(raw_tp)).expanduser() if raw_tp else None
    ranges = src.get("line_ranges") or topic.get("line_ranges") or KNOWN_LINE_RANGES.get(run_dir.name) or []
    live_name = src.get("live_name") or (tpath.parent.name if (tpath and tpath.is_file()) else "")
    excerpts: list[dict[str, Any]] = []
    if tpath and tpath.is_file() and ranges:
        all_lines = tpath.read_text(encoding="utf-8", errors="ignore").splitlines()
        for pair in ranges[:6]:
            if not isinstance(pair, list) or len(pair) != 2:
                continue
            a, b = max(1, int(pair[0])), min(len(all_lines), int(pair[1]))
            snippet = " ".join(ln.strip() for ln in all_lines[a - 1 : b] if ln.strip())
            if snippet:
                excerpts.append({
                    "line_start": a,
                    "line_end": b,
                    "text": snippet[:420],
                    "full_text": snippet[:2400],
                })
    return {
        "live_name": live_name,
        "transcript_path": str(tpath) if (tpath and tpath.is_file()) else None,
        "line_ranges": ranges,
        "excerpts": excerpts,
    }


def _build_run_summary(run_dir: pathlib.Path) -> dict[str, Any]:
    """Read-only summary builder (NEVER creates or mutates files in legacy archive directories)."""
    run_id = _encode_run_id(run_dir)
    state = read_state_readonly(run_dir) or {}
    topic = _read_json(run_dir / "topic.json") or {}
    script = _read_json(run_dir / "script.json")
    audio_qa = _read_json(run_dir / "audio_qa.json")
    voice_meta = _read_json(run_dir / "voice_meta.json")
    broll = _read_json(run_dir / "broll_plan.json")
    rh = _read_json(run_dir / "rh_summary.json")
    verify = _read_json(run_dir / "verify_result.json")
    live_job = JOB_MANAGER.get_active_job_for_run(run_id)

    title_obj = (script or {}).get("title_recommended") or {}
    title_l1 = title_obj.get("line1") or topic.get("title_line1") or run_dir.name
    title_l2 = title_obj.get("line2") or topic.get("title_line2") or ""

    spoken_chars = len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z]", (script or {}).get("tts_text_full", ""))) if script else 0
    dur_s = round(float((voice_meta or {}).get("total_duration", 0.0)), 1) if voice_meta else 0.0
    versions = list_video_versions(run_dir)
    has_video = len(versions) > 0

    is_archived = is_legacy_archived_state(state)
    review_status = state.get("review_status")
    if not review_status:
        # Read-only display derivation for legacy archive entries
        if state.get("overall_status") == "failed":
            review_status = "failed"
        elif has_video:
            review_status = "video_pending"
        else:
            review_status = "script_pending"

    active_job = live_job or (state.get("active_job") if review_status in ("producing", "reworking") else None)
    src = state.get("source") or {}
    live_name = str(
        src.get("live_name")
        or (pathlib.Path(topic["transcript"]).parent.name if topic.get("transcript") else "")
    ).strip()
    batch_id = src.get("batch_id") or (run_dir.parent.name if run_dir.parent != RUNS_ROOT else "root")

    steps = state.get("steps") or {}
    rms_db = ((audio_qa or {}).get("voice_metrics") or {}).get("rms_db")
    audio_warns = len((audio_qa or {}).get("warnings") or [])
    has_lipsync_done = (run_dir / "avatar_chunks_manifest.json").is_file() or (run_dir / "avatar_synced.mp4").is_file()
    nodes = {
        "topic": {"status": "done" if (topic or script) else "pending", "metric": f"{len(topic.get('line_ranges') or [])}段原话" if topic.get("line_ranges") else "—"},
        "script": {"status": (steps.get("script") or {}).get("status") or ("done" if script else "pending"), "metric": f"{spoken_chars}字" if spoken_chars else "—"},
        "audio": {"status": (steps.get("audio") or {}).get("status") or ("done" if voice_meta else "pending"), "metric": f"{dur_s}s · {rms_db}dB" if dur_s else "—", "warn_count": audio_warns},
        "broll": {"status": (steps.get("broll") or {}).get("status") or ("done" if broll else "pending"), "metric": f"{broll.get('video_shots',0)}视频+{broll.get('photo_shots',0)}图" if broll else "—"},
        "lipsync": {"status": (steps.get("lipsync") or {}).get("status") or ("done" if has_lipsync_done else "pending"), "metric": f"¥{float((rh or {}).get('total_consumeMoney', 0)):.2f}" if rh else "—"},
        "render": {"status": (steps.get("render") or {}).get("status") or ("done" if has_video else "pending"), "metric": f"{verify.get('final_size_mb')}MB" if verify else ("已出片" if has_video else "—")},
    }
    duration_tier = normalize_duration_tier(
        (script or {}).get("duration_tier")
        or src.get("duration_tier")
        or topic.get("duration_tier")
        or ("long" if len((script or {}).get("segments") or []) >= 36 else ("medium" if len((script or {}).get("segments") or []) >= 18 else "short"))
    )
    chapter_count = len((script or {}).get("chapters") or [])
    seg_count = len((script or {}).get("segments") or [])
    info_card_count = sum(1 for s in ((script or {}).get("segments") or []) if s.get("visual_type") == "info_card")

    mother_topic_id = str(src.get("mother_topic_id") or topic.get("mother_topic_id") or topic.get("topic_id") or "").strip() or None
    mother_title = str(src.get("mother_title") or topic.get("mother_title") or "").strip() or None
    raw_var_idx = src.get("variant_index") or topic.get("variant_index")
    variant_index = int(raw_var_idx) if raw_var_idx else 1
    variant_angle = str(src.get("variant_angle") or topic.get("variant_angle") or "").strip() or None
    raw_tp = src.get("transcript_path") or topic.get("transcript")
    line_ranges = src.get("line_ranges") or topic.get("line_ranges") or []
    has_source_transcript = bool(raw_tp and line_ranges and pathlib.Path(str(raw_tp)).expanduser().is_file())
    if mother_topic_id and (raw_tp or live_name):
        try:
            source_scope = str(pathlib.Path(str(raw_tp)).expanduser().resolve()) if raw_tp else f"live:{live_name}"
        except Exception:
            source_scope = f"live:{live_name}"
        mother_group_key = f"{source_scope}::{mother_topic_id}"
    else:
        mother_group_key = f"standalone::{run_id}"

    archived_reason = str(state.get("archived_reason") or "").strip() or None
    can_unarchive = bool(is_archived and archived_reason in ("user_archived", "mother_archived"))

    created_at = str(topic.get("created_at") or state.get("created_at") or "").strip() or None
    if not created_at:
        try:
            b_ts = getattr(run_dir.stat(), "st_birthtime", run_dir.stat().st_ctime)
            from datetime import datetime, timezone
            created_at = datetime.fromtimestamp(b_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            created_at = None

    return {
        "run_id": run_id,
        "name": run_dir.name,
        "batch": batch_id,
        "live_name": live_name or "独立任务",
        "mother_topic_id": mother_topic_id,
        "mother_group_key": mother_group_key,
        "mother_title": mother_title,
        "variant_index": variant_index,
        "variant_angle": variant_angle,
        "has_source_transcript": has_source_transcript,
        "is_archived": is_archived,
        "archived_reason": archived_reason,
        "can_unarchive": can_unarchive,
        "review_status": review_status,
        "script_rev": int(state.get("script_rev") or 1),
        "approved_script_rev": state.get("approved_script_rev"),
        "script_locked": bool(state.get("script_locked")),
        "script_hash": compute_script_hash(script) if script else state.get("script_hash"),
        "video_version": int(state.get("video_version") or (versions[-1]["version_num"] if versions else 0)),
        "approved_video_version": state.get("approved_video_version"),
        "approved_at": state.get("approved_at"),
        "exported_path": state.get("exported_path"),
        "spoken_chars": spoken_chars,
        "duration_sec": dur_s,
        "duration_tier": duration_tier,
        "chapter_count": chapter_count,
        "seg_count": seg_count,
        "info_card_count": info_card_count,
        "versions": versions,
        "has_cover": has_video,
        "cover_url": f"/api/video/runs/{run_id}/cover" if has_video else None,
        "title_line1": title_l1,
        "title_line2": title_l2,
        "overall_status": "running" if active_job else state.get("overall_status", "pending"),
        "cost_total": float((state.get("cost_cny") or {}).get("total", 0.0)),
        "created_at": created_at,
        "updated_at": state.get("updated_at"),
        "active_job": active_job,
        "error_info": state.get("error_info"),
        "nodes": nodes,
    }


def _load_rework_drafts(run_dir: pathlib.Path) -> dict[str, list[dict[str, Any]]]:
    data = _read_json(run_dir / "rework_drafts.json") or {}
    by_ver = data.get("by_version") or {}
    return by_ver if isinstance(by_ver, dict) else {}


# ---------------------------------------------------------------------------
# Health, Settings, Run Listing & Version-Aligned Detail
# ---------------------------------------------------------------------------


@app.get("/api/video/settings")
def get_settings() -> dict[str, Any]:
    return load_studio_settings()


class SubtitleStyleReq(BaseModel):
    font: str = "songti_bold"
    font_size: int = 67
    center_y: int = 1495


@app.put("/api/video/settings/subtitle-style")
def update_default_subtitle_style(req: SubtitleStyleReq) -> dict[str, Any]:
    saved = save_default_subtitle_style(req.model_dump())
    return {"ok": True, "subtitle_style": saved}


class AudioMixReq(BaseModel):
    voice_gain_db: float = 0.0
    bgm_gain_db: float = -32.0
    bgm_muted: bool = False


@app.put("/api/video/settings/audio-mix")
def update_default_audio_mix(req: AudioMixReq) -> dict[str, Any]:
    saved = save_default_audio_mix(req.model_dump())
    return {"ok": True, "audio_mix": saved}


class DisclaimerReq(BaseModel):
    enabled: bool = True
    lines: list[str] = []


@app.put("/api/video/settings/disclaimer")
def update_default_disclaimer(req: DisclaimerReq) -> dict[str, Any]:
    saved = save_default_disclaimer(req.model_dump())
    return {"ok": True, "disclaimer": saved}


@app.get("/api/video/runs")
def list_runs() -> dict[str, Any]:
    all_summaries = [_build_run_summary(d) for d in _discover_run_dirs()]
    # Count active (non-archived) scripts per scoped mother_group_key (prevents cross-livestream topic_02 collisions!)
    mother_counts: dict[str, int] = {}
    for r in all_summaries:
        if r["is_archived"]:
            continue
        gk = str(r.get("mother_group_key") or "")
        if gk:
            mother_counts[gk] = mother_counts.get(gk, 0) + 1
    for r in all_summaries:
        gk = str(r.get("mother_group_key") or "")
        r["mother_existing_count"] = mother_counts.get(gk, 1) if gk else 1

    active = [r for r in all_summaries if not r["is_archived"]]
    archived = [r for r in all_summaries if r["is_archived"]]
    return {
        "runs": active,
        "archived_runs": archived,
        "batch_jobs": JOB_MANAGER.list_batch_jobs(),
    }


@app.get("/api/video/runs/{run_id}")
def get_run_detail(run_id: str, version: str | None = Query(default=None)) -> dict[str, Any]:
    run_dir = _resolve_run_dir(run_id)
    summary = _build_run_summary(run_dir)
    state = read_state_readonly(run_dir) or {}
    topic = _read_json(run_dir / "topic.json") or {}
    src = state.get("source") or {}
    raw_tp = src.get("transcript_path") or topic.get("transcript")
    mother_existing_count = 1
    if raw_tp and summary.get("mother_topic_id"):
        try:
            titles_by_mid, _ = _collect_mother_usage(pathlib.Path(str(raw_tp)).expanduser().resolve())
            mother_existing_count = max(1, len(titles_by_mid.get(str(summary["mother_topic_id"]), [])))
        except Exception:
            mother_existing_count = 1
    summary["mother_existing_count"] = mother_existing_count
    bundle = get_version_bundle(run_dir, version=version)
    active_ver = bundle.get("version") or "v1"
    drafts = _load_rework_drafts(run_dir)
    rev_log = (_read_json(run_dir / "script_revisions.json") or {}).get("revisions") or []
    detail_script = bundle.get("script") or _read_json(run_dir / "script.json")
    estimate = None
    if detail_script:
        try:
            estimate = estimate_production_metrics(detail_script, load_profile(), load_studio_settings())
        except Exception:
            estimate = None

    return {
        **summary,
        "estimate": estimate,
        "active_version": bundle.get("version"),
        "active_video_file": bundle.get("file"),
        "active_voice_file": bundle.get("voice_file"),
        "run_dir": str(run_dir),
        "state": state,
        "topic": topic,
        "source_quotes": _load_source_quotes(run_dir, topic, state),
        "script": bundle.get("script") or _read_json(run_dir / "script.json"),
        "script_revisions": rev_log,
        "voice_meta": bundle.get("voice_meta"),
        "audio_qa": bundle.get("audio_qa"),
        "subtitles_aligned": bundle.get("subtitles_aligned"),
        "subtitle_overrides": bundle.get("subtitle_overrides"),
        "subtitle_style": normalize_subtitle_style(
            bundle.get("subtitle_style"),
            fallback=load_studio_settings().get("subtitle_style"),
        ),
        "default_subtitle_style": normalize_subtitle_style(load_studio_settings().get("subtitle_style")),
        "audio_mix": normalize_audio_mix(
            bundle.get("audio_mix"),
            fallback=load_studio_settings().get("audio_mix"),
        ),
        "default_audio_mix": normalize_audio_mix(load_studio_settings().get("audio_mix")),
        "disclaimer": normalize_disclaimer(
            bundle.get("disclaimer"),
            fallback=load_studio_settings().get("disclaimer"),
        ),
        "default_disclaimer": normalize_disclaimer(load_studio_settings().get("disclaimer")),
        "bgm_url": f"/api/video/runs/{urllib.parse.quote(run_id, safe='')}/bgm",
        "broll_plan": bundle.get("broll_plan"),
        "rh_summary": _read_json(run_dir / "rh_summary.json"),
        "verify_result": bundle.get("verify_result"),
        "rework_history": state.get("rework_history") or [],
        "rework_draft": drafts.get(active_ver) or [],
        "job": JOB_MANAGER.get_active_job_for_run(run_id),
        "files": {
            "voice_wav": bool(bundle.get("voice_file")),
            "broll_preview": (run_dir / "broll_preview.jpg").is_file(),
            "contact_jpg": (run_dir / "contact.jpg").is_file(),
            "final_mp4": bool(bundle.get("file")),
        },
    }


@app.get("/api/video/runs/{run_id}/cover")
def serve_run_cover(run_id: str, version: str | None = Query(default=None)) -> FileResponse:
    run_dir = _resolve_run_dir(run_id)
    try:
        ver_label, video = resolve_version_video_path(run_dir, version=version)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="视频不存在")
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = THUMB_CACHE_DIR / f"cover_{run_id}_{ver_label}.jpg"
    if not cached.is_file() or cached.stat().st_mtime < video.stat().st_mtime:
        cap = cv2.VideoCapture(str(video))
        cap.set(cv2.CAP_PROP_POS_FRAMES, 12)
        ok, img = cap.read()
        cap.release()
        if not ok or img is None:
            raise HTTPException(status_code=500, detail="封面截取失败")
        h, w = img.shape[:2]
        tw = 270
        th = max(1, int(round(h * tw / float(w))))
        cv2.imwrite(str(cached), cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA), [cv2.IMWRITE_JPEG_QUALITY, 86])
    return FileResponse(str(cached), media_type="image/jpeg")


@app.get("/api/video/runs/{run_id}/media/{rel_path:path}")
def serve_run_media(run_id: str, rel_path: str) -> FileResponse:
    run_dir = _resolve_run_dir(run_id)
    run_root = run_dir.resolve()
    target = (run_dir / rel_path).resolve()
    if not target.is_relative_to(run_root) or not target.is_file():
        raise HTTPException(status_code=404, detail="媒体文件不存在")
    return FileResponse(str(target))


@app.get("/api/video/runs/{run_id}/bgm")
def serve_run_bgm(run_id: str) -> FileResponse:
    run_dir = _resolve_run_dir(run_id)
    bgm_path: pathlib.Path | None = None
    tl = _read_json(run_dir / "timeline.json") or {}
    tl_bgm = ((tl.get("audio") or {}).get("bgm")) or ""
    if tl_bgm and pathlib.Path(tl_bgm).is_file():
        bgm_path = pathlib.Path(tl_bgm)
    if bgm_path is None:
        profile = load_profile()
        pool = [pathlib.Path(p) for p in (profile.get("paths", {}).get("bgm_pool") or []) if pathlib.Path(p).is_file()]
        if pool:
            h = int(hashlib.md5(run_dir.name.encode("utf-8")).hexdigest()[:8], 16)
            bgm_path = pool[h % len(pool)]
    if bgm_path is None or not bgm_path.is_file():
        raise HTTPException(status_code=404, detail="未找到背景音乐文件")
    return FileResponse(str(bgm_path))


@app.get("/api/video/jobs/{job_id}")
def get_job_status(job_id: str) -> dict[str, Any]:
    job = JOB_MANAGER.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="未找到该后台任务")
    return job


# ---------------------------------------------------------------------------
# Livestream Transcripts & Batch Creation (唯一创作来源)
# ---------------------------------------------------------------------------

def _collect_mother_usage(tpath: pathlib.Path) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Scan existing runs for a livestream and group generated titles & opening angles by mother_topic_id."""
    titles_by_mid, angles_by_mid, _branches, _max_var = _collect_mother_usage_full(tpath)
    return titles_by_mid, angles_by_mid


def _collect_mother_usage_full(
    tpath: pathlib.Path,
) -> tuple[dict[str, list[str]], dict[str, list[str]], dict[str, list[dict[str, Any]]], dict[str, int]]:
    """Scan active (non-archived) runs for a livestream and return titles, angle strings, structured branches, and max variant_index."""
    live_name = tpath.parent.name
    tstr = str(tpath.resolve())
    titles_by_mid: dict[str, list[str]] = {}
    angles_by_mid: dict[str, list[str]] = {}
    branches_by_mid: dict[str, list[dict[str, Any]]] = {}
    max_var_by_mid: dict[str, int] = {}
    for d in _discover_run_dirs():
        st = read_state_readonly(d) or {}
        if st.get("is_archived") is True:
            continue
        src = st.get("source") or {}
        topic = _read_json(d / "topic.json") or {}
        run_t = str(src.get("transcript_path") or topic.get("transcript") or "").strip()
        run_live = str(src.get("live_name") or "").strip()
        if not run_t and not run_live:
            continue
        if run_t:
            try:
                same_live = str(pathlib.Path(run_t).resolve()) == tstr or (bool(run_live) and run_live == live_name)
            except Exception:
                same_live = bool(run_live) and run_live == live_name
        else:
            same_live = bool(run_live) and run_live == live_name
        if not same_live:
            continue

        mid = str(src.get("mother_topic_id") or topic.get("mother_topic_id") or topic.get("topic_id") or "").strip()
        if not mid:
            continue
        script = _read_json(d / "script.json") or {}
        tr = script.get("title_recommended") or {}
        t1 = str(tr.get("line1") or topic.get("title_line1") or "").strip()
        t2 = str(tr.get("line2") or topic.get("title_line2") or "").strip()
        full_title = f"{t1} {t2}".strip() or d.name
        first_seg = ""
        segs = script.get("segments") or []
        if segs and isinstance(segs[0], dict):
            first_seg = str(segs[0].get("text") or "")[:48]

        try:
            v_idx = int(src.get("variant_index") or topic.get("variant_index") or 1)
        except Exception:
            v_idx = 1
        v_angle = str(src.get("variant_angle") or topic.get("variant_angle") or "").strip() or (
            "主线直击" if v_idx == 1 else ""
        )

        titles_by_mid.setdefault(mid, []).append(full_title)
        angle_str = f"标题《{full_title}》" + (f"｜角度：{v_angle}" if v_angle else "") + (f"｜开场：{first_seg}" if first_seg else "")
        angles_by_mid.setdefault(mid, []).append(angle_str)
        branches_by_mid.setdefault(mid, []).append({
            "run_id": _encode_run_id(d),
            "variant_index": v_idx,
            "variant_angle": v_angle,
            "title": full_title,
            "opening": first_seg,
        })
        max_var_by_mid[mid] = max(max_var_by_mid.get(mid, 0), v_idx)

    for mid, blist in branches_by_mid.items():
        blist.sort(key=lambda x: (int(x.get("variant_index") or 1), str(x.get("run_id") or "")))
    return titles_by_mid, angles_by_mid, branches_by_mid, max_var_by_mid


def _enrich_pool_with_usage(pool_doc: dict[str, Any], tpath: pathlib.Path) -> dict[str, Any]:
    titles_by_mid, _ = _collect_mother_usage(tpath)
    out = json.loads(json.dumps(pool_doc))
    enriched_topics = []
    for t in out.get("topics") or []:
        tid = str(t.get("topic_id") or "")
        gen_titles = titles_by_mid.get(tid, [])
        t["generated_count"] = len(gen_titles)
        t["generated_titles"] = gen_titles
        enriched_topics.append(t)
    out["topics"] = enriched_topics
    return out


@app.get("/api/video/transcripts")
def list_transcripts(auto_transcribe: bool = Query(default=True)) -> dict[str, Any]:
    if auto_transcribe:
        TRANSCRIBE_MANAGER.enqueue_all_pending(retry_failed=False)

    lroot = get_livestreams_root().resolve()
    meta_idx = load_transcribe_meta_index(lroot)
    by_transcript = meta_idx["by_transcript"]

    candidates: list[pathlib.Path] = []
    seen: set[str] = set()
    for root in get_transcript_roots():
        if not root.is_dir():
            continue
        for p in root.rglob("normalized.txt"):
            rp = str(p.resolve())
            if rp not in seen:
                seen.add(rp)
                candidates.append(p.resolve())

    # Include registered historical pools / run-linked transcripts even if outside current roots
    for reg_p in sorted(list_registered_transcript_paths(runs_root=RUNS_ROOT)):
        rp = str(reg_p.resolve())
        if rp not in seen and reg_p.is_file():
            seen.add(rp)
            candidates.append(reg_p.resolve())

    files = []
    for p in candidates:
        rp = str(p)
        lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        valid = is_valid_transcript_lines(lines)
        pool = load_livestream_pool(p)
        active_analyze = JOB_MANAGER.get_active_analyze_job(p)
        pool_count = len(pool.get("topics") or []) if pool else None
        analyzed_at = pool.get("analyzed_at") if pool else None
        status_suffix = f" · 已拆 {pool_count} 个母料" if pool_count is not None else " · 未分析"

        tmeta = by_transcript.get(rp)
        try:
            is_managed = p.is_relative_to(lroot)
        except Exception:
            is_managed = str(p).startswith(str(lroot))
        linked_runs = count_linked_runs(p, runs_root=RUNS_ROOT)
        linked_cnt = len(linked_runs)

        src_media_path = str(tmeta.get("source_media_path") or "") if tmeta else ""
        src_media_exists = bool(tmeta and tmeta.get("source_media_exists"))
        src_media_size = int(tmeta.get("source_media_size_bytes") or 0) if tmeta else 0
        src_media_name = str(tmeta.get("source_media_name") or "") if tmeta else ""
        can_del_media = False
        if src_media_exists and valid and src_media_path:
            try:
                sp = pathlib.Path(src_media_path).expanduser().resolve()
                can_del_media = sp.is_relative_to(lroot) and not TRANSCRIBE_MANAGER.is_media_active(sp)
            except Exception:
                can_del_media = False

        files.append({
            "path": rp,
            "live_name": p.parent.name,
            "lines": len(lines),
            "valid": valid,
            "label": f"{p.parent.name}（{len(lines)} 行{status_suffix}）",
            "pool_topic_count": pool_count,
            "analyzed_at": analyzed_at,
            "analyzing": active_analyze is not None,
            "is_managed": is_managed,
            "linked_run_count": linked_cnt,
            "source_media_name": src_media_name or None,
            "source_media_size_bytes": src_media_size,
            "source_media_exists": src_media_exists,
            "can_delete_media": can_del_media,
            "can_delete_transcript": bool(is_managed and linked_cnt == 0),
            "transcribed_at": tmeta.get("transcribed_at") if tmeta else None,
        })
    files.sort(key=lambda x: (1 if x["pool_topic_count"] is not None else 0, x["lines"]), reverse=True)
    return {
        "transcripts": files,
        "media_jobs": TRANSCRIBE_MANAGER.discover_media(),
        "batch_jobs": JOB_MANAGER.list_batch_jobs(),
    }


@app.get("/api/video/transcripts/preview")
def preview_transcript(
    transcript: str = Query(...),
    limit: int = Query(default=160, ge=10, le=600),
) -> dict[str, Any]:
    """Return a clean read-only preview of a livestream transcript so users can inspect copy directly."""
    tpath = pathlib.Path(transcript).expanduser().resolve()
    if not is_allowed_transcript_path(tpath, runs_root=RUNS_ROOT):
        raise HTTPException(status_code=404, detail="所选直播文字稿不存在或不在允许目录中")
    raw_lines = tpath.read_text(encoding="utf-8", errors="ignore").splitlines()
    non_empty = [ln.strip() for ln in raw_lines if ln.strip()]
    return {
        "ok": True,
        "transcript": str(tpath),
        "live_name": tpath.parent.name,
        "total_lines": len(raw_lines),
        "non_empty_lines": len(non_empty),
        "total_chars": sum(len(x) for x in non_empty),
        "lines": non_empty[:limit],
        "truncated": len(non_empty) > limit,
    }


class TriggerTranscribeReq(BaseModel):
    media_path: str | None = None
    retry_failed: bool = False


@app.post("/api/video/transcripts/transcribe")
def trigger_transcribe(req: TriggerTranscribeReq) -> dict[str, Any]:
    """Start or retry offline Whisper transcription for pending/failed media files under livestreams/."""
    pf = check_task_preflight("livestream_transcribe", extra={"est_wav_gb": 0.5})
    if not pf["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PREFLIGHT_BLOCKED",
                "message": "转录前检查未通过：" + "；".join(b["title"] for b in pf["blocking"]),
                "preflight": pf,
            },
        )
    if req.media_path:
        mp = pathlib.Path(req.media_path).expanduser().resolve()
        lroot = get_livestreams_root().resolve()
        if not mp.is_file() or not mp.is_relative_to(lroot):
            raise HTTPException(status_code=404, detail="未找到受管目录内的源视频/音频文件")
        job = TRANSCRIBE_MANAGER.enqueue_media(mp, retry_failed=True)
        return {"ok": True, "queued": [job], "media_jobs": TRANSCRIBE_MANAGER.discover_media()}
    queued = TRANSCRIBE_MANAGER.enqueue_all_pending(retry_failed=bool(req.retry_failed))
    return {"ok": True, "queued": queued, "media_jobs": TRANSCRIBE_MANAGER.discover_media()}


class CleanupTranscriptReq(BaseModel):
    transcript: str
    mode: str = "media_only"  # media_only | transcript_and_pool


@app.post("/api/video/transcripts/cleanup")
def cleanup_transcript(req: CleanupTranscriptReq) -> dict[str, Any]:
    """Safely clean up either a transcribed source MP4 (freeing disk) or an unreferenced managed transcript."""
    tpath = pathlib.Path(req.transcript).expanduser().resolve()
    if not is_allowed_transcript_path(tpath, runs_root=RUNS_ROOT):
        raise HTTPException(status_code=404, detail="所选直播文字稿不存在或不在允许目录中")
    try:
        res = cleanup_livestream_item(
            tpath,
            mode=req.mode,
            runs_root=RUNS_ROOT,
            transcriber=TRANSCRIBE_MANAGER,
        )
        return res
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _normalize_imported_transcript(raw_text: str) -> list[str]:
    """Clean SRT/VTT timestamps or long unsplit paragraphs into clean per-line normalized transcript."""
    cleaned_lines: list[str] = []
    for raw_ln in raw_text.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        if ln.upper() == "WEBVTT":
            continue
        if re.fullmatch(r"\d+", ln):
            continue
        if re.match(r"^\d{1,2}:\d{2}:\d{2}[.,]\d{2,3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[.,]\d{2,3}", ln):
            continue
        ln = re.sub(r"^\[?\d{1,2}:\d{2}(?::\d{2})?\]?\s*", "", ln).strip()
        if not ln:
            continue
        if len(ln) > 120:
            parts = [p.strip() for p in re.split(r"(?<=[。！？!?])\s*", ln) if p.strip()]
            cleaned_lines.extend(parts)
        else:
            cleaned_lines.append(ln)
    return cleaned_lines


TEXT_TRANSCRIPT_EXTENSIONS = {".txt", ".srt", ".md", ".vtt"}


@app.post("/api/video/transcripts/import")
async def import_transcript(
    live_name: str = Form(...),
    content: str = Form(default=""),
    overwrite: bool = Form(default=False),
    file: UploadFile | None = File(default=None),
) -> dict[str, Any]:
    """Import a new livestream via uploaded .txt/.srt/.md/.vtt text, pasted text, OR video/audio file (auto-transcribed)."""
    raw_name = (live_name or "").strip()
    safe_name = sanitize_live_name(raw_name)
    if not safe_name:
        raise HTTPException(status_code=400, detail="请填写直播场次名称")

    if file is not None and file.filename:
        ext = pathlib.Path(file.filename).suffix.lower()
        if ext in MEDIA_EXTENSIONS:
            # Preflight local transcription readiness (FFmpeg + Whisper + disk) before accepting heavy media
            pf = check_task_preflight("livestream_transcribe", extra={"est_wav_gb": 0.5})
            if not pf["ready"]:
                first_b = pf["blocking"][0]
                raise HTTPException(
                    status_code=422,
                    detail=f"{first_b['title']}：{first_b['detail']}",
                )
            uploads_dir = get_livestreams_root() / "_uploads"
            uploads_dir.mkdir(parents=True, exist_ok=True)
            dst_media = uploads_dir / f"{safe_name}{ext}"
            if dst_media.exists():
                dst_media = uploads_dir / f"{safe_name}_{int(time.time())}{ext}"
            tmp_media = dst_media.with_suffix(dst_media.suffix + ".part")
            written = 0
            try:
                with tmp_media.open("wb") as out_f:
                    while True:
                        chunk = await file.read(1024 * 1024)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        written += len(chunk)
                if written <= 0:
                    tmp_media.unlink(missing_ok=True)
                    raise HTTPException(status_code=400, detail="上传的音视频文件为空")
                os.replace(tmp_media, dst_media)
            except HTTPException:
                raise
            except Exception as e:
                tmp_media.unlink(missing_ok=True)
                raise HTTPException(status_code=500, detail=f"保存音视频文件失败: {e}")
            job = TRANSCRIBE_MANAGER.enqueue_media(dst_media, live_name=safe_name)
            # If dedup reused an existing media file/transcript, remove redundant newly uploaded copy to save GBs of disk!
            if job.get("reused"):
                orig_mp = str(job.get("media_path") or "")
                try:
                    if not orig_mp or pathlib.Path(orig_mp).resolve() != dst_media.resolve():
                        dst_media.unlink(missing_ok=True)
                except Exception:
                    pass
            return {
                "ok": True,
                "kind": "media",
                "reused": bool(job.get("reused")),
                "media_job": job,
                "transcript": (
                    {
                        "path": str(job.get("transcript_path") or ""),
                        "live_name": str(job.get("live_name") or safe_name),
                        "lines": int(job.get("lines") or 0),
                        "valid": True,
                        "label": f"{job.get('live_name') or safe_name}（{int(job.get('lines') or 0)} 行 · 已复用历史转录）",
                        "linked_run_count": 0,
                        "is_managed": True,
                        "source_media_exists": True,
                        "can_delete_media": True,
                        "can_delete_transcript": True,
                    }
                    if job.get("reused") and job.get("transcript_path")
                    else None
                ),
            }
        if ext not in TEXT_TRANSCRIPT_EXTENSIONS:
            allowed_txt = " / ".join(sorted(TEXT_TRANSCRIPT_EXTENSIONS))
            allowed_med = " / ".join(sorted(MEDIA_EXTENSIONS))
            raise HTTPException(
                status_code=400,
                detail=f"不支持的文件格式（{ext or '无扩展名'}）。文字稿仅支持 {allowed_txt}，音视频支持 {allowed_med}。",
            )

    raw_text = content or ""
    if file is not None:
        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="上传的文件为空")
        if b"\x00" in raw_bytes[:4096]:
            raise HTTPException(status_code=400, detail="检测到二进制文件而非纯文字稿，请上传 .txt / .srt / .md 或常见音视频文件。")
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                raw_text = raw_bytes.decode(enc)
                break
            except Exception:
                continue
        else:
            raw_text = raw_bytes.decode("utf-8", errors="ignore")

    lines = _normalize_imported_transcript(raw_text)
    if not is_valid_transcript_lines(lines):
        raise HTTPException(
            status_code=400,
            detail=f"直播文字稿内容过短（当前仅 {len(lines)} 行 / {sum(len(x) for x in lines)} 字），至少需要 5 行且 200 字以上（或总计 300 字以上）完整记录",
        )

    # Disambiguate ultra-long names (>55 chars) and NEVER silently clobber an existing livestream unless overwrite=True
    final_name = safe_name
    if len(raw_name) > 55:
        name_hash = hashlib.sha256(raw_name.encode("utf-8")).hexdigest()[:6]
        final_name = f"{safe_name[:52]}_{name_hash}"

    lroot = get_livestreams_root()
    dst_dir = lroot / final_name
    dst_path = dst_dir / "normalized.txt"
    renamed_from: str | None = None
    if dst_path.is_file() and not overwrite:
        renamed_from = final_name
        suffix_idx = 2
        while (lroot / f"{final_name[:54]}_{suffix_idx}" / "normalized.txt").is_file():
            suffix_idx += 1
        final_name = f"{final_name[:54]}_{suffix_idx}"
        dst_dir = lroot / final_name
        dst_path = dst_dir / "normalized.txt"

    dst_dir.mkdir(parents=True, exist_ok=True)
    tmp_txt = dst_dir / ".normalized.txt.tmp"
    tmp_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp_txt, dst_path)

    item = {
        "path": str(dst_path.resolve()),
        "live_name": final_name,
        "lines": len(lines),
        "valid": True,
        "label": f"{final_name}（{len(lines)} 行）",
        "linked_run_count": 0,
        "is_managed": True,
        "source_media_exists": False,
        "can_delete_media": False,
        "can_delete_transcript": True,
    }
    return {
        "ok": True,
        "kind": "text",
        "renamed_from": renamed_from,
        "transcript": item,
    }


class AnalyzeLivestreamReq(BaseModel):
    transcript: str
    force: bool = False
    idempotency_key: str | None = None


@app.get("/api/video/livestreams/pool")
def get_livestream_pool(transcript: str = Query(...)) -> dict[str, Any]:
    """Fetch cached mother-topic pool (with real-time generated counts) and any running analyze job."""
    tpath = pathlib.Path(transcript).expanduser().resolve()
    if not is_allowed_transcript_path(tpath, runs_root=RUNS_ROOT):
        raise HTTPException(status_code=404, detail="所选直播文字稿不存在或不在允许目录中")
    pool = load_livestream_pool(tpath)
    enriched = _enrich_pool_with_usage(pool, tpath) if pool else None
    active_job = JOB_MANAGER.get_active_analyze_job(tpath)
    return {
        "ok": True,
        "transcript": str(tpath),
        "live_name": tpath.parent.name,
        "has_pool": enriched is not None,
        "pool": enriched,
        "active_job": active_job,
    }


@app.post("/api/video/livestreams/analyze")
def analyze_livestream(req: AnalyzeLivestreamReq) -> dict[str, Any]:
    """Analyze a livestream transcript adaptively into mother topics; returns cached pool unless force=True."""
    tpath = pathlib.Path(req.transcript).expanduser().resolve()
    if not req.force:
        cached = load_livestream_pool(tpath)
        if cached and cached.get("topics"):
            return {
                "ok": True,
                "cached": True,
                "pool": _enrich_pool_with_usage(cached, tpath),
                "job": None,
            }

    pf_an = check_task_preflight("script_gen", extra={"model_role": "topic_miner"})
    if not pf_an["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PREFLIGHT_BLOCKED",
                "message": "拆解母料前检查未通过：" + "；".join(b["title"] for b in pf_an["blocking"]),
                "preflight": pf_an,
            },
        )
    idem = req.idempotency_key or hashlib.sha256(f"analyze:{tpath}:{req.force}".encode()).hexdigest()[:16]
    try:
        job = JOB_MANAGER.submit_livestream_analyze(tpath, idempotency_key=idem)
        return {"ok": True, "cached": False, "pool": None, "job": job}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class SelectedAngleReq(BaseModel):
    name: str
    description: str = ""
    hook_preview: str = ""


class CreateDerivativesReq(BaseModel):
    count: int | None = None
    angles: list[SelectedAngleReq] | None = None
    custom_angle: str | None = None
    duration_tier: str = "short"
    idempotency_key: str | None = None


@app.post("/api/video/runs/{run_id}/archive")
def archive_run(run_id: str) -> dict[str, Any]:
    """Soft-delete (archive) a single script/video branch out of the active workbench."""
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if state.get("review_status") in ("producing", "reworking"):
        raise HTTPException(status_code=409, detail="该分档正在制作中，请等待完成后再归档")

    def _mut(st: dict[str, Any]) -> None:
        st["is_archived"] = True
        st["archived_reason"] = "user_archived"
        st["archived_at"] = utc_now_iso()

    update_state_atomic(run_dir, _mut)
    return {"ok": True, "run_id": run_id, "archived": True, "summary": _build_run_summary(run_dir)}


@app.post("/api/video/runs/{run_id}/unarchive")
def unarchive_run(run_id: str) -> dict[str, Any]:
    """Restore a user-archived branch back to the active workbench (legacy read-only archives stay protected)."""
    run_dir = _resolve_run_dir(run_dir_id := run_id)
    state = read_state_readonly(run_dir) or {}
    if state.get("archived_reason") not in ("user_archived", "mother_archived"):
        raise HTTPException(status_code=403, detail="早期只读历史样本不可直接恢复到活跃工作台")

    def _mut(st: dict[str, Any]) -> None:
        st["is_archived"] = False
        st["archived_reason"] = None
        st["archived_at"] = None

    update_state_atomic(run_dir, _mut)
    return {"ok": True, "run_id": run_dir_id, "archived": False, "summary": _build_run_summary(run_dir)}


class ArchiveMotherReq(BaseModel):
    run_ids: list[str]


@app.post("/api/video/mothers/archive")
def archive_mother_group(req: ArchiveMotherReq) -> dict[str, Any]:
    """Archive all non-running branches belonging to a mother topic group."""
    if not req.run_ids:
        raise HTTPException(status_code=400, detail="请指定要归档的母版分档列表")
    archived_ids: list[str] = []
    skipped_running: list[str] = []
    for rid in req.run_ids:
        try:
            run_dir = _resolve_run_dir(rid)
        except HTTPException:
            continue
        state = read_state_readonly(run_dir) or {}
        if state.get("review_status") in ("producing", "reworking"):
            skipped_running.append(rid)
            continue
        if state.get("is_archived") is True:
            continue

        def _mut(st: dict[str, Any]) -> None:
            st["is_archived"] = True
            st["archived_reason"] = "mother_archived"
            st["archived_at"] = utc_now_iso()

        update_state_atomic(run_dir, _mut)
        archived_ids.append(rid)

    if not archived_ids and skipped_running:
        raise HTTPException(status_code=409, detail="该母版下所有分档均在制作中，暂不可归档")
    return {
        "ok": True,
        "archived_ids": archived_ids,
        "archived_count": len(archived_ids),
        "skipped_running": skipped_running,
    }


def _resolve_run_mother_context(run_id: str) -> dict[str, Any]:
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    topic = _read_json(run_dir / "topic.json") or {}
    src = state.get("source") or {}

    raw_tp = src.get("transcript_path") or topic.get("transcript")
    if not raw_tp:
        raise HTTPException(status_code=400, detail="该稿件缺少关联的直播逐字稿路径，无法溯源原话进行二创")
    tpath = pathlib.Path(str(raw_tp)).expanduser().resolve()
    line_ranges = src.get("line_ranges") or topic.get("line_ranges") or []
    if not line_ranges:
        raise HTTPException(status_code=400, detail="该稿件缺少直播原话行号区间，拒绝无依据二创")

    mother_id = str(
        src.get("mother_topic_id") or topic.get("mother_topic_id") or topic.get("topic_id") or run_dir.name
    ).strip()

    mother_topic_data: dict[str, Any] | None = None
    pool = load_livestream_pool(tpath)
    if pool and isinstance(pool.get("topics"), list):
        for pt in pool["topics"]:
            if isinstance(pt, dict) and str(pt.get("topic_id") or "") == mother_id:
                mother_topic_data = json.loads(json.dumps(pt))
                break
    if not mother_topic_data:
        mother_topic_data = {
            "topic_id": mother_id,
            "title_line1": str(topic.get("title_line1") or ""),
            "title_line2": str(topic.get("title_line2") or ""),
            "hook": str(topic.get("hook") or ""),
            "core_points": topic.get("core_points") or [],
            "audience": str(topic.get("audience") or ""),
            "line_ranges": line_ranges,
        }

    mother_title = (
        str(src.get("mother_title") or topic.get("mother_title") or "").strip()
        or str(mother_topic_data.get("topic_name") or "").strip()
        or f"{mother_topic_data.get('title_line1', '')} {mother_topic_data.get('title_line2', '')}".strip()
        or run_dir.name
    )
    return {
        "run_dir": run_dir,
        "transcript_path": tpath,
        "line_ranges": line_ranges,
        "mother_id": mother_id,
        "mother_title": mother_title,
        "live_name": tpath.parent.name,
        "mother_topic_data": mother_topic_data,
    }


def _mark_angle_usage(
    raw_angles: list[dict[str, Any]],
    existing_branches: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    used_map: dict[str, int] = {}
    for b in existing_branches:
        va = str(b.get("variant_angle") or "").strip()
        if va:
            used_map[va.lower()] = int(b.get("variant_index") or 1)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for a in raw_angles:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "").strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        used_ver = used_map.get(name.lower())
        out.append({
            "id": str(a.get("id") or f"ang_{hashlib.sha256(name.encode('utf-8')).hexdigest()[:8]}"),
            "name": name,
            "target_audience": str(a.get("target_audience") or "").strip(),
            "hook_preview": str(a.get("hook_preview") or "").strip(),
            "description": str(a.get("description") or "").strip(),
            "source": str(a.get("source") or "ai"),
            "used": used_ver is not None,
            "used_by_variant": used_ver,
        })
    return out


def _fallback_preset_angles(exclude_names: set[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name, desc in VARIANT_ANGLES:
        if name.lower() in exclude_names:
            continue
        out.append({
            "id": f"preset_{hashlib.sha256(name.encode('utf-8')).hexdigest()[:8]}",
            "name": name,
            "target_audience": "通用备选角度",
            "hook_preview": desc[:34] + ("…" if len(desc) > 34 else ""),
            "description": desc,
            "source": "fallback_preset",
        })
    return out


@app.get("/api/video/runs/{run_id}/derivative-angles")
def get_derivative_angles(
    run_id: str,
    refresh: bool = Query(default=False),
    append: bool = Query(default=False),
) -> dict[str, Any]:
    """Return grounded, selectable derivative angles tailored to this mother topic's verbatim quotes."""
    ctx = _resolve_run_mother_context(run_id)
    tpath: pathlib.Path = ctx["transcript_path"]
    mother_id: str = ctx["mother_id"]
    mother_title: str = ctx["mother_title"]
    mother_topic_data: dict[str, Any] = ctx["mother_topic_data"]

    _, _, branches_by_mid, _ = _collect_mother_usage_full(tpath)
    existing_branches = branches_by_mid.get(mother_id, [])

    cached_doc = load_cached_derivative_angles(tpath, mother_id)
    cached_angles: list[dict[str, Any]] = list((cached_doc or {}).get("angles") or [])
    marked_cached = _mark_angle_usage(cached_angles, existing_branches)
    unused_cached = [a for a in marked_cached if not a["used"]]

    need_generate = refresh or append or len(unused_cached) == 0
    warning: str | None = None
    used_cache = not need_generate
    source_tag = str((cached_doc or {}).get("source") or "ai")

    if need_generate:
        valid_pairs = [
            (int(p[0]), int(p[1]))
            for p in ctx["line_ranges"]
            if isinstance(p, (list, tuple)) and len(p) == 2
        ]
        evidence = _extract_transcript_excerpt(tpath, valid_pairs) if valid_pairs else ""
        exclude_names = [a["name"] for a in marked_cached] if (append or refresh) else []
        for b in existing_branches:
            if b.get("variant_angle"):
                exclude_names.append(str(b["variant_angle"]))

        new_angles: list[dict[str, Any]] = []
        if len(evidence.strip()) >= 20:
            try:
                res = suggest_derivative_angles(
                    topic_title=mother_title,
                    core_points=list(mother_topic_data.get("core_points") or []),
                    audience=str(mother_topic_data.get("audience") or ""),
                    evidence_quotes=evidence,
                    existing_branches=existing_branches,
                    exclude_angle_names=exclude_names,
                    target_count=5 if append else 6,
                )
                new_angles = list(res.get("angles") or [])
                source_tag = "ai"
            except Exception as e:
                warning = f"智能提炼角度暂时不可用，已提供通用备选角度（{e}）"
                new_angles = []
        else:
            warning = "直播原话区间较短，已提供通用备选角度"

        if not new_angles:
            excl_set = {x.lower() for x in exclude_names}
            new_angles = _fallback_preset_angles(excl_set)[:6]
            source_tag = "fallback_preset"

        if append and cached_angles:
            merged_raw = cached_angles + new_angles
        elif refresh:
            # Keep already-used entries for reference and replace unused ones with freshly mined angles
            used_raw = [a for a in marked_cached if a["used"]]
            merged_raw = used_raw + new_angles
        else:
            merged_raw = new_angles

        save_cached_derivative_angles(
            tpath,
            mother_id,
            {
                "mother_topic_id": mother_id,
                "mother_title": mother_title,
                "transcript_path": str(tpath),
                "updated_at": utc_now_iso(),
                "source": source_tag,
                "angles": merged_raw,
            },
        )
        marked_final = _mark_angle_usage(merged_raw, existing_branches)
    else:
        marked_final = marked_cached

    available_angles = [a for a in marked_final if not a["used"]]
    capacity_by_tier: dict[str, Any] = {}
    if tpath.is_file() and mother_topic_data:
        try:
            prof = load_profile()
            for t_key in ("short", "medium", "long"):
                capacity_by_tier[t_key] = check_topics_capacity(
                    tpath,
                    [mother_topic_data],
                    duration_tier=t_key,
                    profile=prof,
                )
        except Exception:
            capacity_by_tier = {}
    return {
        "ok": True,
        "mother_topic_id": mother_id,
        "mother_title": mother_title,
        "live_name": ctx["live_name"],
        "existing_branches": existing_branches,
        "angles": marked_final,
        "available_count": len(available_angles),
        "cached": used_cache,
        "source": source_tag,
        "warning": warning,
        "capacity_by_tier": capacity_by_tier,
    }


@app.post("/api/video/runs/{run_id}/derivatives")
def create_run_derivatives(run_id: str, req: CreateDerivativesReq) -> dict[str, Any]:
    """Generate derivative scripts from user-selected angles (or legacy count) grounded in the same mother topic."""
    ctx = _resolve_run_mother_context(run_id)
    tpath: pathlib.Path = ctx["transcript_path"]
    mother_id: str = ctx["mother_id"]
    mother_topic_data: dict[str, Any] = ctx["mother_topic_data"]
    tier = normalize_duration_tier(req.duration_tier)

    titles_by_mid, existing_angles_by_topic, _, max_var_by_mid = _collect_mother_usage_full(tpath)
    existing_count = len(titles_by_mid.get(mother_id, []))
    custom_angle = (req.custom_angle or "").strip()

    selected_angles_payload: list[dict[str, str]] = []
    if req.angles is not None:
        seen_names: set[str] = set()
        for a in req.angles:
            nm = (a.name or "").strip()
            if not nm or nm.lower() in seen_names:
                continue
            seen_names.add(nm.lower())
            selected_angles_payload.append({
                "name": nm,
                "description": (a.description or "").strip(),
                "hook_preview": (a.hook_preview or "").strip(),
            })
        if not selected_angles_payload:
            raise HTTPException(status_code=400, detail="请至少选择 1 个切入角度再生成文案")
        if len(selected_angles_payload) > 12:
            raise HTTPException(status_code=400, detail="单次最多同时勾选 12 个角度生成")
        req_count = len(selected_angles_payload)
        sig_angles = "|".join(x["name"] for x in selected_angles_payload)
    else:
        raw_cnt = int(req.count or 1)
        if raw_cnt < 1 or raw_cnt > 12:
            raise HTTPException(status_code=400, detail="单次生成篇数需在 1 – 12 篇之间")
        req_count = raw_cnt
        sig_angles = f"count:{req_count}"

    pf_der = check_task_preflight("script_gen", extra={"model_role": "script_writer"})
    if not pf_der["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PREFLIGHT_BLOCKED",
                "message": "生成衍生文案前检查未通过：" + "；".join(b["title"] for b in pf_der["blocking"]),
                "preflight": pf_der,
            },
        )
    idem = req.idempotency_key or hashlib.sha256(
        f"deriv:{run_id}:{mother_id}:{tier}:{sig_angles}:{existing_count}:{custom_angle}".encode()
    ).hexdigest()[:16]

    item_spec: dict[str, Any] = {
        "topic": mother_topic_data,
        "count": req_count,
        "custom_angle": custom_angle,
    }
    if selected_angles_payload:
        item_spec["selected_angles"] = selected_angles_payload

    try:
        job = JOB_MANAGER.submit_livestream_batch(
            tpath,
            num_topics=req_count,
            exclude_titles=[],
            idempotency_key=idem,
            selected_items=[item_spec],
            existing_angles_by_topic=existing_angles_by_topic,
            existing_max_variant_by_topic=max_var_by_mid,
            duration_tier=tier,
        )
        return {
            "ok": True,
            "mother_topic_id": mother_id,
            "existing_count": existing_count,
            "creating_count": req_count,
            "duration_tier": tier,
            "selected_angles": [x["name"] for x in selected_angles_payload],
            "job": job,
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class CheckCapacityReq(BaseModel):
    transcript: str
    topics: list[dict[str, Any]]
    duration_tier: str = "short"


@app.post("/api/video/livestreams/check-capacity")
def check_livestream_capacity(req: CheckCapacityReq) -> dict[str, Any]:
    """Zero-cost local thickness evaluation for selected 1..N mother topics vs target duration tier."""
    tpath = pathlib.Path(req.transcript).expanduser().resolve()
    if not is_allowed_transcript_path(tpath, runs_root=RUNS_ROOT):
        raise HTTPException(status_code=403, detail="所选直播文字稿不存在或不在允许的本地目录中")
    if not req.topics:
        raise HTTPException(status_code=400, detail="请至少选择 1 个原始母料")
    profile = load_profile()
    return check_topics_capacity(tpath, req.topics, duration_tier=req.duration_tier, profile=profile)


class CreateLivestreamBatchReq(BaseModel):
    transcript: str
    num_topics: int = 5
    selected_items: list[dict[str, Any]] | None = None
    duration_tier: str = "short"
    merge_mode: bool = False
    merge_title: str | None = None
    idempotency_key: str | None = None


@app.post("/api/video/livestreams/create-batch")
def create_livestream_batch(req: CreateLivestreamBatchReq) -> dict[str, Any]:
    num = max(1, min(10, int(req.num_topics)))
    tier = normalize_duration_tier(req.duration_tier)
    tpath = pathlib.Path(req.transcript).expanduser().resolve()
    exclude_titles: list[str] = []
    for d in _discover_run_dirs():
        s = _build_run_summary(d)
        if s.get("live_name") == tpath.parent.name and s.get("title_line1"):
            exclude_titles.append(f"{s['title_line1']} {s.get('title_line2', '')}".strip())

    _, existing_angles_by_topic = _collect_mother_usage(tpath)

    pf_bat = check_task_preflight("script_gen", extra={"model_role": "script_writer"})
    if not pf_bat["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PREFLIGHT_BLOCKED",
                "message": "开始写稿前检查未通过：" + "；".join(b["title"] for b in pf_bat["blocking"]),
                "preflight": pf_bat,
            },
        )
    if req.selected_items is not None:
        sig = [
            f"{(it.get('topic') or it).get('topic_id', '')}x{int(it.get('count') or 1)}:{normalize_duration_tier(it.get('duration_tier') or tier)}"
            for it in req.selected_items
            if isinstance(it, dict)
        ]
        idem = req.idempotency_key or hashlib.sha256(
            f"batch_sel:{tpath}:{tier}:{req.merge_mode}:{','.join(sig)}:{len(exclude_titles)}".encode()
        ).hexdigest()[:16]
    else:
        idem = req.idempotency_key or hashlib.sha256(f"batch:{tpath}:{tier}:{num}:{len(exclude_titles)}".encode()).hexdigest()[:16]

    try:
        job = JOB_MANAGER.submit_livestream_batch(
            tpath,
            num_topics=num,
            exclude_titles=exclude_titles,
            idempotency_key=idem,
            selected_items=req.selected_items,
            existing_angles_by_topic=existing_angles_by_topic,
            duration_tier=tier,
            merge_mode=bool(req.merge_mode),
            merge_title=req.merge_title,
        )
        return {"ok": True, "job": job, "duration_tier": tier, "merge_mode": bool(req.merge_mode)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ---------------------------------------------------------------------------
# Review Gate #1: Script Editing, Real AI Rewrite, Approval & Rejection
# ---------------------------------------------------------------------------

class SaveScriptReq(BaseModel):
    script: dict[str, Any]
    expected_rev: int | None = None
    expected_hash: str | None = None
    change_note: str = "手动编辑"


@app.put("/api/video/runs/{run_id}/script")
def save_script(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    run_dir = _resolve_run_dir(run_id)
    profile = load_profile()
    # Support both wrapped {script, expected_rev, expected_hash} and direct ScriptDoc body
    if "script" in payload and isinstance(payload["script"], dict):
        script_doc = payload["script"]
        expected_rev = payload.get("expected_rev")
        expected_hash = payload.get("expected_hash")
        change_note = str(payload.get("change_note") or "手动编辑")
    else:
        script_doc = payload
        expected_rev = None
        expected_hash = None
        change_note = "手动编辑"

    try:
        res = save_script_with_rev_guard(
            run_dir,
            script_doc,
            profile,
            expected_rev=expected_rev,
            expected_hash=expected_hash,
            change_note=change_note,
        )
        return {**res, "summary": _build_run_summary(run_dir)}
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except RuntimeError as e:
        if str(e).startswith("CONFLICT:"):
            raise HTTPException(status_code=409, detail=str(e).replace("CONFLICT: ", "", 1))
        raise HTTPException(status_code=400, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


class SuggestSelectionReq(BaseModel):
    seg_id: str
    start_offset: int
    end_offset: int
    expected_span: str = ""
    current_seg_text: str | None = None
    exclude_labels: list[str] | None = None


@app.post("/api/video/runs/{run_id}/script/suggest-selection")
def suggest_selection_edits(run_id: str, req: SuggestSelectionReq) -> dict[str, Any]:
    """Generate 3 dynamic, sentence-specific optimization chips for a highlighted script span."""
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    script = _read_json(run_dir / "script.json")
    if not script:
        raise HTTPException(status_code=404, detail="未找到口播稿件")
    topic = _read_json(run_dir / "topic.json") or {}
    quotes = _load_source_quotes(run_dir, topic, state)
    profile = load_profile()

    try:
        res = suggest_selection_rewrite_options(
            script=script,
            seg_id=req.seg_id,
            start_offset=req.start_offset,
            end_offset=req.end_offset,
            expected_span=req.expected_span,
            source_quotes=quotes,
            profile=profile,
            current_seg_text=req.current_seg_text,
            exclude_labels=req.exclude_labels,
        )
        cost = float(res.get("est_cost_cny") or 0.0)
        if cost > 0 and not is_legacy_archived_state(state):
            def _add_cost(st: dict[str, Any]) -> None:
                c = st.setdefault("cost_cny", {})
                c["deepseek_est"] = round(float(c.get("deepseek_est") or 0.0) + cost, 4)

            update_state_atomic(run_dir, _add_cost)
        return res
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"生成改写建议失败：{e}")


class AIRewriteReq(BaseModel):
    mode: str  # "selection" | "full"
    instruction: str
    expected_rev: int | None = None
    seg_id: str | None = None
    start_offset: int | None = None
    end_offset: int | None = None
    expected_span: str = ""


@app.post("/api/video/runs/{run_id}/script/ai-rewrite")
def ai_rewrite_script(run_id: str, req: AIRewriteReq) -> dict[str, Any]:
    """Real DeepSeek AI rewrite returning candidate ONLY (never mutates disk until user adopts)."""
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if is_legacy_archived_state(state):
        raise HTTPException(status_code=403, detail="历史归档任务为只读样本，不能直接修改原稿")
    if state.get("script_locked") or state.get("review_status") in ("producing", "reworking", "approved"):
        raise HTTPException(status_code=403, detail="当前文案已锁定，不能发起 AI 改稿")

    cur_rev = int(state.get("script_rev") or 1)
    if req.expected_rev is not None and int(req.expected_rev) != cur_rev:
        raise HTTPException(status_code=409, detail="稿件已更新，请刷新后再试")

    script = _read_json(run_dir / "script.json")
    if not script:
        raise HTTPException(status_code=404, detail="未找到口播稿件")
    topic = _read_json(run_dir / "topic.json") or {}
    quotes = _load_source_quotes(run_dir, topic, state)
    profile = load_profile()
    pf_rw_sc = check_task_preflight(
        "selection_rewrite" if req.mode == "selection" else "script_gen",
        profile=profile,
        extra={"model_role": "script_selection_rewrite" if req.mode == "selection" else "script_full_rewrite"},
    )
    if not pf_rw_sc["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PREFLIGHT_BLOCKED",
                "message": "AI 改稿前检查未通过：" + "；".join(b["title"] for b in pf_rw_sc["blocking"]),
                "preflight": pf_rw_sc,
            },
        )

    try:
        if req.mode == "selection":
            if not req.seg_id or req.start_offset is None or req.end_offset is None:
                raise HTTPException(status_code=400, detail="划词修改必须提供准确的句子与起止位置")
            res = rewrite_selection_candidate(
                script=script,
                base_script_rev=cur_rev,
                seg_id=req.seg_id,
                start_offset=req.start_offset,
                end_offset=req.end_offset,
                expected_span=req.expected_span,
                instruction=req.instruction,
                source_quotes=quotes,
                profile=profile,
            )
        elif req.mode == "full":
            res = rewrite_full_script_candidate(
                script=script,
                base_script_rev=cur_rev,
                instruction=req.instruction,
                source_quotes=quotes,
                profile=profile,
            )
        else:
            raise HTTPException(status_code=400, detail=f"不支持的改稿模式: {req.mode}")

        # Track DeepSeek text cost cleanly
        cost = float(res.get("est_cost_cny") or 0.0)
        if cost > 0:
            def _add_cost(st: dict[str, Any]) -> None:
                c = st.setdefault("cost_cny", {})
                c["deepseek_est"] = round(float(c.get("deepseek_est") or 0.0) + cost, 4)

            update_state_atomic(run_dir, _add_cost)
        return res
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"AI 改稿调用失败：{e}")


@app.get("/api/video/runs/{run_id}/estimate")
def get_run_production_estimate(run_id: str) -> dict[str, Any]:
    """Return accurate pre-production duration, anchor count, cost, and wall-time estimate."""
    run_dir = _resolve_run_dir(run_id)
    script = _read_json(run_dir / "script.json")
    if not script:
        raise HTTPException(status_code=404, detail="缺少口播稿件")
    profile = load_profile()
    settings = load_studio_settings()
    return estimate_production_metrics(script, profile, settings)


class ApproveScriptReq(BaseModel):
    expected_rev: int | None = None
    expected_hash: str | None = None
    start_produce: bool = True
    pause_after_audio: bool = False
    budget_confirmed: bool = False
    skip_preflight: bool = False


@app.post("/api/video/runs/{run_id}/script/approve")
def approve_script_and_produce(run_id: str, req: ApproveScriptReq | None = None) -> dict[str, Any]:
    """Review Gate #1: Preflight check BEFORE locking, then validate & lock exact script_rev and launch production."""
    req = req or ApproveScriptReq()
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if is_legacy_archived_state(state):
        raise HTTPException(status_code=403, detail="历史归档任务不可直接触发正式制作")
    if state.get("review_status") in ("producing", "reworking"):
        existing = JOB_MANAGER.get_active_job_for_run(run_id)
        return {"ok": True, "already_running": True, "job": existing, "summary": _build_run_summary(run_dir)}
    if state.get("review_status") == "audio_review_pending":
        raise HTTPException(status_code=409, detail="当前处于「配音待确认」阶段，请在试听页面点击「确认配音并继续出片」")
    if state.get("review_status") == "approved":
        raise HTTPException(status_code=409, detail="该视频已审核通过完成，不能重复启动制作")

    script = _read_json(run_dir / "script.json")
    if not script:
        raise HTTPException(status_code=404, detail="缺少口播稿件")
    profile = load_profile()
    settings = load_studio_settings()
    errs = validate_editable_script(script, profile, strict_ai_rules=False)
    if errs:
        raise HTTPException(status_code=422, detail="文案校验未通过：" + "；".join(errs))

    cur_rev = int(state.get("script_rev") or 1)
    cur_hash = compute_script_hash(script)
    if req.expected_rev is not None and int(req.expected_rev) != cur_rev:
        raise HTTPException(status_code=409, detail="文案存在未同步的最新版本，请确认保存后再点击通过")
    if req.expected_hash and req.expected_hash != cur_hash:
        raise HTTPException(status_code=409, detail="文案内容刚有变更，请确认保存后再点击通过")

    # Pre-production capability & API key gate BEFORE locking script or spending a single cent!
    if req.start_produce and not req.skip_preflight:
        tier = normalize_duration_tier(script.get("duration_tier"))
        pf = check_task_preflight("auto_produce", profile=profile, settings=settings, extra={"duration_tier": tier})
        if not pf["ready"]:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "PREFLIGHT_BLOCKED",
                    "message": "制作前检查未通过，已提前拦截（未锁定文案、未产生任何费用）：" + "；".join(b["title"] for b in pf["blocking"]),
                    "preflight": pf,
                },
            )

    est = estimate_production_metrics(script, profile, settings)
    auto_pause_for_budget = bool(est.get("exceeds_single_cap")) and not bool(req.budget_confirmed)
    effective_pause = bool(req.pause_after_audio) or auto_pause_for_budget
    pause_reason = (
        f"预估单条费用 ¥{est['est_total_cny']:.2f} 超过单条上限 ¥{est['single_video_cap_cny']:.2f}，将先完成配音并暂停试听确认后再扣对口型费"
        if auto_pause_for_budget
        else ("已勾选「先配音试听」，配音完成后将暂停确认再做对口型" if req.pause_after_audio else None)
    )

    def _lock_mut(st: dict[str, Any]) -> None:
        st["approved_script_rev"] = cur_rev
        st["approved_script_hash"] = cur_hash
        st["script_locked"] = True
        st["review_status"] = "producing" if req.start_produce else "script_pending"
        st["error_info"] = None

    update_state_atomic(run_dir, _lock_mut)
    job = None
    if req.start_produce:
        idem = f"produce:{run_id}:{cur_hash}:{'pause' if effective_pause else 'full'}"
        job = JOB_MANAGER.submit_auto_produce(
            run_id,
            run_dir,
            idempotency_key=idem,
            pause_after_audio=effective_pause,
        )

    return {
        "ok": True,
        "approved_script_rev": cur_rev,
        "approved_script_hash": cur_hash,
        "estimate": est,
        "paused_after_audio": effective_pause,
        "pause_reason": pause_reason,
        "job": job,
        "summary": _build_run_summary(run_dir),
    }


@app.post("/api/video/runs/{run_id}/script/unlock")
def unlock_script_for_edit(run_id: str) -> dict[str, Any]:
    """Allow unlocking a failed or pre-lipsync locked script so the user can return to editing."""
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if is_legacy_archived_state(state):
        raise HTTPException(status_code=403, detail="历史归档任务不可解锁")
    rstatus = state.get("review_status")
    if rstatus in ("producing", "reworking"):
        raise HTTPException(status_code=409, detail="任务正在制作中，无法解锁文案")
    if rstatus == "approved":
        raise HTTPException(status_code=409, detail="成片已审核通过，请先在成片页撤回通过再调整")
    if rstatus not in ("failed", "script_pending", "audio_review_pending"):
        raise HTTPException(status_code=409, detail="已生成成片的任务请使用「成片审核 → 返工」功能进行局部修改")

    def _unlock_mut(st: dict[str, Any]) -> None:
        st["script_locked"] = False
        st["review_status"] = "script_pending"
        st["error_info"] = None

    update_state_atomic(run_dir, _unlock_mut)
    return {"ok": True, "summary": _build_run_summary(run_dir)}


class AudioRerollReq(BaseModel):
    para_idx: int
    speed_tier: str = "normal"
    pron_overrides: dict[str, str] = {}


@app.post("/api/video/runs/{run_id}/audio/reroll-para")
def reroll_audio_during_review(run_id: str, req: AudioRerollReq) -> dict[str, Any]:
    """Re-roll a single paragraph's TTS during audio_review_pending BEFORE paying for lipsync."""
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if state.get("review_status") != "audio_review_pending":
        raise HTTPException(status_code=409, detail="仅在「配音待确认」阶段可单独重配试听")
    profile = load_profile()
    settings = load_studio_settings()
    pf_rr = check_task_preflight("rework", profile=profile, settings=settings, extra={"needs_audio": True, "needs_lipsync": False, "needs_realign": True})
    if not pf_rr["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PREFLIGHT_BLOCKED",
                "message": "重配音前检查未通过：" + "；".join(b["title"] for b in pf_rr["blocking"]),
                "preflight": pf_rr,
            },
        )
    tiers = settings.get("speed_tiers") or {"slow": 1.04, "normal": 1.09, "fast": 1.13}
    sp = float(tiers.get(req.speed_tier, tiers.get("normal", 1.09)))
    qa = run_audio_step(
        run_dir,
        profile,
        reroll_para=int(req.para_idx),
        lock_downstream=False,
        speed_overrides={int(req.para_idx): sp},
        pron_overrides=req.pron_overrides or None,
        auto_heal=True,
    )
    return {"ok": True, "audio_qa": qa, "summary": _build_run_summary(run_dir)}


@app.post("/api/video/runs/{run_id}/audio/confirm-continue")
def confirm_audio_and_continue_produce(run_id: str) -> dict[str, Any]:
    """Resume Phase B (broll -> lipsync -> render) after optional Phase A audio review."""
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if is_legacy_archived_state(state):
        raise HTTPException(status_code=403, detail="历史归档任务不可继续制作")
    if state.get("review_status") in ("producing", "reworking"):
        existing = JOB_MANAGER.get_active_job_for_run(run_id)
        return {"ok": True, "already_running": True, "job": existing, "summary": _build_run_summary(run_dir)}
    if state.get("review_status") != "audio_review_pending":
        raise HTTPException(status_code=409, detail="当前任务不在「配音待确认」状态")

    profile = load_profile()
    settings = load_studio_settings()
    script_cur = _read_json(run_dir / "script.json") or {}
    pf_cont = check_task_preflight(
        "auto_produce",
        profile=profile,
        settings=settings,
        extra={"duration_tier": normalize_duration_tier(script_cur.get("duration_tier"))},
    )
    if not pf_cont["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PREFLIGHT_BLOCKED",
                "message": "继续出片前检查未通过：" + "；".join(b["title"] for b in pf_cont["blocking"]),
                "preflight": pf_cont,
            },
        )

    cur_hash = str(state.get("approved_script_hash") or "audio_ok")
    idem = f"resume_b:{run_id}:{cur_hash}"
    job = JOB_MANAGER.submit_auto_produce(
        run_id,
        run_dir,
        idempotency_key=idem,
        pause_after_audio=False,
        resume_from_audio=True,
    )
    return {"ok": True, "job": job, "summary": _build_run_summary(run_dir)}


@app.post("/api/video/runs/{run_id}/script/reject")
def reject_script(run_id: str) -> dict[str, Any]:
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if is_legacy_archived_state(state):
        raise HTTPException(status_code=403, detail="历史归档任务不可变更状态")
    if state.get("script_locked") or state.get("review_status") in ("producing", "reworking", "approved"):
        raise HTTPException(status_code=409, detail="当前状态不可标记为不采用")

    def _mut(st: dict[str, Any]) -> None:
        st["review_status"] = "script_rejected"
        st["is_archived"] = True

    update_state_atomic(run_dir, _mut)
    return {"ok": True, "summary": _build_run_summary(run_dir)}


@app.post("/api/video/runs/{run_id}/retry")
def retry_failed_run(run_id: str) -> dict[str, Any]:
    """Resume a failed task from its checkpoint (script gen or auto-produce)."""
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if is_legacy_archived_state(state):
        raise HTTPException(status_code=403, detail="历史归档任务不可重试制作")
    if state.get("review_status") != "failed":
        raise HTTPException(status_code=409, detail="仅异常状态的任务需要重试")

    # Case 1: failed during script generation (no locked script yet)
    if not state.get("script_locked"):
        pf_rt_sc = check_task_preflight("script_gen", extra={"model_role": "script_writer"})
        if not pf_rt_sc["ready"]:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "PREFLIGHT_BLOCKED",
                    "message": "重试写稿前检查未通过：" + "；".join(b["title"] for b in pf_rt_sc["blocking"]),
                    "preflight": pf_rt_sc,
                },
            )
        topic = _read_json(run_dir / "topic.json") or {}
        tpath = pathlib.Path(topic["transcript"]) if topic.get("transcript") else None
        ranges = topic.get("line_ranges") or []
        valid_pairs = [(int(p[0]), int(p[1])) for p in ranges if isinstance(p, list) and len(p) == 2]
        if not tpath or not tpath.is_file() or not valid_pairs:
            raise HTTPException(status_code=400, detail="缺少有效直播原话区间，无法重新写稿")
        evidence = _extract_transcript_excerpt(tpath, valid_pairs)
        profile = load_profile()
        script = generate_script_three_stage(
            topic_brief=topic.get("topic_brief") or topic.get("title_line1") or run_dir.name,
            evidence_quotes=evidence,
            out_run_dir=run_dir,
            profile=profile,
            duration_tier=normalize_duration_tier(topic.get("duration_tier") or (state.get("source") or {}).get("duration_tier")),
        )
        shash = compute_script_hash(script)

        def _ready(s: dict[str, Any]) -> None:
            s["review_status"] = "script_pending"
            s["script_rev"] = int(s.get("script_rev") or 0) + 1
            s["script_hash"] = shash
            s["error_info"] = None

        update_state_atomic(run_dir, _ready)
        return {"ok": True, "mode": "script_retried", "summary": _build_run_summary(run_dir)}

    # Case 2: failed during production -> resume from existing checkpoints
    profile_rt = load_profile()
    settings_rt = load_studio_settings()
    script_rt = _read_json(run_dir / "script.json") or {}
    pf_rt_pr = check_task_preflight(
        "auto_produce",
        profile=profile_rt,
        settings=settings_rt,
        extra={"duration_tier": normalize_duration_tier(script_rt.get("duration_tier"))},
    )
    if not pf_rt_pr["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PREFLIGHT_BLOCKED",
                "message": "从断点重试前检查未通过：" + "；".join(b["title"] for b in pf_rt_pr["blocking"]),
                "preflight": pf_rt_pr,
            },
        )
    idem = f"retry:{run_id}:{state.get('approved_script_hash')}:{int(os.path.getmtime(run_dir / 'state.json'))}"
    job = JOB_MANAGER.submit_auto_produce(run_id, run_dir, idempotency_key=idem, force=False)
    return {"ok": True, "mode": "produce_resumed", "job": job, "summary": _build_run_summary(run_dir)}


# ---------------------------------------------------------------------------
# Review Gate #2: Rework Drafts, Locator, Compiler, Consolidated Submit & Export
# ---------------------------------------------------------------------------

class ReworkDraftReq(BaseModel):
    version: str
    items: list[dict[str, Any]]


@app.put("/api/video/runs/{run_id}/rework-draft")
def save_rework_draft(run_id: str, req: ReworkDraftReq) -> dict[str, Any]:
    """Persist uncommitted rework items isolated by (run_id, version)."""
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if is_legacy_archived_state(state):
        return {"ok": True, "readonly_archive": True, "version": req.version, "items": req.items}
    draft_path = run_dir / "rework_drafts.json"
    doc = _read_json(draft_path) or {"by_version": {}}
    by_ver = doc.setdefault("by_version", {})
    by_ver[req.version] = req.items
    doc["updated_at"] = utc_now_iso()
    atomic_write_json(draft_path, doc)
    return {"ok": True, "version": req.version, "count": len(req.items)}


class LocateReq(BaseModel):
    time_sec: float | None
    version: str | None = None


@app.post("/api/video/runs/{run_id}/rework/locate")
def rework_locate(run_id: str, req: LocateReq) -> dict[str, Any]:
    run_dir = _resolve_run_dir(run_id)
    bundle = get_version_bundle(run_dir, version=req.version)
    profile = load_profile()
    return locate_at_time(req.time_sec, bundle, profile)


class CompileReworkReq(BaseModel):
    note: str
    time_sec: float | None = None
    seg_id: str | None = None
    version: str | None = None
    require_scope: bool = True
    locked_mentions: list[dict[str, Any]] | None = None


@app.post("/api/video/runs/{run_id}/rework/compile")
def rework_compile(run_id: str, req: CompileReworkReq) -> dict[str, Any]:
    """Compile natural-language feedback via DeepSeek + strict deterministic Python validator."""
    run_dir = _resolve_run_dir(run_id)
    bundle = get_version_bundle(run_dir, version=req.version)
    profile = load_profile()
    settings = load_studio_settings()
    pf_cmp = check_task_preflight("rework_compile", profile=profile, settings=settings, extra={"model_role": "rework_compiler"})
    if not pf_cmp["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PREFLIGHT_BLOCKED",
                "message": "解析返工意见前检查未通过：" + "；".join(b["title"] for b in pf_cmp["blocking"]),
                "preflight": pf_cmp,
            },
        )
    try:
        res = compile_natural_language_rework(
            req.note,
            req.time_sec,
            bundle,
            profile,
            settings,
            seg_id=req.seg_id,
            require_scope=req.require_scope,
            locked_mentions=req.locked_mentions,
        )
        cost = float(res.get("est_cost_cny") or 0.0)
        state = read_state_readonly(run_dir)
        if cost > 0 and state and not is_legacy_archived_state(state):
            def _add_c(st: dict[str, Any]) -> None:
                c = st.setdefault("cost_cny", {})
                c["deepseek_est"] = round(float(c.get("deepseek_est") or 0.0) + cost, 4)

            update_state_atomic(run_dir, _add_c)
        return res
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"返工意图解析失败：{e}")


class PlanReworkReq(BaseModel):
    version: str | None = None
    items: list[dict[str, Any]]


@app.post("/api/video/runs/{run_id}/rework/plan")
def rework_plan(run_id: str, req: PlanReworkReq) -> dict[str, Any]:
    """Validate, deduplicate, and preview consolidated rework execution plan & cost."""
    run_dir = _resolve_run_dir(run_id)
    bundle = get_version_bundle(run_dir, version=req.version)
    profile = load_profile()
    settings = load_studio_settings()
    return build_consolidated_rework_plan(req.items, bundle, profile, settings)


class SubmitReworkReq(BaseModel):
    version: str
    items: list[dict[str, Any]]
    confirm_executable_only: bool = False
    budget_confirmed: bool = False
    allow_overflow_recompute: bool = False
    idempotency_key: str | None = None


@app.post("/api/video/runs/{run_id}/rework/submit")
def rework_submit(run_id: str, req: SubmitReworkReq) -> dict[str, Any]:
    """Submit consolidated rework items producing v(N+1) with single render and version isolation."""
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if is_legacy_archived_state(state):
        raise HTTPException(status_code=403, detail="历史归档任务为只读保护，不可直接触发返工")
    is_pure_zero_cost_packaging = bool(req.items) and all(
        str(x.get("action") or "") in ("edit_subtitle_style", "edit_audio_mix", "edit_disclaimer") for x in req.items
    )
    if state.get("review_status") == "approved" and not is_pure_zero_cost_packaging:
        raise HTTPException(status_code=409, detail="该成片已审批完成，如需重做请新建任务")
    if state.get("review_status") in ("producing", "reworking"):
        raise HTTPException(status_code=409, detail="当前视频正在制作中，请等待完成后再提交返工")

    latest_num = latest_version_num(run_dir)
    if req.version != f"v{latest_num}":
        raise HTTPException(status_code=409, detail=f"请切回最新版本 v{latest_num} 后再提交返工")

    bundle = get_version_bundle(run_dir, version=req.version)
    profile = load_profile()
    settings = load_studio_settings()
    plan = build_consolidated_rework_plan(req.items, bundle, profile, settings)

    if plan["clarification_items"]:
        raise HTTPException(status_code=422, detail="清单中还有未明确的模糊意见，请先点选澄清或删除后再提交")
    if int(plan.get("missing_scope_count") or 0) > 0:
        raise HTTPException(
            status_code=422,
            detail=f"清单中还有 {int(plan['missing_scope_count'])} 处文字改动未选择改动类型（仅改字幕 / 改字+重配音 / 改字+重配音+改口型），请先逐一选择后再提交",
        )
    if not plan["executable_items"]:
        raise HTTPException(status_code=422, detail="当前清单没有可执行项（不支持项无法自动处理）")
    if plan["unsupported_items"] and not req.confirm_executable_only:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "HAS_UNSUPPORTED_ITEMS",
                "message": "清单中含有暂不支持项，不能算作已处理；请确认仅执行可执行项或改选替代方案",
                "plan": plan,
            },
        )
    if plan["needs_budget_confirm"] and not req.budget_confirmed:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "BUDGET_CONFIRM_REQUIRED",
                "message": f"本次返工预估费用 ¥{plan['est_cost_cny']:.2f} 达到确认阈值 ¥{plan['budget_confirm_threshold_cny']:.2f}，请二次确认",
                "plan": plan,
            },
        )

    # Preflight gate strictly scoped to what this rework plan actually needs (zero-cost subtitle/broll never requires API keys!)
    ms = plan.get("merged_summary") or {}
    rw_needs_audio = bool(ms.get("reroll_audio_paras"))
    rw_needs_lipsync = bool(ms.get("patch_lipsync_segs"))
    rw_needs_realign = bool(ms.get("realign_subtitles") or rw_needs_audio)
    pf_rw = check_task_preflight(
        "rework",
        profile=profile,
        settings=settings,
        extra={
            "needs_audio": rw_needs_audio,
            "needs_lipsync": rw_needs_lipsync,
            "needs_realign": rw_needs_realign,
        },
    )
    if not pf_rw["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PREFLIGHT_BLOCKED",
                "message": "返工前检查未通过：" + "；".join(b["title"] for b in pf_rw["blocking"]),
                "preflight": pf_rw,
            },
        )

    idem = req.idempotency_key or hashlib.sha256(
        f"rework:{run_id}:{req.version}:{json.dumps(plan['merged_summary'], sort_keys=True)}:{req.allow_overflow_recompute}".encode()
    ).hexdigest()[:16]
    # Keep rework drafts intact until rework actually succeeds (cleared inside job_orchestrator on completion!)
    plan_for_job = dict(plan)
    plan_for_job["_source_version"] = req.version
    job = JOB_MANAGER.submit_rework(
        run_id,
        run_dir,
        plan=plan_for_job,
        idempotency_key=idem,
        allow_overflow_recompute=req.allow_overflow_recompute,
    )

    return {"ok": True, "job": job, "plan": plan, "summary": _build_run_summary(run_dir)}


class ApproveExportReq(BaseModel):
    version: str
    clear_pending_drafts: bool = False


@app.post("/api/video/runs/{run_id}/video/approve-export")
def approve_and_export_video(run_id: str, req: ApproveExportReq) -> dict[str, Any]:
    """Review Gate #2: Backend-enforced approval & export ONLY for the exact reviewed video version."""
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if is_legacy_archived_state(state):
        raise HTTPException(status_code=403, detail="历史归档样本不可执行正式审批导出")
    if state.get("review_status") in ("producing", "reworking"):
        raise HTTPException(status_code=409, detail="视频正在制作中，完成后再审核导出")

    try:
        ver_label, video_path = resolve_version_video_path(run_dir, version=req.version)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))

    bundle = get_version_bundle(run_dir, version=ver_label)
    verify = bundle.get("verify_result") or {}
    if verify and verify.get("pass") is False:
        raise HTTPException(status_code=422, detail="该版本全片质检未通过，禁止审批导出")

    ver_num = int(ver_label.lstrip("v"))
    script = bundle.get("script") or _read_json(run_dir / "script.json") or {}
    title = script.get("title_recommended") or {}
    safe_base = re.sub(r"[\\/:*?\"<>|\s]+", "_", f"{run_dir.name}_{title.get('line1', '')}_{title.get('line2', '')}").strip("_")[:64].strip("_") or run_dir.name[:40]
    safe_title = f"{safe_base}_{ver_label}"
    export_dir = get_export_dir()
    export_dir.mkdir(parents=True, exist_ok=True)
    dst = export_dir / f"{safe_title}.mp4"
    shutil.copy2(video_path, dst)

    def _mut(st: dict[str, Any]) -> None:
        st["review_status"] = "approved"
        st["approved_video_version"] = ver_num
        st["approved_at"] = utc_now_iso()
        st["exported_path"] = str(dst)
        st["error_info"] = None

    update_state_atomic(run_dir, _mut)
    if req.clear_pending_drafts:
        draft_path = run_dir / "rework_drafts.json"
        doc = _read_json(draft_path) or {"by_version": {}}
        doc.setdefault("by_version", {})[ver_label] = []
        atomic_write_json(draft_path, doc)

    return {
        "ok": True,
        "approved_version": ver_label,
        "exported_path": str(dst),
        "summary": _build_run_summary(run_dir),
    }


@app.post("/api/video/runs/{run_id}/video/reopen")
def reopen_approved_video(run_id: str) -> dict[str, Any]:
    """Allow reverting an approved video back to video_pending so the user can continue reworking it."""
    run_dir = _resolve_run_dir(run_id)
    state = read_state_readonly(run_dir) or {}
    if is_legacy_archived_state(state):
        raise HTTPException(status_code=403, detail="历史归档任务不可撤回通过")
    if state.get("review_status") != "approved":
        raise HTTPException(status_code=409, detail="当前视频并非「已通过」状态")

    def _reopen_mut(st: dict[str, Any]) -> None:
        st["review_status"] = "video_pending"
        st["approved_video_version"] = None
        st["approved_at"] = None

    update_state_atomic(run_dir, _reopen_mut)
    return {"ok": True, "summary": _build_run_summary(run_dir)}


def _assert_approved_for_export(run_dir: pathlib.Path, version: str | None = None) -> tuple[str, pathlib.Path]:
    """Hard backend gate: no formal export/clipboard copy for unapproved video versions."""
    state = read_state_readonly(run_dir) or {}
    if state.get("review_status") != "approved" or not state.get("approved_video_version"):
        raise HTTPException(status_code=403, detail="该成片尚未通过人工审核，禁止导出或复制正式成品")
    approved_ver = f"v{int(state['approved_video_version'])}"
    if version and version != approved_ver:
        raise HTTPException(status_code=403, detail=f"仅已审核通过的版本 {approved_ver} 允许导出（当前请求为 {version}）")
    ver_label, vpath = resolve_version_video_path(run_dir, version=approved_ver)
    return ver_label, vpath


class ActionReq(BaseModel):
    version: str | None = None


def _copy_file_to_macos_clipboard(file_path: pathlib.Path) -> None:
    """Copy a real file object (public.file-url + NSFilenamesPboardType) to macOS NSPasteboard."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    jxa = r'''
ObjC.import("AppKit");
ObjC.import("Foundation");
function run(argv) {
  var path = argv[0];
  var url = $.NSURL.fileURLWithPath(path);
  var pb = $.NSPasteboard.generalPasteboard;
  pb.clearContents;
  var arr = $.NSArray.arrayWithObject(url);
  var ok = pb.writeObjects(arr);
  var urls = pb.readObjectsForClassesOptions($.NSArray.arrayWithObject($.NSURL), $());
  var readBack = urls && urls.count > 0 ? ObjC.unwrap(urls.objectAtIndex(0).path) : "";
  return JSON.stringify({ ok: Boolean(ok), readBack: readBack });
}
'''
    proc = subprocess.run(
        ["osascript", "-l", "JavaScript", "-e", jxa, str(file_path)],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"osascript exited with {proc.returncode}")
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
    if not lines:
        raise RuntimeError("剪贴板写入未返回确认结果")
    info = json.loads(lines[-1])
    if not info.get("ok") or not info.get("readBack"):
        raise RuntimeError("剪贴板写入校验失败")


@app.post("/api/video/runs/{run_id}/actions/{action}")
def run_action(run_id: str, action: str, req: ActionReq | None = None) -> dict[str, Any]:
    """Restricted utility actions enforcing approval gates (zero hardcoded pre-approval Desktop export!)."""
    req = req or ActionReq()
    run_dir = _resolve_run_dir(run_id)

    if action == "copy_clipboard":
        _, target = _assert_approved_for_export(run_dir, version=req.version)
        state = read_state_readonly(run_dir) or {}
        exp = pathlib.Path(state["exported_path"]) if state.get("exported_path") else target
        final_target = exp if exp.is_file() else target
        try:
            _copy_file_to_macos_clipboard(final_target)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"复制到剪贴板失败：{e}")
        return {"ok": True, "path": str(final_target), "filename": final_target.name}

    if action == "reveal_finder":
        _, target = _assert_approved_for_export(run_dir, version=req.version)
        state = read_state_readonly(run_dir) or {}
        exp = pathlib.Path(state["exported_path"]) if state.get("exported_path") else target
        final_target = exp if exp.is_file() else target
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            proc = subprocess.run(["open", "-R", str(final_target)], capture_output=True, text=True, timeout=10)
            if proc.returncode != 0:
                raise HTTPException(status_code=500, detail=f"打开 Finder 失败：{proc.stderr.strip() or proc.returncode}")
        return {"ok": True, "path": str(final_target), "filename": final_target.name}

    if action == "save_gold_example":
        script = _read_json(run_dir / "script.json")
        if not script:
            raise HTTPException(status_code=404, detail="未找到稿件")
        ex_dst = get_script_examples_path()
        data = _read_json(ex_dst) or _read_json(get_repo_script_examples_path()) or {"examples": []}
        examples = list(data.get("examples") or [])
        ex_id = f"gold_{run_dir.name}"
        examples = [e for e in examples if isinstance(e, dict) and e.get("example_id") != ex_id]
        examples.insert(0, {
            "example_id": ex_id,
            "status": "approved_studio",
            "title": script["title_recommended"],
            "tagline": script.get("tagline", ""),
            "segments": [
                {"id": s["id"], "visual_type": s["visual_type"], "text": s["text"], "highlight": s.get("highlight", [])}
                for s in script["segments"]
            ],
        })
        data["examples"] = examples
        atomic_write_json(ex_dst, data)
        return {"ok": True, "total_examples": len(examples)}

    raise HTTPException(status_code=400, detail=f"不支持的操作: {action}")


# ---------------------------------------------------------------------------
# Reusable B-roll Library & Vision Ingest
# ---------------------------------------------------------------------------

def _classify_broll_category(item: dict[str, Any]) -> str:
    hay = f"{' '.join(item.get('tags') or [])} {item.get('description') or ''} {item.get('school') or ''}"
    if any(k in hay for k in ("实验室", "科研", "机械臂", "代码", "算法", "芯片", "电子", "仪器", "工科", "理工")):
        return "实验室与工科科研"
    if any(k in hay for k in ("图书馆", "书架", "自习", "教室", "上课", "黑板", "学术", "讲座")):
        return "图书馆与学习"
    if any(k in hay for k in ("校门", "主楼", "校徽", "清华", "北大", "北京大学", "北航", "浙大", "浙江大学", "上交", "上海交通", "复旦", "南大", "南京大学", "武大", "哈工大")):
        return "名校校门与地标"
    if any(k in hay for k in ("城市", "地铁", "写字楼", "通勤", "职场", "大厂", "夜景", "街道")):
        return "城市与职场"
    return "校园风光与建筑"


@app.get("/api/video/broll")
def list_broll(kind: str = "all", q: str = "", category: str = "all") -> dict[str, Any]:
    profile = load_profile()
    merge_vetted_fresh_into_index(profile)
    items = load_broll_index(profile)
    out = []
    cat_counts: dict[str, int] = {}
    ql = q.strip().lower()
    for x in items:
        if x.get("type") not in ("video", "photo"):
            continue
        if not x.get("prefer", False):
            continue
        if not pathlib.Path(x.get("file", "")).is_file():
            continue
        if kind in ("video", "photo") and x.get("type") != kind:
            continue
        if ql:
            hay = f"{x.get('id','')} {' '.join(x.get('tags') or [])} {x.get('description','')} {x.get('school','')}".lower()
            if ql not in hay:
                continue
        cat = _classify_broll_category(x)
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
        if category and category != "all" and cat != category:
            continue
        out.append({
            "id": x["id"],
            "type": x["type"],
            "category": cat,
            "tags": x.get("tags") or [],
            "school": x.get("school", ""),
            "description": x.get("description", ""),
            "duration_sec": x.get("duration_sec"),
            "resolution": x.get("resolution"),
            "thumb_url": f"/api/video/broll/{x['id']}/thumb",
            "media_url": f"/api/video/broll/{x['id']}/media",
        })
    cat_order = ["名校校门与地标", "实验室与工科科研", "图书馆与学习", "校园风光与建筑", "城市与职场"]
    categories = [{"name": c, "count": cat_counts.get(c, 0)} for c in cat_order if cat_counts.get(c, 0) > 0]
    return {"total": len(out), "categories": categories, "items": out}


@app.get("/api/video/broll/{asset_id}/media")
def broll_media(asset_id: str) -> FileResponse:
    profile = load_profile()
    items = load_broll_index(profile)
    asset = next((x for x in items if x.get("id") == asset_id), None)
    if not asset or not pathlib.Path(asset["file"]).is_file():
        raise HTTPException(status_code=404, detail="素材不存在")
    return FileResponse(str(asset["file"]))


@app.get("/api/video/broll/{asset_id}/thumb")
def broll_thumb(asset_id: str) -> FileResponse:
    profile = load_profile()
    items = load_broll_index(profile)
    asset = next((x for x in items if x.get("id") == asset_id), None)
    if not asset or not pathlib.Path(asset["file"]).is_file():
        raise HTTPException(status_code=404, detail="素材不存在")

    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = THUMB_CACHE_DIR / f"{asset_id}.jpg"
    if not cached.is_file():
        src = asset["file"]
        if asset["type"] == "photo":
            img = cv2.imread(src)
        else:
            cap = cv2.VideoCapture(src)
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            cap.set(cv2.CAP_PROP_POS_FRAMES, min(20, max(0, total // 3)))
            ok, img = cap.read()
            cap.release()
            if not ok:
                img = None
        if img is None:
            raise HTTPException(status_code=500, detail="缩略图生成失败")
        h, w = img.shape[:2]
        tw = 320
        th = max(1, int(round(h * tw / float(w))))
        thumb = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)
        cv2.imwrite(str(cached), thumb, [cv2.IMWRITE_JPEG_QUALITY, 82])
    return FileResponse(str(cached), media_type="image/jpeg")


@app.post("/api/video/broll/vision-ingest")
async def upload_and_vision_ingest(file: UploadFile = File(...)) -> dict[str, Any]:
    profile = load_profile()
    pf_vi = check_task_preflight("vision_ingest", profile=profile)
    if not pf_vi["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PREFLIGHT_BLOCKED",
                "message": "素材 AI 体检前检查未通过：" + "；".join(b["title"] for b in pf_vi["blocking"]),
                "preflight": pf_vi,
            },
        )
    suffix = pathlib.Path(file.filename or "clip.mp4").suffix or ".mp4"
    with tempfile.TemporaryDirectory(prefix="studio_upload_") as td:
        tmp = pathlib.Path(td) / f"upload{suffix}"
        with tmp.open("wb") as f:
            shutil.copyfileobj(file.file, f)
        res = vision_ingest_asset(tmp, profile, dry_run=False, source_name="StudioUpload")
    return res


# ---------------------------------------------------------------------------
# Studio API Credentials & Configuration Center (Masked Keys Only!)
# ---------------------------------------------------------------------------

API_PROVIDERS_SPEC = {
    pid: {
        "label": f"{meta['name']}（{meta['role_label']}）",
        "name": meta["name"],
        "env_key": meta["env_key"],
        "role": meta["role_label"],
    }
    for pid, meta in PROVIDER_CATALOG.items()
}

WRITER_MODEL_PRESETS = [
    {"id": "atlas_gem37", "provider": "atlascloud", "model": "google/gemini-3.7-flash", "label": "Gemini 3.7 Flash（推荐 · ~¥0.085/篇 · 28s）"},
    {"id": "atlas_gpt62", "provider": "atlascloud", "model": "openai/gpt-6.2-sol", "label": "GPT-6.2 Sol（最自然像真人 · ~¥0.23/篇 · 27s）"},
    {"id": "atlas_gem31pro", "provider": "atlascloud", "model": "google/gemini-3.1-pro-preview", "label": "Gemini 3.1 Pro（强推理 · ~¥0.26/篇 · 89s）"},
    {"id": "deepseek_flash", "provider": "deepseek", "model": "deepseek-flash", "label": "DeepSeek Flash（极速低价 · ~¥0.04/篇 · 16s）"},
]

LIPSYNC_PROVIDER_OPTIONS = [
    {
        "id": "wavespeed",
        "name": "WaveSpeedAI（推荐 · 速度快）",
        "summary": "官方 Serverless LatentSync，几乎不用排队，支持支付宝充值。",
        "cost_hint": "短片口型约 ¥2.1–2.4（全流程约 ¥2.5–2.7）· 中片口型约 ¥3.5（全流程约 ¥3.6–4.4）",
    },
    {
        "id": "runninghub",
        "name": "RunningHub（低成本 / 老客户兼容）",
        "summary": "经典 ComfyUI 工作流，支持消费级 RH 币与企业钱包现金，高峰期可能需短暂排队。",
        "cost_hint": "短片口型约 ¥0.8–1.1（全流程约 ¥1.1–1.5）· 中片口型约 ¥1.5（全流程约 ¥1.8–2.2）",
    },
]


def _read_provider_key(provider_id: str) -> str:
    return read_provider_key(provider_id)


def _mask_key(val: str) -> str:
    return mask_key(val)


def _write_provider_key(provider_id: str, new_val: str) -> None:
    profile = load_profile()
    vp = load_voice_preset(profile)
    check = sanitize_and_validate_key_input(
        provider_id,
        new_val,
        known_voice_id=str(vp.get("voice_id") or ""),
        known_webapp_id=str((profile.get("runninghub") or {}).get("webapp_id") or ""),
    )
    if not check["ok"]:
        raise HTTPException(status_code=400, detail=check["error"])
    write_provider_secret_atomic(provider_id, check["clean_key"])


@app.get("/api/video/health")
def get_studio_health() -> dict[str, Any]:
    """Machine-readable health & pre-upgrade safety check (ALL active jobs, real Whisper structure, assets, version)."""
    profile = load_profile()
    vp = load_voice_preset(profile)
    broll_dir = pathlib.Path(profile["paths"]["broll_dir"])
    broll_idx = pathlib.Path(profile["paths"]["broll_index"])
    broll_count = 0
    if broll_idx.is_file():
        try:
            items = json.loads(broll_idx.read_text(encoding="utf-8"))
            for x in items:
                if not isinstance(x, dict) or not x.get("prefer", False) or not x.get("file"):
                    continue
                fp = pathlib.Path(str(x["file"]))
                if not fp.is_absolute():
                    fp = (broll_dir / fp).resolve()
                if fp.is_file():
                    broll_count += 1
        except Exception:
            broll_count = 0
    ava_dir = pathlib.Path(profile["paths"]["avatar_base_dir"])
    ava_files = sorted(p.name for p in ava_dir.glob("*.mp4")) if ava_dir.is_dir() else []
    bgm_list = profile["paths"].get("bgm_pool") or []
    bgm_ready = bool(bgm_list and pathlib.Path(bgm_list[0]).is_file())
    cta_ready = pathlib.Path(profile["paths"]["cta_avatar"]).is_file()

    # Count ALL actively running OR queued jobs (production, rework, batch script gen, topic analysis, livestream transcription)
    active_runs: list[dict[str, Any]] = []
    seen_active_rids: set[str] = set()
    for d in _discover_run_dirs():
        st = read_state_readonly(d) or {}
        if st.get("is_archived"):
            continue
        if st.get("review_status") in ("producing", "reworking"):
            rid = _encode_run_id(d)
            seen_active_rids.add(rid)
            active_runs.append({
                "run_id": rid,
                "review_status": st.get("review_status"),
                "stage": (st.get("active_job") or {}).get("stage"),
            })
    for mj in JOB_MANAGER.list_all_active_jobs():
        if mj.get("kind") in ("auto_produce", "rework"):
            rid = str(mj.get("run_id") or "")
            if rid and rid not in seen_active_rids:
                seen_active_rids.add(rid)
                active_runs.append({
                    "run_id": rid,
                    "review_status": "reworking" if mj.get("kind") == "rework" else "producing",
                    "stage": mj.get("stage") or mj.get("status"),
                })
    active_batch = [j for j in JOB_MANAGER.list_batch_jobs() if j.get("status") in ("queued", "running")]
    active_analyzes = JOB_MANAGER.list_active_jobs_by_kind("livestream_analyze")
    active_transcriptions = TRANSCRIBE_MANAGER.list_active_jobs()
    total_active = len(active_runs) + len(active_batch) + len(active_analyzes) + len(active_transcriptions)

    hf_dir = get_hf_cache_dir()
    wh_chk = inspect_whisper_cache(hf_dir)
    stamp = load_readiness_stamp()
    stamp_ok = is_stamp_fresh(stamp, hf_dir)
    wh_stamp_ok = bool(stamp_ok and ((stamp or {}).get("capabilities") or {}).get("whisper_offline", {}).get("ok"))
    env_verified = bool(
        wh_stamp_ok
        and ((stamp or {}).get("capabilities") or {}).get("local_render", {}).get("ok")
    )
    whisper_state = "verified" if (wh_chk["ok"] and wh_stamp_ok) else wh_chk["state"]

    return {
        "ok": True,
        "version": get_app_version(),
        "repo": str(REPO_ROOT),
        "time": utc_now_iso(),
        "standalone_mode": is_standalone_mode(),
        "data_dir": str(get_data_dir() or REPO_ROOT),
        "runs_root": str(RUNS_ROOT),
        "frontend_built": (WEB_DIST_DIR / "index.html").is_file(),
        "active_production_jobs": total_active,
        "active_total_jobs": total_active,
        "active_runs": active_runs,
        "active_batches": len(active_batch),
        "active_analyzes": len(active_analyzes),
        "active_transcriptions": len(active_transcriptions),
        "lipsync_provider": str(profile.get("lipsync_provider") or "wavespeed"),
        "voice_id": vp.get("voice_id"),
        "assets": {
            "broll_ready": broll_count >= 16,
            "broll_count": broll_count,
            "avatar_bases_ready": len(ava_files) >= 1,
            "avatar_base_count": len(ava_files),
            "bgm_ready": bgm_ready,
            "cta_avatar_ready": cta_ready,
        },
        "whisper_ready": bool(wh_chk["ok"]),
        "whisper_state": whisper_state,
        "env_verified": env_verified,
    }


@app.get("/api/video/config/overview")
def get_config_overview() -> dict[str, Any]:
    settings = load_studio_settings()
    profile = load_profile()
    vp = load_voice_preset(profile)
    reqs = compute_provider_requirements(profile, settings)
    active_ls = str(reqs["wavespeed"]["active_lipsync"])
    providers = []
    missing_required: list[str] = []
    unverified_required: list[str] = []
    failed_required: list[str] = []

    for pid in ("atlascloud", "deepseek", "minimax", "wavespeed", "runninghub"):
        meta = PROVIDER_CATALOG[pid]
        val, src = read_provider_key_with_source(pid)
        cached_st = get_cached_provider_status(pid, val, profile=profile, settings=settings)
        rinfo = reqs[pid]
        is_required = bool(rinfo["required"])
        req_badge = str(rinfo["requirement_badge"])

        env_val = os.environ.get(meta["env_key"], "").strip()
        env_shadow_warning = bool(env_val and val and src == "local_secret" and env_val != val)

        if is_required:
            if not val:
                missing_required.append(pid)
            elif not cached_st.get("ok"):
                unverified_required.append(pid)
                if str(cached_st.get("status_code") or "") in (
                    "auth_failed",
                    "permission_denied",
                    "insufficient_balance",
                    "model_or_resource_unavailable",
                    "format_error",
                ) or cached_st.get("saved_unverified"):
                    failed_required.append(pid)

        providers.append({
            "id": pid,
            "name": meta["name"],
            "label": f"{meta['name']}（{meta['role_label']}）",
            "role": meta["role_label"],
            "env_key": meta["env_key"],
            "configured": bool(val),
            "masked": _mask_key(val),
            "source": src,
            "env_shadow_warning": env_shadow_warning,
            "required": is_required,
            "requirement_badge": req_badge,
            "can_switch_to_deepseek": bool(rinfo.get("can_switch_to_deepseek")),
            "console_url": meta["console_url"],
            "billing_url": meta["billing_url"],
            "click_steps": meta["click_steps"],
            "copy_field": meta["copy_field"],
            "not_this": meta["not_this"],
            "region_note": meta["region_note"],
            "placeholder": meta["placeholder"],
            "key_type_label": meta["key_type_label"],
            "status": cached_st,
        })

    # Compact local readiness summary (fast, zero blocking, no secrets)
    hf_dir = get_hf_cache_dir()
    wh_chk = inspect_whisper_cache(hf_dir)
    stamp = load_readiness_stamp()
    stamp_ok = is_stamp_fresh(stamp, hf_dir)
    ava_dir = pathlib.Path(profile["paths"]["avatar_base_dir"])
    ava_cnt = len(list(ava_dir.glob("*.mp4"))) if ava_dir.is_dir() else 0

    wh_stamp_ok = bool(stamp_ok and ((stamp or {}).get("capabilities") or {}).get("whisper_offline", {}).get("ok"))
    local_env = {
        "whisper_ok": bool(wh_chk["ok"]),
        "whisper_state": "verified" if (wh_chk["ok"] and wh_stamp_ok) else wh_chk["state"],
        "whisper_detail": wh_chk["detail"],
        "verified": bool(wh_stamp_ok and ((stamp or {}).get("capabilities") or {}).get("local_render", {}).get("ok")),
        "verified_at": (stamp or {}).get("verified_at") if stamp_ok else None,
        "avatar_base_count": ava_cnt,
    }

    needs_setup = bool(missing_required or unverified_required or not local_env["whisper_ok"] or ava_cnt == 0)
    return {
        "app_version": get_app_version(),
        "standalone_mode": is_standalone_mode(),
        "data_dir": str(get_data_dir() or REPO_ROOT),
        "voice_id": vp.get("voice_id") or "",
        "lipsync_provider": active_ls,
        "lipsync_provider_source": str(profile.get("lipsync_provider_source") or "default"),
        "lipsync_options": LIPSYNC_PROVIDER_OPTIONS,
        "providers": providers,
        "writer_presets": WRITER_MODEL_PRESETS,
        "models": settings.get("models") or {},
        "export_dir": settings.get("export_dir") or str(get_default_export_dir()),
        "budgets": settings.get("budgets") or {},
        "concurrency": settings.get("concurrency") or {},
        "subtitle_style": normalize_subtitle_style(settings.get("subtitle_style")),
        "audio_mix": normalize_audio_mix(settings.get("audio_mix")),
        "disclaimer": normalize_disclaimer(settings.get("disclaimer")),
        "local_env": local_env,
        "onboarding": {
            "needs_setup": needs_setup,
            "missing_required_providers": missing_required,
            "unverified_required_providers": unverified_required,
            "failed_required_providers": failed_required,
            "missing_avatar_bases": ava_cnt == 0,
            "migrated_from_runninghub": str(profile.get("lipsync_provider_source") or "") == "migrated_v1_0_runninghub",
        },
    }


class UpdateApiKeysReq(BaseModel):
    keys: dict[str, str]


@app.put("/api/video/config/api-keys")
def update_api_keys(req: UpdateApiKeysReq) -> dict[str, Any]:
    updated: list[str] = []
    notes: dict[str, str] = {}
    profile = load_profile()
    settings = load_studio_settings()
    vp = load_voice_preset(profile)
    for pid, raw_val in (req.keys or {}).items():
        if pid not in API_PROVIDERS_SPEC:
            raise HTTPException(status_code=400, detail=f"不支持的服务商: {pid}")
        if raw_val is None or not str(raw_val).strip() or "••" in str(raw_val):
            continue
        chk = sanitize_and_validate_key_input(
            pid,
            str(raw_val),
            known_voice_id=str(vp.get("voice_id") or ""),
            known_webapp_id=str((profile.get("runninghub") or {}).get("webapp_id") or ""),
        )
        if not chk["ok"]:
            raise HTTPException(status_code=400, detail=f"{PROVIDER_CATALOG[pid]['name']}：{chk['error']}")
        cur_k = read_provider_key(pid)
        if cur_k and cur_k != chk["clean_key"]:
            cur_st = get_cached_provider_status(pid, cur_k, profile=profile, settings=settings)
            if cur_st.get("ok"):
                raise HTTPException(
                    status_code=409,
                    detail=f"{PROVIDER_CATALOG[pid]['name']} 已有已验证通过的有效密钥，为防止误覆盖请使用「验证并保存」接口（/api/video/config/verify-and-save）。",
                )
        write_provider_secret_atomic(pid, chk["clean_key"])
        updated.append(pid)
        if chk.get("normalized_note"):
            notes[pid] = chk["normalized_note"]
    return {"ok": True, "updated": updated, "notes": notes, "overview": get_config_overview()}


class VerifyAndSaveKeyReq(BaseModel):
    provider: str
    api_key: str | None = None
    voice_id: str | None = None
    save_if_valid: bool = True
    force_save_unverified: bool = False


@app.post("/api/video/config/verify-and-save")
def verify_and_save_provider_key(req: VerifyAndSaveKeyReq) -> dict[str, Any]:
    """Recommended V1.1 flow: sanitize & live-verify candidate key in memory BEFORE overwriting disk secret."""
    pid = (req.provider or "").strip().lower()
    if pid not in API_PROVIDERS_SPEC:
        raise HTTPException(status_code=400, detail=f"未知服务商: {req.provider}")

    profile = load_profile()
    settings = load_studio_settings()
    vp = load_voice_preset(profile)
    cand = req.api_key
    if cand is not None and (not cand.strip() or "••" in cand):
        cand = None

    had_existing = bool(read_provider_key(pid))
    clean_cand: str | None = None
    norm_note = ""

    if cand is not None:
        chk = sanitize_and_validate_key_input(
            pid,
            cand,
            known_voice_id=(req.voice_id or str(vp.get("voice_id") or "")),
            known_webapp_id=str((profile.get("runninghub") or {}).get("webapp_id") or ""),
        )
        if not chk["ok"]:
            return {
                "ok": False,
                "saved": False,
                "previous_preserved": had_existing,
                "provider": pid,
                "status_code": "format_error",
                "message": chk["error"],
                "next_step": PROVIDER_CATALOG[pid]["not_this"],
                "overview": get_config_overview(),
            }
        clean_cand = chk["clean_key"]
        norm_note = chk.get("normalized_note") or ""

    # Run live free read-only check in memory first (existing disk key & status stay untouched!)
    eff_voice_id = req.voice_id.strip() if req.voice_id and req.voice_id.strip() else None
    saved_voice_id = str(vp.get("voice_id") or "").strip()
    is_testing_saved_config = (
        clean_cand is None
        and (pid != "minimax" or not eff_voice_id or eff_voice_id == saved_voice_id)
    )
    res = verify_provider_key_live(
        pid,
        candidate_key=clean_cand,
        profile=profile,
        settings=settings,
        voice_id_override=eff_voice_id,
        persist_status=is_testing_saved_config,
    )

    saved = False
    saved_unverified = False
    if res.get("ok") and req.save_if_valid:
        if clean_cand is not None:
            write_provider_secret_atomic(pid, clean_cand)
            saved = True
        if pid == "minimax" and eff_voice_id:
            _save_voice_id_override(eff_voice_id)
            saved = True
        eff_key = clean_cand or read_provider_key(pid)
        save_provider_status_entry(
            pid,
            {**res, "saved_unverified": False},
            eff_key,
            profile=load_profile(),
            settings=settings,
            voice_id_override=eff_voice_id,
        )
    elif (not res.get("ok")) and req.force_save_unverified and clean_cand is not None:
        # Strictly allow unverified fallback save ONLY on network_error (NEVER overwrite with known 401/403/insufficient_balance!)
        if str(res.get("status_code") or "") == "network_error":
            if had_existing:
                backup_provider_secret_before_overwrite(pid)
            write_provider_secret_atomic(pid, clean_cand)
            saved = True
            saved_unverified = True
            unverified_entry = {
                **res,
                "ok": False,
                "status_code": "unverified",
                "saved_unverified": True,
                "message": "已暂存本机（网络异常尚未验证，将拦截依赖此服务的任务）",
                "next_step": "网络恢复后请点击「立即验证」，或点击「恢复原有效密钥」还原",
            }
            save_provider_status_entry(pid, unverified_entry, clean_cand, profile=profile, settings=settings, voice_id_override=eff_voice_id)
        else:
            res = {
                **res,
                "next_step": (res.get("next_step") or "") + "（鉴权/余额/资源未通过时禁止强行覆盖原有密钥）",
            }

    return {
        **res,
        "saved": saved,
        "saved_unverified": saved_unverified,
        "previous_preserved": had_existing and not saved,
        "normalized_note": norm_note or res.get("normalized_note") or "",
        "overview": get_config_overview(),
    }


@app.post("/api/video/config/api-keys/{provider_id}/restore")
def restore_provider_key(provider_id: str) -> dict[str, Any]:
    """One-click restore of previous valid provider secret after an unverified network-fallback save."""
    pid = (provider_id or "").strip().lower()
    if pid not in API_PROVIDERS_SPEC:
        raise HTTPException(status_code=400, detail=f"未知服务商: {provider_id}")
    res = restore_provider_secret_backup(pid)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("message") or "未找到可恢复的密钥备份")
    return {**res, "overview": get_config_overview()}


@app.delete("/api/video/config/api-keys/{provider_id}")
def remove_provider_key(provider_id: str) -> dict[str, Any]:
    pid = (provider_id or "").strip().lower()
    if pid not in API_PROVIDERS_SPEC:
        raise HTTPException(status_code=400, detail=f"未知服务商: {provider_id}")
    removed = delete_provider_secret(pid)
    return {"ok": True, "removed": removed, "provider": pid, "overview": get_config_overview()}


class TestProviderReq(BaseModel):
    provider: str
    candidate_key: str | None = None
    voice_id: str | None = None


@app.post("/api/video/config/test-provider")
def test_api_provider(req: TestProviderReq) -> dict[str, Any]:
    pid = (req.provider or "").strip().lower()
    if pid not in API_PROVIDERS_SPEC:
        raise HTTPException(status_code=400, detail=f"未知服务商: {req.provider}")
    cand = req.candidate_key
    if cand is not None and (not cand.strip() or "••" in cand):
        cand = None
    return verify_provider_key_live(
        pid,
        candidate_key=cand,
        voice_id_override=(req.voice_id.strip() if req.voice_id and req.voice_id.strip() else None),
        persist_status=(cand is None),
    )


def _save_voice_id_override(vid: str) -> str:
    clean = vid.strip()
    if not clean or any(c in clean for c in ("\n", "\r", "\x00")) or len(clean) > 120 or not re.match(r"^[A-Za-z0-9_.\-:]+$", clean):
        raise HTTPException(status_code=400, detail="音色 ID 格式不合法（仅允许字母、数字、下划线和连字符）")
    ov_path = get_voice_override_path() or (REPO_ROOT / "configs/.voice_preset_local.json")
    v_doc = json.loads(ov_path.read_text(encoding="utf-8")) if ov_path.is_file() else {}
    v_doc["voice_id"] = clean
    v_doc["voice_modify"] = None  # Audio red line: NEVER modify voice_modify
    atomic_write_json(ov_path, v_doc)
    return clean


class UpdateStudioConfigReq(BaseModel):
    writer_provider: str | None = None
    writer_model: str | None = None
    lipsync_provider: str | None = None
    export_dir: str | None = None
    single_video_cap_cny: float | None = None
    max_concurrent_jobs: int | None = None
    voice_id: str | None = None


@app.put("/api/video/config/studio")
def update_studio_config(req: UpdateStudioConfigReq) -> dict[str, Any]:
    cfg_path = get_settings_path()
    existing = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    adjustments: list[str] = []

    if req.writer_provider:
        wp = req.writer_provider.strip().lower()
        if wp not in ("atlascloud", "deepseek"):
            raise HTTPException(status_code=400, detail=f"不支持的写稿服务商: {wp}")
        wm = (req.writer_model or "").strip() or ("deepseek-flash" if wp == "deepseek" else "google/gemini-3.7-flash")
        models = existing.setdefault("models", {})
        models.setdefault("script_writer", {}).update({"provider": wp, "model": wm})
        models.setdefault("script_full_rewrite", {}).update({"provider": wp, "model": wm})
        # Also align topic_miner when user picks DeepSeek as primary writer so Atlas Cloud isn't secretly required
        if wp == "deepseek":
            models.setdefault("topic_miner", {}).update({"provider": "deepseek", "model": wm})
        else:
            models.setdefault("topic_miner", {}).update({"provider": wp, "model": wm, "fallback_provider": "deepseek", "fallback_model": "deepseek-flash"})

    if req.export_dir and req.export_dir.strip():
        existing["export_dir"] = req.export_dir.strip()

    if req.single_video_cap_cny is not None:
        raw_cap = round(float(req.single_video_cap_cny), 2)
        clamped_cap = max(1.0, min(50.0, raw_cap))
        if clamped_cap != raw_cap:
            adjustments.append(f"单条成本上限已自动调整为 ¥{clamped_cap:.2f}（允许范围 ¥1–¥50）")
        existing.setdefault("budgets", {})["single_video_cap_cny"] = clamped_cap

    if req.max_concurrent_jobs is not None:
        raw_conc = int(req.max_concurrent_jobs)
        clamped_conc = max(1, min(4, raw_conc))
        if clamped_conc != raw_conc:
            adjustments.append(f"云端并发数已自动调整为 {clamped_conc}（允许范围 1–4）")
        existing.setdefault("concurrency", {})["max_concurrent_jobs"] = clamped_conc
        JOB_MANAGER.update_max_concurrent(clamped_conc)

    atomic_write_json(cfg_path, existing)

    if req.lipsync_provider is not None and req.lipsync_provider.strip():
        lp = req.lipsync_provider.strip().lower()
        if lp not in ("wavespeed", "runninghub"):
            raise HTTPException(status_code=400, detail=f"不支持的对口型引擎: {lp}（仅支持 wavespeed / runninghub）")
        prof_ov = get_profile_override_path() or (REPO_ROOT / "configs/.account_profile_local.json")
        p_doc = json.loads(prof_ov.read_text(encoding="utf-8")) if prof_ov.is_file() else {}
        p_doc["lipsync_provider"] = lp
        p_doc["lipsync_provider_source"] = "user_selected"
        atomic_write_json(prof_ov, p_doc)

    if req.voice_id is not None and req.voice_id.strip():
        _save_voice_id_override(req.voice_id)

    return {"ok": True, "adjustments": adjustments, "overview": get_config_overview()}


@app.get("/api/video/env/status")
def get_env_status(full: bool = False, check_network: bool = False) -> dict[str, Any]:
    """Return structured, desensitized local runtime & capability diagnostics for UI and Customer Agents."""
    from deploy.doctor import run_doctor

    return run_doctor(check_network=check_network, full=full, runtime_gate=False)


class EnvRepairReq(BaseModel):
    target: str


@app.post("/api/video/env/repair")
def trigger_env_repair(req: EnvRepairReq) -> dict[str, Any]:
    """Execute safe scoped local environment repair (whisper | broll_paths | full_verify | ffmpeg)."""
    res = repair_environment(req.target)
    return {**res, "overview": get_config_overview()}


class PreflightReq(BaseModel):
    task_kind: str = "auto_produce"
    run_id: str | None = None
    duration_tier: str | None = None
    needs_audio: bool = False
    needs_lipsync: bool = False
    needs_realign: bool = False


@app.post("/api/video/preflight")
def run_task_preflight(req: PreflightReq) -> dict[str, Any]:
    """Fast pre-action gate (checks local capabilities, disk, assets & required API keys BEFORE locking or paying)."""
    profile = load_profile()
    settings = load_studio_settings()
    extra: dict[str, Any] = {
        "duration_tier": req.duration_tier or "short",
        "needs_audio": req.needs_audio,
        "needs_lipsync": req.needs_lipsync,
        "needs_realign": req.needs_realign,
    }
    estimate: dict[str, Any] | None = None
    if req.run_id:
        run_dir = _resolve_run_dir(req.run_id)
        script = _read_json(run_dir / "script.json")
        if script:
            extra["duration_tier"] = normalize_duration_tier(script.get("duration_tier"))
            estimate = estimate_production_metrics(script, profile, settings)
            estimate["lipsync_provider"] = str(profile.get("lipsync_provider") or "wavespeed")
    res = check_task_preflight(req.task_kind, profile=profile, settings=settings, extra=extra)
    if estimate is not None:
        res["estimate"] = estimate
    return res


# ---------------------------------------------------------------------------
# Production Static SPA Serving (Zero Vite/Node Needed at Runtime!)
# ---------------------------------------------------------------------------

if (WEB_DIST_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(WEB_DIST_DIR / "assets")), name="studio-web-assets")


@app.get("/", include_in_schema=False)
def serve_spa_root():
    idx = WEB_DIST_DIR / "index.html"
    if idx.is_file():
        return FileResponse(str(idx))
    return {"ok": True, "service": "Digital Human Studio API", "version": get_app_version(), "hint": "Run frontend build in studio/web to enable built-in UI."}


@app.get("/{full_path:path}", include_in_schema=False)
def serve_spa_fallback(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found")
    dist_root = WEB_DIST_DIR.resolve()
    candidate = (WEB_DIST_DIR / full_path).resolve()
    if candidate.is_relative_to(dist_root) and candidate.is_file():
        return FileResponse(str(candidate))
    idx = WEB_DIST_DIR / "index.html"
    if idx.is_file():
        return FileResponse(str(idx))
    raise HTTPException(status_code=404, detail="Frontend build not found")
