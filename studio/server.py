#!/usr/bin/env python3
"""FastAPI backend for the 2D Digital Human Video Pipeline Workbench (/api/video/*)."""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

import cv2
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.broll_manager import (
    _render_broll_preview_grid,
    load_broll_index,
    merge_vetted_fresh_into_index,
    vision_ingest_asset,
)
from pipeline.v4.common import (
    init_or_load_state,
    load_profile,
    set_step_status,
    utc_now_iso,
    validate_script_dict,
)
from pipeline.v4.import_md_batch import parse_markdown_scripts

RUNS_ROOT = REPO_ROOT / "runs"
STUDIO_BATCH_DIR = RUNS_ROOT / "studio"
THUMB_CACHE_DIR = pathlib.Path("/Users/eason/dsh_cache/pipeline/broll/.studio_thumbs")
TRANSCRIPT_SEARCH_ROOTS = [
    pathlib.Path("/Users/eason/Documents/文稿 - Eason的MacBook Air/剪直播切片/workspaces"),
    pathlib.Path("/Users/eason/Documents/数字人口播探索"),
]
EXAMPLES_PATH = REPO_ROOT / "configs/script_examples.json"

app = FastAPI(title="Digital Human 2D Pipeline Studio", version="4.1")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Active async subprocess jobs indexed by job_key (run_id or global key like "__mine__")
JOBS_LOCK = threading.Lock()
JOBS: dict[str, dict[str, Any]] = {}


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
    if not re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fff]+", run_id):
        raise HTTPException(status_code=400, detail="Invalid run_id")
    parts = run_id.split("__")
    candidate = (RUNS_ROOT / pathlib.Path(*parts)).resolve()
    if not str(candidate).startswith(str(RUNS_ROOT.resolve())):
        raise HTTPException(status_code=400, detail="Invalid path")
    if not candidate.is_dir():
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
    return candidate


def _discover_run_dirs() -> list[pathlib.Path]:
    if not RUNS_ROOT.is_dir():
        return []
    found: list[pathlib.Path] = []
    for p in RUNS_ROOT.rglob("state.json"):
        if p.parent.name.startswith("_"):
            continue
        found.append(p.parent)
    seen = {d.resolve() for d in found}
    for name in ("script.json", "topic.json"):
        for p in RUNS_ROOT.rglob(name):
            d = p.parent.resolve()
            if d not in seen and not d.name.startswith("_"):
                found.append(d)
                seen.add(d)
    # Include Phase 0 isolated copy (has real v1 & v2 videos for UI comparison)
    p0_copy = (RUNS_ROOT / "_phase0_exp/t05_copy").resolve()
    if p0_copy.is_dir() and p0_copy not in seen:
        found.append(p0_copy)
    found.sort(key=lambda d: d.stat().st_mtime, reverse=True)
    return found


def _get_job_snapshot(job_key: str) -> dict[str, Any] | None:
    with JOBS_LOCK:
        j = JOBS.get(job_key)
        if not j:
            return None
        return {
            "job_key": job_key,
            "action": j["action"],
            "status": j["status"],
            "started_at": j["started_at"],
            "finished_at": j["finished_at"],
            "exit_code": j["exit_code"],
            "logs": j["logs"][-120:],
        }


def _launch_cli_job(job_key: str, action: str, cmd: list[str]) -> dict[str, Any]:
    with JOBS_LOCK:
        cur = JOBS.get(job_key)
        if cur and cur["status"] == "running":
            raise HTTPException(status_code=409, detail=f"任务正在运行中: {cur['action']}")
        job = {
            "action": action,
            "status": "running",
            "started_at": utc_now_iso(),
            "finished_at": None,
            "exit_code": None,
            "logs": [f"$ {' '.join(cmd)}"],
        }
        JOBS[job_key] = job

    def _worker() -> None:
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env.pop("ALL_PROXY", None)
        env.pop("all_proxy", None)
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(REPO_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                with JOBS_LOCK:
                    job["logs"].append(line.rstrip("\n"))
                    if len(job["logs"]) > 400:
                        job["logs"] = job["logs"][-300:]
            rc = proc.wait()
            with JOBS_LOCK:
                job["exit_code"] = rc
                job["status"] = "done" if rc == 0 else "failed"
                job["finished_at"] = utc_now_iso()
        except Exception as e:
            with JOBS_LOCK:
                job["logs"].append(f"[ERROR] {e}")
                job["exit_code"] = -1
                job["status"] = "failed"
                job["finished_at"] = utc_now_iso()

    threading.Thread(target=_worker, daemon=True).start()
    return _get_job_snapshot(job_key) or {}


DEFAULT_ZB7_TRANSCRIPT = pathlib.Path(
    "/Users/eason/Documents/文稿 - Eason的MacBook Air/剪直播切片/workspaces/baoyan/01_transcription/主播版7/normalized.txt"
)
KNOWN_LINE_RANGES: dict[str, list[list[int]]] = {
    "t05_ai_transfer": [[110, 130], [1705, 1770], [2040, 2075], [3260, 3295]],
    "t05_copy": [[110, 130], [1705, 1770], [2040, 2075], [3260, 3295]],
    "deepseek_benchmark_t05_ai_transfer": [[110, 130], [1705, 1770], [2040, 2075], [3260, 3295]],
    "deepseek_benchmark_t04": [[1230, 1335], [2080, 2105], [2425, 2460]],
    "deepseek_benchmark_t04_v2": [[1230, 1335], [2080, 2105], [2425, 2460]],
    "deepseek_benchmark_t06_internship_trap": [[995, 1025], [1915, 1995]],
    "deepseek_benchmark_t07_parents_top985": [[2625, 2725]],
}


def _load_source_quotes(run_dir: pathlib.Path, topic: dict[str, Any]) -> dict[str, Any]:
    tpath = pathlib.Path(topic["transcript"]) if topic.get("transcript") else DEFAULT_ZB7_TRANSCRIPT
    ranges = topic.get("line_ranges") or KNOWN_LINE_RANGES.get(run_dir.name) or []
    live_name = tpath.parent.name if tpath.is_file() else "主播版7"
    excerpts: list[dict[str, Any]] = []
    if tpath.is_file() and ranges:
        all_lines = tpath.read_text(encoding="utf-8", errors="ignore").splitlines()
        for pair in ranges[:4]:
            if len(pair) != 2:
                continue
            a, b = max(1, int(pair[0])), min(len(all_lines), int(pair[1]))
            snippet = " ".join(ln.strip() for ln in all_lines[a - 1 : b] if ln.strip())
            if snippet:
                excerpts.append({"line_start": a, "line_end": b, "text": snippet[:420]})
    return {"live_name": live_name, "line_ranges": ranges, "excerpts": excerpts}


def _detect_video_versions(run_dir: pathlib.Path) -> list[dict[str, Any]]:
    versions: list[dict[str, Any]] = []
    for fname, label in (("final_v1.mp4", "v1"), ("final_v2.mp4", "v2")):
        p = run_dir / fname
        if p.is_file():
            versions.append({"version": label, "file": fname, "size_mb": round(p.stat().st_size / (1024 * 1024), 2)})
    if not versions and (run_dir / "final.mp4").is_file():
        p = run_dir / "final.mp4"
        versions.append({"version": "v1", "file": "final.mp4", "size_mb": round(p.stat().st_size / (1024 * 1024), 2)})
    return versions


def _build_run_summary(run_dir: pathlib.Path) -> dict[str, Any]:
    run_id = _encode_run_id(run_dir)
    state = _read_json(run_dir / "state.json") or init_or_load_state(run_dir)
    topic = _read_json(run_dir / "topic.json") or {}
    script = _read_json(run_dir / "script.json")
    audio_qa = _read_json(run_dir / "audio_qa.json")
    voice_meta = _read_json(run_dir / "voice_meta.json")
    broll = _read_json(run_dir / "broll_plan.json")
    rh = _read_json(run_dir / "rh_summary.json")
    verify = _read_json(run_dir / "verify_result.json")
    job = _get_job_snapshot(run_id)

    title_obj = (script or {}).get("title_recommended") or {}
    title_l1 = title_obj.get("line1") or topic.get("title_line1") or run_dir.name
    title_l2 = title_obj.get("line2") or topic.get("title_line2") or ""

    steps = state.get("steps") or {}
    active_action = job["action"] if (job and job["status"] == "running") else None

    def _node_status(step_key: str, running_actions: set[str], fallback_done: bool) -> str:
        if active_action in running_actions:
            return "running"
        st = (steps.get(step_key) or {}).get("status")
        if st and st != "pending":
            return st
        return "done" if fallback_done else "pending"

    spoken_chars = len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z]", (script or {}).get("tts_text_full", ""))) if script else 0
    dur_s = round(float((voice_meta or {}).get("total_duration", 0.0)), 1) if voice_meta else 0.0
    rms_db = ((audio_qa or {}).get("voice_metrics") or {}).get("rms_db")
    audio_warns = len((audio_qa or {}).get("warnings") or [])
    versions = _detect_video_versions(run_dir)
    has_video = len(versions) > 0

    # Derive business lifecycle status for Phase 1 UI (legacy tasks explicitly marked archived)
    is_archived = not bool(state.get("review_status"))
    review_status = state.get("review_status")
    if not review_status:
        if active_action:
            review_status = "producing"
        elif state.get("overall_status") == "failed":
            review_status = "failed"
        elif has_video:
            review_status = "video_pending"
        else:
            review_status = "script_pending"

    nodes = {
        "topic": {
            "status": "done" if (topic or script) else "pending",
            "metric": f"{len(topic.get('line_ranges') or [])}段原话" if topic.get("line_ranges") else ("已导入" if script else "未填"),
        },
        "script": {
            "status": _node_status("script", {"generate_script"}, bool(script)),
            "metric": f"{spoken_chars}字" if spoken_chars else "—",
        },
        "audio": {
            "status": _node_status("audio", {"run_audio", "reroll_para"}, bool(voice_meta and audio_qa)),
            "metric": (f"{dur_s}s · {rms_db}dB" if dur_s else "—"),
            "warn_count": audio_warns,
        },
        "broll": {
            "status": _node_status("broll", {"run_broll"}, bool(broll)),
            "metric": f"{broll.get('video_shots',0)}视频+{broll.get('photo_shots',0)}图" if broll else "—",
        },
        "lipsync": {
            "status": _node_status("lipsync", {"run_lipsync", "patch_para"}, (run_dir / "avatar_synced.mp4").is_file()),
            "metric": f"¥{float((rh or {}).get('total_consumeMoney', 0)):.2f}" if rh else ("已同步" if (run_dir / "avatar_synced.mp4").is_file() else "—"),
        },
        "render": {
            "status": _node_status("render", {"run_render", "patch_para"}, has_video),
            "metric": f"{verify.get('final_size_mb')}MB" if verify else ("已出片" if has_video else "—"),
        },
    }

    return {
        "run_id": run_id,
        "name": run_dir.name,
        "batch": run_dir.parent.name if run_dir.parent != RUNS_ROOT else "root",
        "live_name": "主播版7",
        "is_archived": is_archived,
        "review_status": review_status,
        "spoken_chars": spoken_chars,
        "duration_sec": dur_s,
        "versions": versions,
        "has_cover": has_video,
        "cover_url": f"/api/video/runs/{run_id}/cover" if has_video else None,
        "title_line1": title_l1,
        "title_line2": title_l2,
        "overall_status": "running" if active_action else state.get("overall_status", "pending"),
        "cost_total": float((state.get("cost_cny") or {}).get("total", 0.0)),
        "updated_at": state.get("updated_at"),
        "nodes": nodes,
        "active_job": job if (job and job["status"] == "running") else None,
    }


@app.get("/api/video/health")
def health() -> dict[str, Any]:
    return {"ok": True, "repo": str(REPO_ROOT), "time": utc_now_iso()}


@app.get("/api/video/runs")
def list_runs() -> dict[str, Any]:
    runs = [_build_run_summary(d) for d in _discover_run_dirs()]
    return {"runs": runs}


@app.get("/api/video/runs/{run_id}")
def get_run_detail(run_id: str) -> dict[str, Any]:
    run_dir = _resolve_run_dir(run_id)
    summary = _build_run_summary(run_dir)
    topic = _read_json(run_dir / "topic.json") or {}
    return {
        **summary,
        "run_dir": str(run_dir),
        "state": _read_json(run_dir / "state.json"),
        "topic": topic,
        "source_quotes": _load_source_quotes(run_dir, topic),
        "script": _read_json(run_dir / "script.json"),
        "voice_meta": _read_json(run_dir / "voice_meta.json"),
        "audio_qa": _read_json(run_dir / "audio_qa.json"),
        "subtitles_aligned": _read_json(run_dir / "subtitles_aligned.json"),
        "broll_plan": _read_json(run_dir / "broll_plan.json"),
        "rh_summary": _read_json(run_dir / "rh_summary.json"),
        "verify_result": _read_json(run_dir / "verify_result.json"),
        "job": _get_job_snapshot(run_id),
        "files": {
            "voice_wav": (run_dir / "voice.wav").is_file(),
            "broll_preview": (run_dir / "broll_preview.jpg").is_file(),
            "contact_jpg": (run_dir / "contact.jpg").is_file(),
            "final_mp4": (run_dir / "final.mp4").is_file(),
        },
    }


@app.get("/api/video/runs/{run_id}/cover")
def serve_run_cover(run_id: str) -> FileResponse:
    run_dir = _resolve_run_dir(run_id)
    video = run_dir / "final_v2.mp4" if (run_dir / "final_v2.mp4").is_file() else (run_dir / "final.mp4")
    if not video.is_file():
        raise HTTPException(status_code=404, detail="Video not found")
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = THUMB_CACHE_DIR / f"cover_{run_id}.jpg"
    if not cached.is_file() or cached.stat().st_mtime < video.stat().st_mtime:
        cap = cv2.VideoCapture(str(video))
        cap.set(cv2.CAP_PROP_POS_FRAMES, 12)
        ok, img = cap.read()
        cap.release()
        if not ok or img is None:
            raise HTTPException(status_code=500, detail="Cover extraction failed")
        h, w = img.shape[:2]
        tw = 270
        th = max(1, int(round(h * tw / float(w))))
        cv2.imwrite(str(cached), cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA), [cv2.IMWRITE_JPEG_QUALITY, 86])
    return FileResponse(str(cached), media_type="image/jpeg")


@app.get("/api/video/phase0-samples")
def get_phase0_samples() -> dict[str, Any]:
    """Read-only Phase 0 real experiment samples for honest UI interaction preview (zero live API cost)."""
    p0_bc = _read_json(RUNS_ROOT / "_phase0_exp/exp_0b_0c_results.json") or {}
    p0_d = _read_json(RUNS_ROOT / "_phase0_exp/exp_0d_results.json") or {}
    return {
        "selection_sample": p0_d.get("exp_0b1_fixed"),
        "full_rewrite_sample": p0_bc.get("exp_0b2_full_rewrite"),
        "rework_intent_samples": p0_bc.get("exp_0c_rework_intent") or [],
    }


class CreateRunReq(BaseModel):
    topic_id: str | None = None
    title_line1: str
    title_line2: str = ""
    topic_brief: str = ""
    transcript: str = ""
    line_ranges: list[list[int]] = []


@app.post("/api/video/runs")
def create_run(req: CreateRunReq) -> dict[str, Any]:
    STUDIO_BATCH_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff]+", "_", (req.topic_id or req.title_line1)).strip("_")[:28] or f"t_{int(time.time())}"
    run_dir = STUDIO_BATCH_DIR / slug
    idx = 2
    while run_dir.exists():
        run_dir = STUDIO_BATCH_DIR / f"{slug}_{idx}"
        idx += 1
    run_dir.mkdir(parents=True, exist_ok=True)
    topic_obj = {
        "topic_id": run_dir.name,
        "title_line1": req.title_line1.strip(),
        "title_line2": req.title_line2.strip(),
        "topic_brief": req.topic_brief.strip() or f"{req.title_line1} {req.title_line2}".strip(),
        "transcript": req.transcript.strip(),
        "line_ranges": req.line_ranges,
        "created_at": utc_now_iso(),
    }
    (run_dir / "topic.json").write_text(json.dumps(topic_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    init_or_load_state(run_dir, topic_id=run_dir.name)
    return _build_run_summary(run_dir)


@app.post("/api/video/runs/import-batch-md")
def import_existing_md_batch() -> dict[str, Any]:
    md_path = REPO_ROOT / "batches/zb7_batch01/前三条口播稿审核.md"
    if not md_path.is_file():
        raise HTTPException(status_code=404, detail="Markdown batch file not found")
    profile = load_profile()
    items = parse_markdown_scripts(md_path)
    out_batch = RUNS_ROOT / "zb7_batch01"
    out_batch.mkdir(parents=True, exist_ok=True)
    imported = []
    for item in items:
        rd = out_batch / item["topic_id"]
        rd.mkdir(parents=True, exist_ok=True)
        if not (rd / "script.json").is_file():
            (rd / "script.json").write_text(json.dumps(item, ensure_ascii=False, indent=2), encoding="utf-8")
            init_or_load_state(rd, topic_id=item["topic_id"], profile_id=profile["account_id"])
            set_step_status(rd, "script", "done", summary={"title": item["title_recommended"]})
        imported.append(_build_run_summary(rd))
    return {"imported": imported}


@app.put("/api/video/runs/{run_id}/topic")
def update_topic(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    run_dir = _resolve_run_dir(run_id)
    cur = _read_json(run_dir / "topic.json") or {}
    cur.update(payload)
    (run_dir / "topic.json").write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "topic": cur}


@app.put("/api/video/runs/{run_id}/script")
def save_script(run_id: str, script: dict[str, Any]) -> dict[str, Any]:
    run_dir = _resolve_run_dir(run_id)
    profile = load_profile()
    script["tts_text_full"] = "".join(str(s.get("text", "")) for s in (script.get("segments") or []))
    errs = validate_script_dict(script, profile)
    if errs:
        raise HTTPException(status_code=422, detail="; ".join(errs))
    (run_dir / "script.json").write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    set_step_status(run_dir, "script", "done", summary={"title": script.get("title_recommended")})
    return {"ok": True, "summary": _build_run_summary(run_dir)}


class SwapBrollReq(BaseModel):
    asset_id: str
    motion: str | None = None


@app.put("/api/video/runs/{run_id}/broll/{shot_idx}")
def swap_broll_shot(run_id: str, shot_idx: int, req: SwapBrollReq) -> dict[str, Any]:
    run_dir = _resolve_run_dir(run_id)
    plan_path = run_dir / "broll_plan.json"
    if not plan_path.is_file():
        raise HTTPException(status_code=404, detail="broll_plan.json missing")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    details = plan.get("details") or []
    visuals = plan.get("visuals") or []
    if not (0 <= shot_idx < len(details)):
        raise HTTPException(status_code=400, detail="shot_idx out of range")

    profile = load_profile()
    items = load_broll_index(profile)
    asset = next((x for x in items if x.get("id") == req.asset_id), None)
    if not asset:
        raise HTTPException(status_code=404, detail=f"Asset not found: {req.asset_id}")

    motion = req.motion or ("none" if asset["type"] == "video" else "kenburns_in")
    visuals[shot_idx]["src"] = asset["file"]
    visuals[shot_idx]["motion"] = motion
    details[shot_idx]["asset_id"] = asset["id"]
    details[shot_idx]["asset_type"] = asset["type"]
    details[shot_idx]["src"] = asset["file"]
    details[shot_idx]["motion"] = motion
    details[shot_idx]["tags"] = asset.get("tags") or []
    details[shot_idx]["description"] = asset.get("description", "")

    plan["video_shots"] = sum(1 for d in details if d["asset_type"] == "video")
    plan["photo_shots"] = len(details) - plan["video_shots"]
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    _render_broll_preview_grid(details, run_dir / "broll_preview.jpg")
    set_step_status(
        run_dir,
        "broll",
        "done",
        summary={
            "total_shots": len(details),
            "video_shots": plan["video_shots"],
            "photo_shots": plan["photo_shots"],
            "preview_jpg": str(run_dir / "broll_preview.jpg"),
        },
    )
    return {"ok": True, "broll_plan": plan}


class ActionReq(BaseModel):
    force: bool = True
    reroll_para: int | None = None
    lock_downstream: bool = False
    patch_para: int | None = None
    patch_seg: str | None = None
    rotation_idx: int | None = None


@app.post("/api/video/runs/{run_id}/actions/{action}")
def run_action(run_id: str, action: str, req: ActionReq | None = None) -> dict[str, Any]:
    req = req or ActionReq()
    run_dir = _resolve_run_dir(run_id)
    py = sys.executable

    if action == "copy_clipboard":
        final_mp4 = run_dir / "final.mp4"
        if not final_mp4.is_file():
            raise HTTPException(status_code=404, detail="final.mp4 not found")
        verify = _read_json(run_dir / "verify_result.json") or {}
        target = pathlib.Path(verify.get("exported_path") or final_mp4)
        if not target.is_file():
            target = final_mp4
        subprocess.run(["osascript", "-e", f'set the clipboard to (POSIX file "{target}")'], check=False)
        return {"ok": True, "path": str(target)}

    if action == "reveal_finder":
        target = run_dir / "final.mp4" if (run_dir / "final.mp4").is_file() else run_dir
        subprocess.run(["open", "-R", str(target)], check=False)
        return {"ok": True, "path": str(target)}

    if action == "save_gold_example":
        script = _read_json(run_dir / "script.json")
        if not script:
            raise HTTPException(status_code=404, detail="script.json missing")
        data = _read_json(EXAMPLES_PATH) or {"examples": []}
        examples = data.setdefault("examples", [])
        ex_id = f"gold_{run_dir.name}"
        examples = [e for e in examples if e.get("example_id") != ex_id]
        examples.append({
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
        EXAMPLES_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "total_examples": len(examples)}

    if action == "generate_script":
        topic = _read_json(run_dir / "topic.json") or {}
        brief = topic.get("topic_brief") or f"{topic.get('title_line1','')} {topic.get('title_line2','')}".strip()
        transcript = topic.get("transcript") or ""
        ranges = topic.get("line_ranges") or []
        if not brief:
            raise HTTPException(status_code=400, detail="请先填写选题摘要")
        cmd = [py, "-m", "pipeline.v4.step_script_gen", "write-script", "--model", "deepseek-flash", "--out-run-dir", str(run_dir), "--topic-brief", brief]
        if transcript and ranges and pathlib.Path(transcript).is_file():
            cmd += ["--transcript", transcript, "--line-ranges", json.dumps(ranges)]
        else:
            ev_file = run_dir / "_manual_evidence.txt"
            ev_file.write_text(topic.get("evidence_text") or brief, encoding="utf-8")
            cmd += ["--evidence-file", str(ev_file)]
        return _launch_cli_job(run_id, "generate_script", cmd)

    if action == "run_audio":
        cmd = [py, "-m", "pipeline.v4.step_audio", "--run-dir", str(run_dir)]
        if req.reroll_para is not None:
            cmd += ["--reroll-para", str(req.reroll_para)]
            if req.lock_downstream:
                cmd.append("--lock-downstream")
        elif req.force:
            cmd.append("--force")
        return _launch_cli_job(run_id, "reroll_para" if req.reroll_para else "run_audio", cmd)

    if action == "run_broll":
        cmd = [py, "-m", "pipeline.v4.broll_manager", "pick", "--run-dir", str(run_dir)]
        if req.force:
            cmd.append("--force")
        return _launch_cli_job(run_id, "run_broll", cmd)

    if action == "run_lipsync":
        cmd = [py, "-m", "pipeline.v4.step_lipsync", "--run-dir", str(run_dir)]
        if req.patch_seg:
            cmd += ["--patch-seg", req.patch_seg]
        elif req.force:
            cmd.append("--force")
        if req.rotation_idx is not None:
            cmd += ["--rotation-idx", str(req.rotation_idx)]
        return _launch_cli_job(run_id, "run_lipsync", cmd)

    if action == "patch_para":
        if req.patch_para is None:
            raise HTTPException(status_code=400, detail="patch_para required (1..5)")
        cmd = [py, "-m", "pipeline.v4.run_one", "--run-dir", str(run_dir), "--patch-para", str(req.patch_para), "--export-dir", str(pathlib.Path.home() / "Desktop")]
        return _launch_cli_job(run_id, "patch_para", cmd)

    if action == "run_render":
        cmd = [py, "-m", "pipeline.v4.step_render", "--run-dir", str(run_dir), "--export-dir", str(pathlib.Path.home() / "Desktop")]
        if req.force:
            cmd.append("--force")
        return _launch_cli_job(run_id, "run_render", cmd)

    raise HTTPException(status_code=400, detail=f"Unknown action: {action}")


@app.get("/api/video/runs/{run_id}/media/{rel_path:path}")
def serve_run_media(run_id: str, rel_path: str) -> FileResponse:
    run_dir = _resolve_run_dir(run_id)
    target = (run_dir / rel_path).resolve()
    if not str(target).startswith(str(run_dir.resolve())) or not target.is_file():
        raise HTTPException(status_code=404, detail="Media not found")
    return FileResponse(str(target))


# ---------------------------------------------------------------------------
# Reusable B-roll Library & Vision Ingest
# ---------------------------------------------------------------------------

@app.get("/api/video/broll")
def list_broll(kind: str = "all", q: str = "") -> dict[str, Any]:
    profile = load_profile()
    merge_vetted_fresh_into_index(profile)
    items = load_broll_index(profile)
    out = []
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
        out.append({
            "id": x["id"],
            "type": x["type"],
            "tags": x.get("tags") or [],
            "school": x.get("school", ""),
            "description": x.get("description", ""),
            "duration_sec": x.get("duration_sec"),
            "resolution": x.get("resolution"),
            "thumb_url": f"/api/video/broll/{x['id']}/thumb",
        })
    return {"total": len(out), "items": out}


@app.get("/api/video/broll/{asset_id}/thumb")
def broll_thumb(asset_id: str) -> FileResponse:
    profile = load_profile()
    items = load_broll_index(profile)
    asset = next((x for x in items if x.get("id") == asset_id), None)
    if not asset or not pathlib.Path(asset["file"]).is_file():
        raise HTTPException(status_code=404, detail="Asset not found")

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
            raise HTTPException(status_code=500, detail="Thumb generation failed")
        h, w = img.shape[:2]
        tw = 320
        th = max(1, int(round(h * tw / float(w))))
        thumb = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)
        cv2.imwrite(str(cached), thumb, [cv2.IMWRITE_JPEG_QUALITY, 82])
    return FileResponse(str(cached), media_type="image/jpeg")


@app.post("/api/video/broll/vision-ingest")
async def upload_and_vision_ingest(file: UploadFile = File(...)) -> dict[str, Any]:
    profile = load_profile()
    suffix = pathlib.Path(file.filename or "clip.mp4").suffix or ".mp4"
    with tempfile.TemporaryDirectory(prefix="studio_upload_") as td:
        tmp = pathlib.Path(td) / f"upload{suffix}"
        with tmp.open("wb") as f:
            shutil.copyfileobj(file.file, f)
        res = vision_ingest_asset(tmp, profile, dry_run=False, source_name="StudioUpload")
    return res


# ---------------------------------------------------------------------------
# Livestream Transcripts & Topic Miner
# ---------------------------------------------------------------------------

@app.get("/api/video/transcripts")
def list_transcripts() -> dict[str, Any]:
    files = []
    for root in TRANSCRIPT_SEARCH_ROOTS:
        if not root.is_dir():
            continue
        for p in root.rglob("normalized.txt"):
            files.append({
                "path": str(p),
                "label": f"{p.parent.name} ({len(p.read_text(encoding='utf-8', errors='ignore').splitlines())}行)",
            })
    mined_path = RUNS_ROOT / "_mined_topics/topics.json"
    return {
        "transcripts": files,
        "mined": _read_json(mined_path),
        "mine_job": _get_job_snapshot("__mine__"),
    }


class MineReq(BaseModel):
    transcript: str
    num_topics: int = 8


@app.post("/api/video/topics/mine")
def trigger_mine_topics(req: MineReq) -> dict[str, Any]:
    tp = pathlib.Path(req.transcript)
    if not tp.is_file():
        raise HTTPException(status_code=404, detail="Transcript file not found")
    out_dir = RUNS_ROOT / "_mined_topics"
    cmd = [
        sys.executable, "-m", "pipeline.v4.step_script_gen", "mine-topics",
        "--transcript", str(tp),
        "--out-dir", str(out_dir),
        "--num-topics", str(req.num_topics),
    ]
    return _launch_cli_job("__mine__", "mine_topics", cmd)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8790)
