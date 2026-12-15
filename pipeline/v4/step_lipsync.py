#!/usr/bin/env python3
"""Step 5 (Phase B-1): Dynamic per-anchor avatar base slicing + Sparse RunningHub LatentSync 1.6 + single-seg patch."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import wave
from typing import Any

import cv2
import httpx
import numpy as np

from .common import (
    atomic_write_json,
    clear_proxy_env,
    compute_file_sha256,
    load_profile,
    set_step_status,
    utc_now_iso,
)
from .runtime_paths import require_provider_key, sanitize_secret_text
from .script_structure import resolve_script_structure

SAMPLE_RATE = 44100


def rh_post(
    path: str,
    body: dict[str, Any],
    timeout: int = 60,
    retries: int = 5,
    retry_on_transport_error: bool = True,
) -> dict[str, Any]:
    clear_proxy_env()
    sec = [str(body.get("apikey") or body.get("apiKey") or "")]
    last_err = None
    max_attempts = max(1, int(retries))
    for attempt in range(1, max_attempts + 1):
        try:
            req = urllib.request.Request(
                "https://www.runninghub.cn" + path,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = sanitize_secret_text(f"HTTP {e.code}: {e.reason}", sec)
            # Only retry explicit 429/5xx; never blind-retry 4xx or paid submit on unknown errors
            if e.code in (429, 500, 502, 503, 504) and attempt < max_attempts:
                time.sleep(min(25, 3 * attempt))
                continue
            raise RuntimeError(f"rh_post {path} failed: {last_err}") from None
        except Exception as e:
            last_err = sanitize_secret_text(str(e), sec)
            if not retry_on_transport_error or attempt >= max_attempts:
                raise RuntimeError(f"rh_post {path} failed (no-retry guard): {last_err}") from None
            time.sleep(min(25, 3 * attempt))
    raise RuntimeError(f"rh_post {path} failed: {last_err}")


def rh_upload(api_key: str, file_path: pathlib.Path, file_type: str, retries: int = 5) -> str:
    """Upload media to RunningHub via Python httpx multipart (NEVER passes apiKey on subprocess CLI argv!)."""
    clear_proxy_env()
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            for ft in (file_type, "input"):
                with file_path.open("rb") as fh:
                    resp = httpx.post(
                        "https://www.runninghub.cn/task/openapi/upload",
                        data={"apiKey": api_key, "fileType": ft},
                        files={"file": (file_path.name, fh)},
                        timeout=240.0,
                        trust_env=False,
                    )
                res = resp.json()
                if res.get("code") == 0 and res.get("data", {}).get("fileName"):
                    return res["data"]["fileName"]
        except Exception as e:
            last_err = sanitize_secret_text(str(e), [api_key])
        time.sleep(min(25, 3 * attempt))
    raise RuntimeError(f"rh_upload failed for {file_path.name}: {last_err}")


def _probe_video_duration(path: pathlib.Path) -> float:
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ],
            text=True,
        ).strip()
        return max(0.0, float(out or 0.0))
    except Exception:
        cap = cv2.VideoCapture(str(path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        nf = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
        cap.release()
        return max(0.0, nf / float(fps))


def resolve_avatar_base_pool(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Return available clean avatar base segments with verified durations for arbitrary-length videos."""
    base_dir = pathlib.Path(profile["paths"]["avatar_base_dir"])
    pool: list[dict[str, Any]] = []
    seen_files: set[str] = set()

    for entry in (profile.get("avatar_base_pool") or []):
        fname = str(entry.get("file") or "").strip()
        if not fname:
            continue
        src = base_dir / fname
        if not src.is_file():
            continue
        actual_dur = _probe_video_duration(src)
        start = max(0.0, float(entry.get("start", 1.0)))
        avail = max(0.0, actual_dur - start - 0.3)
        dur = min(float(entry.get("dur", avail)), avail)
        if dur >= 3.0:
            pool.append({"file": fname, "path": str(src), "start": round(start, 3), "dur": round(dur, 3)})
            seen_files.add(fname)

    if not pool:
        for rot in (profile.get("avatar_rotation_pairs") or []):
            for clip in (rot.get("clips") or []):
                fname = str(clip.get("file") or "").strip()
                if not fname or fname in seen_files:
                    continue
                src = base_dir / fname
                if not src.is_file():
                    continue
                actual_dur = _probe_video_duration(src)
                start = max(0.0, float(clip.get("start", 1.0)))
                avail = max(0.0, actual_dur - start - 0.3)
                dur = min(float(clip.get("dur", avail)), avail)
                if dur >= 3.0:
                    pool.append({"file": fname, "path": str(src), "start": round(start, 3), "dur": round(dur, 3)})
                    seen_files.add(fname)

    if not pool and base_dir.is_dir():
        for src in sorted(base_dir.glob("*.mp4")):
            actual_dur = _probe_video_duration(src)
            start = 1.0 if actual_dur > 5.0 else 0.0
            dur = max(0.0, actual_dur - start - 0.2)
            if dur >= 3.0:
                pool.append({"file": src.name, "path": str(src), "start": round(start, 3), "dur": round(dur, 3)})

    if not pool:
        raise FileNotFoundError(f"No valid avatar base clips found in {base_dir}")
    return pool


def plan_anchor_base_slices(
    run_key: str,
    profile: dict[str, Any],
    anchor_durations: list[tuple[str, float]],
    rotation_idx: int | None = None,
) -> list[dict[str, Any]]:
    """Assign non-overlapping clean avatar base slices for each speaking anchor (zero repeat across up to ~5 min avatar)."""
    pool = resolve_avatar_base_pool(profile)
    n_pool = len(pool)
    if rotation_idx is None:
        h = int(hashlib.md5(run_key.encode("utf-8")).hexdigest()[:8], 16)
        start_idx = h % n_pool
    else:
        start_idx = int(rotation_idx) % n_pool

    # Maintain independent read cursor per base clip; alternate clips across consecutive anchors for natural variety
    cursors = [0.0 for _ in pool]
    round_no = [0 for _ in pool]
    assignments: list[dict[str, Any]] = []

    for a_idx, (sid, need_dur) in enumerate(anchor_durations):
        need = max(0.5, float(need_dur) + 0.25)
        chosen_i: int | None = None
        # Prefer rotating clip index so consecutive anchors switch angles/gestures cleanly
        for step in range(n_pool):
            cand_i = (start_idx + a_idx + step) % n_pool
            rem = pool[cand_i]["dur"] - cursors[cand_i]
            if rem >= need:
                chosen_i = cand_i
                break
        if chosen_i is None:
            # Wrap around the clip with the longest total duration (apply subtle offset + zoom shift on wrap)
            best_i = max(range(n_pool), key=lambda i: pool[i]["dur"])
            chosen_i = best_i
            round_no[chosen_i] += 1
            cursors[chosen_i] = min(2.0 * (round_no[chosen_i] % 3), max(0.0, pool[chosen_i]["dur"] - need))

        clip = pool[chosen_i]
        src_start = clip["start"] + cursors[chosen_i]
        cursors[chosen_i] += need + 0.5  # leave small margin before next slice from same file

        # Subtle framing variation (1.00x / 1.07x) for medium/long videos with >= 7 anchors
        zoom = 1.07 if (len(anchor_durations) >= 7 and a_idx > 0 and (a_idx % 3 == 2)) else 1.0
        assignments.append({
            "seg_id": sid,
            "base_file": clip["file"],
            "base_path": clip["path"],
            "base_start": round(src_start, 3),
            "slice_dur": round(float(need_dur), 3),
            "zoom": zoom,
            "wrap_round": round_no[chosen_i],
        })
    return assignments


def _extract_anchor_video_clip(
    src_path: str | pathlib.Path,
    start_sec: float,
    num_frames: int,
    fps: int,
    out_mp4: pathlib.Path,
    width: int = 1088,
    height: int = 1920,
) -> None:
    """Fast exact-frame extraction of a single anchor clip via FFmpeg (avoids decoding full-length base video)."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    dur_sec = max(0.2, num_frames / float(fps) + 0.12)
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-ss", f"{start_sec:.3f}",
        "-i", str(src_path),
        "-t", f"{dur_sec:.3f}",
        "-vf", f"fps={fps},scale={width}:{height}:flags=bicubic,setsar=1,format=yuv420p",
        "-frames:v", str(num_frames),
        "-an",
        "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL)


def build_rotated_avatar_base(
    run_dir: pathlib.Path,
    profile: dict[str, Any],
    rotation_idx: int | None = None,
    force: bool = False,
) -> pathlib.Path:
    """Build an arbitrary-length rotated avatar_base.mp4 (backward-compatible helper for preview/legacy callers)."""
    out_base = run_dir / "avatar_base.mp4"
    voice_meta = json.loads((run_dir / "voice_meta.json").read_text(encoding="utf-8"))
    need_dur = float(voice_meta["total_duration"]) + 1.5
    if not force and out_base.is_file() and out_base.stat().st_size > 1_000_000:
        if _probe_video_duration(out_base) >= need_dur - 0.5:
            return out_base

    fps = int(profile["structure"]["fps"])
    pool = resolve_avatar_base_pool(profile)
    if rotation_idx is None:
        h = int(hashlib.md5(run_dir.name.encode("utf-8")).hexdigest()[:8], 16)
        start_idx = h % len(pool)
    else:
        start_idx = int(rotation_idx) % len(pool)

    # Chain pool clips until accumulated duration covers need_dur (works for 75s, 3min, 6min+)
    selected_clips: list[dict[str, Any]] = []
    acc = 0.0
    idx = 0
    while acc < need_dur:
        clip = pool[(start_idx + idx) % len(pool)]
        take = min(clip["dur"], max(4.0, need_dur - acc + 0.5))
        selected_clips.append({"path": clip["path"], "start": clip["start"], "dur": take})
        acc += take
        idx += 1
        if idx > 40:
            break

    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error"]
    filter_parts = []
    concat_inputs = []
    for i, clip in enumerate(selected_clips):
        cmd += ["-ss", f"{clip['start']:.3f}", "-t", f"{clip['dur']:.3f}", "-i", str(clip["path"])]
        filter_parts.append(f"[{i}:v]fps={fps},scale=1088:1920:flags=bicubic,setsar=1,format=yuv420p[v{i}]")
        concat_inputs.append(f"[v{i}]")

    n = len(selected_clips)
    fc = ";".join(filter_parts) + ";" + "".join(concat_inputs) + f"concat=n={n}:v=1:a=0[vout]"
    cmd += [
        "-filter_complex", fc,
        "-map", "[vout]", "-t", f"{need_dur:.3f}", "-an",
        "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
        str(out_base),
    ]
    subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL)
    print(f"[lipsync] Built dynamic avatar_base.mp4 ({n} clips, {need_dur:.2f}s)", flush=True)
    return out_base


def build_preview_avatar_manifest(
    run_dir: pathlib.Path,
    profile: dict[str, Any],
    rotation_idx: int | None = None,
    force: bool = False,
) -> pathlib.Path:
    """Fast zero-cost preview manifest: extracts only anchor slices without RunningHub or full-length encoding."""
    run_dir = run_dir.resolve()
    manifest_path = run_dir / "avatar_preview_manifest.json"
    script = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
    subs_data = json.loads((run_dir / "subtitles_aligned.json").read_text(encoding="utf-8"))
    seg_timings = subs_data["seg_timings"]
    st = resolve_script_structure(script, profile)
    fps = int(profile["structure"]["fps"])
    pad_frames = int(profile["structure"].get("pad_frames", 8))

    avatar_segs = list(st["avatar_segs"])
    anchor_durs: list[tuple[str, float]] = []
    frame_spans: dict[str, tuple[int, int]] = {}
    for sid in avatar_segs:
        tm = seg_timings[sid]
        f0 = max(0, int(math.floor(float(tm["start"]) * fps)) - pad_frames)
        f1 = max(f0 + 2, int(math.ceil(float(tm["end"]) * fps)) + pad_frames)
        frame_spans[sid] = (f0, f1)
        anchor_durs.append((sid, (f1 - f0) / float(fps)))

    plan = plan_anchor_base_slices(run_dir.name, profile, anchor_durs, rotation_idx=rotation_idx)
    preview_dir = run_dir / "avatar_preview_chunks"
    preview_dir.mkdir(parents=True, exist_ok=True)
    chunks_meta: list[dict[str, Any]] = []
    for item in plan:
        sid = item["seg_id"]
        f0, f1 = frame_spans[sid]
        nf = f1 - f0
        out_mp4 = preview_dir / f"preview_{sid}.mp4"
        if force or not (out_mp4.is_file() and out_mp4.stat().st_size > 10000):
            _extract_anchor_video_clip(item["base_path"], item["base_start"], nf, fps, out_mp4)
        chunks_meta.append({
            "seg_id": sid,
            "f0": f0,
            "f1": f1,
            "start_sec": round(f0 / float(fps), 4),
            "end_sec": round(f1 / float(fps), 4),
            "nf": nf,
            "dur": round(nf / float(fps), 4),
            "zoom": item["zoom"],
            "base_file": item["base_file"],
            "base_start": item["base_start"],
            "src_mp4": str(out_mp4),
        })
    doc = {
        "schema_version": "v5.0_chunks",
        "mode": "preview",
        "fps": fps,
        "chunks": chunks_meta,
    }
    atomic_write_json(manifest_path, doc)
    return manifest_path


def _load_rh_ledger(ledger_path: pathlib.Path) -> dict[str, Any]:
    if not ledger_path.is_file():
        return {"tasks": {}}
    try:
        return json.loads(ledger_path.read_text(encoding="utf-8"))
    except Exception:
        return {"tasks": {}}


def _infer_rh_backend(webapp_id: str, backend: str | None = None) -> str:
    if backend and str(backend).strip():
        return str(backend).strip().lower()
    if str(webapp_id) == "2098374521102360577":
        return "heygem"
    if str(webapp_id) == "2121156434812555266":
        return "heygem_alt"
    return "latentsync"


def _build_rh_nodes(backend: str, vid_name: str, aud_name: str, dur: float) -> list[dict[str, str]]:
    if backend == "heygem":
        return [
            {"nodeId": "1", "fieldName": "file", "fieldValue": vid_name},
            {"nodeId": "2", "fieldName": "audio", "fieldValue": aud_name},
        ]
    if backend == "heygem_alt":
        return [
            {"nodeId": "6", "fieldName": "file", "fieldValue": vid_name},
            {"nodeId": "5", "fieldName": "audio", "fieldValue": aud_name},
        ]
    read_dur = math.ceil(dur) + 1
    return [
        {"nodeId": "40", "fieldName": "video", "fieldValue": vid_name},
        {"nodeId": "71", "fieldName": "int", "fieldValue": str(read_dur)},
        {"nodeId": "83", "fieldName": "value", "fieldValue": "1"},
        {"nodeId": "79", "fieldName": "audio", "fieldValue": aud_name},
    ]


def _is_fatal_backend_error(err_obj: Any) -> bool:
    txt = str(err_obj or "")
    return any(
        tok in txt
        for tok in ("ModuleNotFoundError", "ImportError", "No module named", "WEBAPP_NOT_FOUND", "Invalid webappId")
    )


def _submit_and_download_chunks(
    api_key: str,
    webapp_id: str,
    max_concurrent: int,
    chunks: list[dict[str, Any]],
    ledger_path: pathlib.Path | None = None,
    max_chunk_retries: int = 2,
    progress_cb: Any | None = None,
    backend: str | None = None,
    fallback_backends: list[dict[str, Any]] | None = None,
) -> float:
    ledger = _load_rh_ledger(ledger_path) if ledger_path else {"tasks": {}}
    tasks_map: dict[str, Any] = ledger.setdefault("tasks", {})

    def _save_ledger() -> None:
        if ledger_path:
            atomic_write_json(ledger_path, ledger)

    backend_chain: list[tuple[str, str]] = [(_infer_rh_backend(webapp_id, backend), str(webapp_id))]
    for fb in fallback_backends or []:
        fb_wid = str(fb.get("webapp_id") or "").strip()
        if fb_wid and all(w != fb_wid for _, w in backend_chain):
            backend_chain.append((_infer_rh_backend(fb_wid, fb.get("backend")), fb_wid))

    total_chunks = len(chunks)
    done_count = 0
    failed_errors: list[str] = []

    for b_idx, (cur_backend, cur_wid) in enumerate(backend_chain):
        pending: list[dict[str, Any]] = []
        active: list[dict[str, Any]] = []
        backend_aborted = False

        for c in chunks:
            if c.get("_done"):
                continue
            out_p = pathlib.Path(c["out_mp4"])
            in_mp4_p = pathlib.Path(c["in_mp4"])
            in_wav_p = pathlib.Path(c["in_wav"])
            if out_p.is_file() and out_p.stat().st_size > 10000:
                prev = None
                if in_mp4_p.is_file() and in_wav_p.is_file():
                    legacy_fp = f"{compute_file_sha256(in_mp4_p)}_{compute_file_sha256(in_wav_p)}"
                    fp = f"{cur_wid}_{legacy_fp}"
                    c["input_fp"] = fp
                    prev = tasks_map.get(fp) or tasks_map.get(legacy_fp)
                if prev is None:
                    # Fallback lookup by seg_id when temp rh_chunks were cleaned after prior run
                    for tv in reversed(list(tasks_map.values())):
                        if isinstance(tv, dict) and tv.get("seg_id") == c["seg_id"]:
                            prev = tv
                            break
                if prev and prev.get("consumeMoney") is not None:
                    c["consumeMoney"] = float(prev.get("consumeMoney") or 0.0)
                    c["taskId"] = prev.get("taskId")
                c["_done"] = True
                done_count += 1
                continue
            legacy_fp = f"{compute_file_sha256(in_mp4_p)}_{compute_file_sha256(in_wav_p)}"
            fp = f"{cur_wid}_{legacy_fp}"
            c["input_fp"] = fp
            prev = tasks_map.get(fp) or tasks_map.get(legacy_fp)
            c["retries_left"] = max_chunk_retries
            if prev and prev.get("taskId") and prev.get("status") not in ("FAILED", "ERROR"):
                st = rh_post("/task/openapi/status", {"apiKey": api_key, "taskId": prev["taskId"]})
                state = st.get("data")
                if state in ("RUNNING", "QUEUED", "CREATE", "INIT", "SUCCESS"):
                    c["taskId"] = prev["taskId"]
                    active.append(c)
                    print(f"  [lipsync:{cur_backend}] Reconciled existing task {c['seg_id']} -> {c['taskId']} ({state})", flush=True)
                    continue
            if not c.get("vid_name"):
                c["vid_name"] = rh_upload(api_key, pathlib.Path(c["in_mp4"]), "video")
            if not c.get("aud_name"):
                c["aud_name"] = rh_upload(api_key, pathlib.Path(c["in_wav"]), "audio")
            pending.append(c)

        if b_idx == 0 and callable(progress_cb):
            progress_cb(done_count, total_chunks, None)

        if not pending and not active:
            break

        if b_idx > 0:
            print(f"  [lipsync] Failing over {len(pending)} remaining chunk(s) to {cur_backend} (webappId={cur_wid})...", flush=True)

        while pending or active:
            while pending and len(active) < max_concurrent and not backend_aborted:
                c = pending[0]
                nodes = _build_rh_nodes(cur_backend, c["vid_name"], c["aud_name"], float(c["dur"]))
                try:
                    # Paid submission: NEVER blindly retry on transport timeout (prevents duplicate billing)
                    run_res = rh_post(
                        "/task/openapi/ai-app/run",
                        {"webappId": cur_wid, "apiKey": api_key, "nodeInfoList": nodes},
                        retries=1,
                        retry_on_transport_error=False,
                    )
                except Exception as sub_exc:
                    failed_errors.append(
                        f"{c['seg_id']} submit uncertain/failed ({cur_backend}, 已拦截重试防重复扣费): {sanitize_secret_text(str(sub_exc), [api_key])}"
                    )
                    pending.pop(0)
                    continue
                if run_res.get("code") == 0 and run_res.get("data", {}).get("taskId"):
                    c["taskId"] = run_res["data"]["taskId"]
                    c["backend"] = cur_backend
                    tasks_map[c["input_fp"]] = {
                        "seg_id": c["seg_id"],
                        "webapp_id": cur_wid,
                        "backend": cur_backend,
                        "taskId": c["taskId"],
                        "status": "SUBMITTED",
                        "submitted_at": utc_now_iso(),
                        "voice_sha256": c.get("voice_sha256"),
                        "f0": c.get("f0"),
                        "f1": c.get("f1"),
                        "consumeMoney": 0.0,
                    }
                    _save_ledger()
                    pending.pop(0)
                    active.append(c)
                    print(f"  [lipsync:{cur_backend}] Submitted {c['seg_id']} ({c['dur']:.2f}s) -> {c['taskId']}", flush=True)
                else:
                    if _is_fatal_backend_error(run_res):
                        failed_errors.append(f"{c['seg_id']} submit failed ({cur_backend}): {run_res}")
                        backend_aborted = True
                        pending.pop(0)
                        break
                    # Only defer when active queue is full / rate-limited; otherwise pop to prevent infinite resubmit
                    msg_l = str(run_res.get("msg") or "").lower()
                    if active and any(tok in msg_l for tok in ("concurrency", "limit", "queue", "busy", "并发", "排队")):
                        break
                    failed_errors.append(f"{c['seg_id']} submit failed ({cur_backend}): {run_res}")
                    pending.pop(0)

            if not active:
                break
            time.sleep(10)
            still = []
            for c in active:
                st = rh_post("/task/openapi/status", {"apiKey": api_key, "taskId": c["taskId"]})
                state = st.get("data")
                if state in ("RUNNING", "QUEUED", "CREATE", "INIT"):
                    if c.get("input_fp") in tasks_map:
                        tasks_map[c["input_fp"]]["status"] = state
                        _save_ledger()
                    still.append(c)
                elif state == "SUCCESS":
                    out_res = rh_post("/task/openapi/outputs", {"apiKey": api_key, "taskId": c["taskId"]})
                    data_list = out_res.get("data") or []
                    mp4_item = next(
                        (d for d in data_list if str(d.get("fileType", "")).lower() == "mp4" or str(d.get("fileUrl", "")).endswith(".mp4")),
                        data_list[0],
                    )
                    subprocess.run(["curl", "-s", "-L", "-o", c["out_mp4"], mp4_item["fileUrl"]], check=True, timeout=300)
                    c["consumeMoney"] = float(mp4_item.get("consumeMoney") or 0.0)
                    c["taskCostTime"] = mp4_item.get("taskCostTime")
                    c["_done"] = True
                    if c.get("input_fp") in tasks_map:
                        tasks_map[c["input_fp"]].update({
                            "status": "SUCCESS",
                            "consumeMoney": c["consumeMoney"],
                            "finished_at": utc_now_iso(),
                        })
                        _save_ledger()
                    done_count += 1
                    print(f"  [lipsync:{cur_backend}] {c['seg_id']} DONE ({done_count}/{total_chunks}): ¥{c['consumeMoney']:.3f} ({c['taskCostTime']}s)", flush=True)
                    if callable(progress_cb):
                        progress_cb(done_count, total_chunks, c["seg_id"])
                else:
                    err_out = rh_post("/task/openapi/outputs", {"apiKey": api_key, "taskId": c["taskId"]})
                    if c.get("input_fp") in tasks_map:
                        tasks_map[c["input_fp"]].update({"status": "FAILED", "error": str(err_out), "finished_at": utc_now_iso()})
                        _save_ledger()
                    if _is_fatal_backend_error(err_out):
                        print(f"  [lipsync:{cur_backend}] {c['seg_id']} FATAL worker env error, aborting backend to fail over: {str(err_out)[:240]}", flush=True)
                        backend_aborted = True
                        if b_idx == len(backend_chain) - 1:
                            failed_errors.append(f"{c['seg_id']} ({cur_backend}): {err_out}")
                    elif int(c.get("retries_left", 0)) > 0:
                        c["retries_left"] = int(c["retries_left"]) - 1
                        print(f"  [lipsync:{cur_backend}] {c['seg_id']} FAILED, retrying ({c['retries_left']} left): {str(err_out)[:240]}", flush=True)
                        pending.append(c)
                    else:
                        failed_errors.append(f"{c['seg_id']} ({cur_backend}): {err_out}")
            active = still

        if all(c.get("_done") for c in chunks):
            failed_errors.clear()
            break
        if b_idx < len(backend_chain) - 1:
            failed_errors.clear()

    unfinished = [c["seg_id"] for c in chunks if not c.get("_done")]
    if unfinished:
        raise RuntimeError(f"RunningHub 有 {len(unfinished)} 个露脸段失败（已完成段已缓存，重试不重复扣费）：{', '.join(unfinished)} | {'; '.join(failed_errors[:2])}")

    return round(sum(float(c.get("consumeMoney") or 0.0) for c in chunks), 4)


WAVESPEED_API_BASE = "https://api.wavespeed.ai/api/v3"


def ws_request(
    api_key: str,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    timeout: int = 60,
    retries: int = 4,
) -> dict[str, Any]:
    clear_proxy_env()
    url = path if path.startswith("http") else (WAVESPEED_API_BASE + path)
    last_err: Exception | None = None
    for attempt in range(retries):
        headers = {"Authorization": f"Bearer {api_key}", "User-Agent": "dsh-studio/1.0"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err_body = sanitize_secret_text(e.read().decode("utf-8", errors="ignore"), [api_key])
            last_err = RuntimeError(f"WaveSpeed HTTP {e.code} {path}: {err_body[:320]}")
            if e.code in (400, 401, 402, 403, 404, 422):
                raise last_err from None
            time.sleep(2 * (attempt + 1))
        except Exception as e:
            last_err = RuntimeError(sanitize_secret_text(str(e), [api_key]))
            # Never blindly retry non-idempotent paid POST on unknown-outcome transport errors/timeouts!
            if method.upper() == "POST":
                raise last_err from None
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"WaveSpeed request failed {method} {path}: {sanitize_secret_text(str(last_err), [api_key])}")


def ws_get_balance(api_key: str) -> float:
    res = ws_request(api_key, "GET", "/balance", timeout=20, retries=3)
    if res.get("code") != 200:
        raise RuntimeError(f"WaveSpeed balance check failed: {res}")
    return float((res.get("data") or {}).get("balance") or 0.0)


def ws_upload(api_key: str, filepath: pathlib.Path, retries: int = 4) -> str:
    """Upload media to WaveSpeedAI via Python httpx (NEVER leaks Bearer token via curl subprocess argv!)."""
    clear_proxy_env()
    last_err: str | None = None
    for attempt in range(retries):
        try:
            with filepath.open("rb") as fh:
                resp = httpx.post(
                    f"{WAVESPEED_API_BASE}/media/upload/binary",
                    headers={"Authorization": f"Bearer {api_key}", "User-Agent": "dsh-studio/1.1"},
                    files={"file": (filepath.name, fh)},
                    timeout=180.0,
                    trust_env=False,
                )
            res = resp.json()
            d = res.get("data") or {}
            u = d.get("download_url") or d.get("url")
            if u:
                return str(u)
            last_err = sanitize_secret_text(f"WaveSpeed upload unexpected response: {resp.text[:300]}", [api_key])
        except Exception as e:
            last_err = sanitize_secret_text(str(e), [api_key])
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"WaveSpeed upload failed {filepath.name}: {last_err}")


def _submit_and_download_chunks_wavespeed(
    api_key: str,
    model_slug: str,
    max_concurrent: int,
    chunks: list[dict[str, Any]],
    ledger_path: pathlib.Path | None = None,
    usd_to_cny: float = 7.25,
    price_per_sec_usd: float = 0.01,
    max_chunk_retries: int = 2,
    progress_cb: Any | None = None,
) -> tuple[float, float]:
    """Run official WaveSpeedAI Serverless LatentSync across anchor chunks with ledger reconciliation & atomic downloads.

    Returns (total_cny, total_usd) for the newly executed + reconciled chunks.
    """
    ledger = _load_rh_ledger(ledger_path) if ledger_path else {"tasks": {}}
    tasks_map: dict[str, Any] = ledger.setdefault("tasks", {})

    def _save_ledger() -> None:
        if ledger_path:
            atomic_write_json(ledger_path, ledger)

    total_chunks = len(chunks)
    done_count = 0
    pending: list[dict[str, Any]] = []
    active: list[dict[str, Any]] = []
    failed_errors: list[str] = []

    for c in chunks:
        c["retries_left"] = max_chunk_retries
        out_p = pathlib.Path(c["out_mp4"])
        in_mp4_p = pathlib.Path(c["in_mp4"])
        in_wav_p = pathlib.Path(c["in_wav"])
        if out_p.is_file() and out_p.stat().st_size > 10000:
            prev = None
            if in_mp4_p.is_file() and in_wav_p.is_file():
                fp = f"ws_{model_slug}_{compute_file_sha256(in_mp4_p)}_{compute_file_sha256(in_wav_p)}"
                c["input_fp"] = fp
                prev = tasks_map.get(fp)
            if prev is None:
                # Fallback lookup by seg_id when temp rh_chunks were cleaned after prior run
                for tv in reversed(list(tasks_map.values())):
                    if isinstance(tv, dict) and tv.get("seg_id") == c["seg_id"]:
                        prev = tv
                        break
            if prev:
                c["consumeMoney"] = float(prev.get("consumeMoney") or 0.0)
                c["consumeUsd"] = float(prev.get("consumeUsd") or 0.0)
                c["taskId"] = prev.get("taskId")
            else:
                est_usd = round(max(3.0, math.ceil(float(c["dur"]))) * price_per_sec_usd, 4)
                c["consumeUsd"] = est_usd
                c["consumeMoney"] = round(est_usd * usd_to_cny, 4)
            c["_done"] = True
            done_count += 1
            continue

        fp = f"ws_{model_slug}_{compute_file_sha256(in_mp4_p)}_{compute_file_sha256(in_wav_p)}"
        c["input_fp"] = fp
        prev = tasks_map.get(fp)

        if prev and prev.get("taskId") and prev.get("status") not in ("failed", "FAILED", "ERROR"):
            poll_url = prev.get("poll_url") or f"{WAVESPEED_API_BASE}/predictions/{prev['taskId']}/result"
            try:
                st = ws_request(api_key, "GET", poll_url, timeout=30, retries=2)
                state = str((st.get("data") or {}).get("status") or "").lower()
                if state in ("created", "processing", "starting", "queued", "completed"):
                    c["taskId"] = prev["taskId"]
                    c["poll_url"] = poll_url
                    active.append(c)
                    print(f"  [lipsync:wavespeed] Reconciled existing task {c['seg_id']} -> {c['taskId']} ({state})", flush=True)
                    continue
                if state in ("failed", "canceled", "cancelled", "error"):
                    tasks_map[fp]["status"] = "failed"
                    _save_ledger()
                else:
                    # Unknown non-terminal status: keep polling existing task rather than double-submitting!
                    c["taskId"] = prev["taskId"]
                    c["poll_url"] = poll_url
                    active.append(c)
                    continue
            except Exception as e:
                # Transient network glitch while reconciling an ALREADY-PAID task: NEVER double-submit a new POST!
                # Queue existing task for polling loop (which has retry/timeout protection).
                print(
                    f"  [lipsync:wavespeed] Reconcile hiccup for existing task {c['seg_id']} ({prev['taskId']}), "
                    f"keeping in poll queue to prevent double billing: {sanitize_secret_text(str(e), [api_key])}",
                    flush=True,
                )
                c["taskId"] = prev["taskId"]
                c["poll_url"] = poll_url
                active.append(c)
                continue

        c["vid_url"] = ws_upload(api_key, pathlib.Path(c["in_mp4"]))
        c["aud_url"] = ws_upload(api_key, pathlib.Path(c["in_wav"]))
        pending.append(c)

    if callable(progress_cb):
        progress_cb(done_count, total_chunks, None)

    submit_path = f"/{model_slug.lstrip('/')}"
    poll_err_counts: dict[str, int] = {}
    rate_limit_retries: dict[str, int] = {}
    submit_aborted = False
    while pending or active:
        while pending and len(active) < max_concurrent and not submit_aborted:
            c = pending[0]
            try:
                # Use retries=2 ONLY for explicit HTTP 429/5xx (ws_request never retries POST on unknown-outcome transport errors)
                sub = ws_request(api_key, "POST", submit_path, {"video": c["vid_url"], "audio": c["aud_url"]}, timeout=60, retries=2)
                d = sub.get("data") or {}
                tid = d.get("id")
                if not tid:
                    raise RuntimeError(f"No task id in response: {sub}")
                poll_url = (d.get("urls") or {}).get("get") or f"{WAVESPEED_API_BASE}/predictions/{tid}/result"
                c["taskId"] = tid
                c["poll_url"] = poll_url
                c["backend"] = f"wavespeed:{model_slug}"
                tasks_map[c["input_fp"]] = {
                    "seg_id": c["seg_id"],
                    "provider": "wavespeed",
                    "model": model_slug,
                    "taskId": tid,
                    "poll_url": poll_url,
                    "status": str(d.get("status") or "created"),
                    "submitted_at": utc_now_iso(),
                    "voice_sha256": c.get("voice_sha256"),
                    "f0": c.get("f0"),
                    "f1": c.get("f1"),
                    "consumeUsd": 0.0,
                    "consumeMoney": 0.0,
                }
                _save_ledger()
                pending.pop(0)
                active.append(c)
                print(f"  [lipsync:wavespeed] Submitted {c['seg_id']} ({c['dur']:.2f}s) -> {tid}", flush=True)
            except Exception as e:
                err_s = sanitize_secret_text(str(e), [api_key])
                err_l = err_s.lower()
                is_rate_limit = ("http 429" in err_l or "rate limit" in err_l or "too many requests" in err_l)
                is_fatal_auth_bal = any(tok in err_l for tok in ("http 401", "http 402", "http 403", "insufficient", "balance", "unauthorized"))
                if is_rate_limit and active and rate_limit_retries.get(c["seg_id"], 0) < 3:
                    rate_limit_retries[c["seg_id"]] = rate_limit_retries.get(c["seg_id"], 0) + 1
                    print(f"  [lipsync:wavespeed] Rate-limited on {c['seg_id']} ({rate_limit_retries[c['seg_id']]}/3), deferring...", flush=True)
                    break
                # CRITICAL: Always pop pending[0] on unknown transport timeout or non-retryable error to NEVER duplicate paid POST!
                failed_errors.append(f"{c['seg_id']} submit failed: {err_s}")
                pending.pop(0)
                if is_fatal_auth_bal:
                    submit_aborted = True
                    while pending:
                        skipped = pending.pop(0)
                        failed_errors.append(f"{skipped['seg_id']} skipped after auth/balance error")
                    break

        if not active:
            break
        time.sleep(6)
        still = []
        for c in active:
            try:
                st = ws_request(api_key, "GET", c["poll_url"], timeout=30, retries=3)
                sd = st.get("data") or {}
                state = str(sd.get("status") or "").lower()
            except Exception as e:
                sid_k = c["seg_id"]
                poll_err_counts[sid_k] = poll_err_counts.get(sid_k, 0) + 1
                clean_e = sanitize_secret_text(str(e), [api_key])
                print(f"  [lipsync:wavespeed] Poll hiccup {sid_k} ({poll_err_counts[sid_k]}/5): {clean_e}", flush=True)
                if poll_err_counts[sid_k] >= 5:
                    failed_errors.append(f"{sid_k}: 轮询查询连续失败（任务 {c.get('taskId')} 已记账，稍后断点重试将自动对账不重复扣费）：{clean_e}")
                else:
                    still.append(c)
                continue

            if state in ("created", "processing", "starting", "queued"):
                if c.get("input_fp") in tasks_map:
                    tasks_map[c["input_fp"]]["status"] = state
                    _save_ledger()
                still.append(c)
            elif state == "completed":
                outs = sd.get("outputs") or []
                if not outs:
                    failed_errors.append(f"{c['seg_id']}: completed with empty outputs")
                    continue
                out_url = str(outs[0])
                out_p = pathlib.Path(c["out_mp4"])
                tmp_p = out_p.with_suffix(".mp4.tmp")
                subprocess.run(["curl", "-sS", "-L", "-o", str(tmp_p), out_url], check=True, timeout=300)
                if not tmp_p.is_file() or tmp_p.stat().st_size < 10000:
                    tmp_p.unlink(missing_ok=True)
                    failed_errors.append(f"{c['seg_id']}: downloaded mp4 invalid/empty")
                    continue
                tmp_p.replace(out_p)
                est_usd = round(max(3.0, math.ceil(float(c["dur"]))) * price_per_sec_usd, 4)
                c["consumeUsd"] = est_usd
                c["consumeMoney"] = round(est_usd * usd_to_cny, 4)
                c["taskCostTime"] = round(float(((sd.get("timings") or {}).get("inference") or 0)) / 1000.0, 1)
                c["_done"] = True
                if c.get("input_fp") in tasks_map:
                    tasks_map[c["input_fp"]].update({
                        "status": "completed",
                        "consumeUsd": c["consumeUsd"],
                        "consumeMoney": c["consumeMoney"],
                        "finished_at": utc_now_iso(),
                    })
                    _save_ledger()
                done_count += 1
                print(
                    f"  [lipsync:wavespeed] {c['seg_id']} DONE ({done_count}/{total_chunks}): "
                    f"~${c['consumeUsd']:.2f} (¥{c['consumeMoney']:.2f}, {c['taskCostTime']}s)",
                    flush=True,
                )
                if callable(progress_cb):
                    progress_cb(done_count, total_chunks, c["seg_id"])
            else:
                err_msg = sd.get("error") or str(sd)[:300]
                if c.get("input_fp") in tasks_map:
                    tasks_map[c["input_fp"]].update({"status": "failed", "error": str(err_msg), "finished_at": utc_now_iso()})
                    _save_ledger()
                if int(c.get("retries_left", 0)) > 0:
                    c["retries_left"] = int(c["retries_left"]) - 1
                    print(f"  [lipsync:wavespeed] {c['seg_id']} FAILED, retrying ({c['retries_left']} left): {err_msg}", flush=True)
                    pending.append(c)
                else:
                    failed_errors.append(f"{c['seg_id']}: {err_msg}")
        active = still

    unfinished = [c["seg_id"] for c in chunks if not c.get("_done")]
    if unfinished:
        raise RuntimeError(
            f"WaveSpeedAI 有 {len(unfinished)} 个露脸段失败（已完成段已缓存，重试不重复扣费）："
            f"{', '.join(unfinished)} | {'; '.join(failed_errors[:2])}"
        )

    tot_usd = round(sum(float(c.get("consumeUsd") or 0.0) for c in chunks), 4)
    tot_cny = round(sum(float(c.get("consumeMoney") or 0.0) for c in chunks), 4)
    return tot_cny, tot_usd


def _splice_legacy_synced_mp4(
    run_dir: pathlib.Path,
    carrier_path: pathlib.Path,
    chunks: list[dict[str, Any]],
    fps: int,
    out_synced: pathlib.Path,
) -> None:
    """Backward-compatible full-video splicer for patching legacy v4.2 runs that lack avatar_chunks_manifest.json."""
    tmp_synced = run_dir / "avatar_synced_tmp.mp4"
    cap_carrier = cv2.VideoCapture(str(carrier_path))
    carrier_frames = int(cap_carrier.get(cv2.CAP_PROP_FRAME_COUNT))
    w = int(cap_carrier.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap_carrier.get(cv2.CAP_PROP_FRAME_HEIGHT))
    chunks_sorted = sorted(chunks, key=lambda c: c["f0"])

    proc = subprocess.Popen(
        [
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0",
            "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", str(tmp_synced),
        ],
        stdin=subprocess.PIPE,
    )
    assert proc.stdin is not None
    cur = 0
    for c in chunks_sorted:
        if c["f0"] > cur:
            cap_carrier.set(cv2.CAP_PROP_POS_FRAMES, cur)
            for _ in range(c["f0"] - cur):
                ret, fr = cap_carrier.read()
                proc.stdin.write((fr if ret else np.zeros((h, w, 3), dtype=np.uint8)).tobytes())
            cur = c["f0"]
        cap_c = cv2.VideoCapture(c["out_mp4"])
        last_fr = None
        for _ in range(c["nf"]):
            ret, fr = cap_c.read()
            if ret:
                if (fr.shape[1], fr.shape[0]) != (w, h):
                    fr = cv2.resize(fr, (w, h), interpolation=cv2.INTER_LINEAR)
                last_fr = fr
            elif last_fr is None:
                last_fr = np.zeros((h, w, 3), dtype=np.uint8)
            proc.stdin.write(last_fr.tobytes())
            cur += 1
        cap_c.release()
    if cur < carrier_frames:
        cap_carrier.set(cv2.CAP_PROP_POS_FRAMES, cur)
        while cur < carrier_frames:
            ret, fr = cap_carrier.read()
            if not ret:
                break
            proc.stdin.write(fr.tobytes())
            cur += 1
    cap_carrier.release()
    proc.stdin.close()
    assert proc.wait() == 0
    tmp_synced.replace(out_synced)


def run_lipsync_step(
    run_dir: pathlib.Path,
    profile: dict[str, Any],
    rotation_idx: int | None = None,
    patch_seg: str | None = None,
    patch_segs: list[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
    progress_cb: Any | None = None,
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    out_synced = run_dir / "avatar_synced.mp4"
    manifest_path = run_dir / "avatar_chunks_manifest.json"
    script = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
    subs_data = json.loads((run_dir / "subtitles_aligned.json").read_text(encoding="utf-8"))
    seg_timings = subs_data["seg_timings"]
    struct_resolved = resolve_script_structure(script, profile)

    fps = int(profile["structure"]["fps"])
    pad_frames = int(profile["structure"].get("pad_frames", 8))
    patch_list: list[str] = []
    if patch_segs:
        patch_list = list(dict.fromkeys(patch_segs))
    elif patch_seg:
        patch_list = [patch_seg]
    is_patch = bool(patch_list)
    all_avatar_segs = list(struct_resolved["avatar_segs"])
    avatar_segs = patch_list if is_patch else all_avatar_segs

    if dry_run:
        lipsync_provider = str(profile.get("lipsync_provider") or "wavespeed").strip().lower()
        seg_durs = [(seg_timings[s]["end"] - seg_timings[s]["start"]) + 2 * pad_frames / fps for s in avatar_segs if s in seg_timings]
        est_sec = sum(seg_durs)
        if lipsync_provider == "wavespeed":
            ws_cfg = profile.get("wavespeed") or {}
            rate_usd = float(ws_cfg.get("price_per_sec_usd", 0.01))
            fx = float(ws_cfg.get("usd_to_cny", 7.25))
            est_cost = round(sum(max(3.0, math.ceil(d)) * rate_usd * fx for d in seg_durs), 3)
        else:
            est_cost = round(est_sec * 0.032, 3)
        print(f"[lipsync dry-run:{lipsync_provider}] {run_dir.name}: {len(avatar_segs)} anchors ({est_sec:.1f}s), est ~¥{est_cost}")
        return {"dry_run": True, "provider": lipsync_provider, "anchors": avatar_segs, "est_sec": round(est_sec, 2), "est_cost_cny": est_cost}

    voice_sha = compute_file_sha256(run_dir / "voice.wav")
    if not force and not is_patch:
        prev_rh = json.loads((run_dir / "rh_summary.json").read_text(encoding="utf-8")) if (run_dir / "rh_summary.json").is_file() else {}
        if manifest_path.is_file():
            m_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
            chunks_ok = all(
                pathlib.Path(c.get("src_mp4", "")).is_file() and pathlib.Path(c["src_mp4"]).stat().st_size > 10000
                for c in (m_doc.get("chunks") or [])
            )
            if chunks_ok and m_doc.get("voice_sha256") == voice_sha and len(m_doc.get("chunks") or []) == len(all_avatar_segs):
                print(f"[lipsync] avatar_chunks_manifest.json already matches voice ({voice_sha}) in {run_dir.name}, skipping.", flush=True)
                return prev_rh
        elif out_synced.is_file() and out_synced.stat().st_size > 1_000_000:
            if not prev_rh.get("voice_sha256") or prev_rh.get("voice_sha256") == voice_sha:
                print(f"[lipsync] avatar_synced.mp4 already matches voice ({voice_sha}) in {run_dir.name}, skipping.", flush=True)
                return prev_rh

    set_step_status(run_dir, "lipsync", "running")
    t0 = time.perf_counter()
    try:
        lipsync_provider = str(profile.get("lipsync_provider") or "wavespeed").strip().lower()
        if lipsync_provider not in ("wavespeed", "runninghub"):
            lipsync_provider = "wavespeed"
        if lipsync_provider == "wavespeed":
            api_key = require_provider_key("wavespeed")
            ws_cfg = profile.get("wavespeed") or {}
            ws_model = str(ws_cfg.get("model") or "wavespeed-ai/latentsync")
            max_concurrent = int(ws_cfg.get("max_concurrent", 3))
            usd_to_cny = float(ws_cfg.get("usd_to_cny", 7.25))
            ws_price_per_sec = float(ws_cfg.get("price_per_sec_usd", 0.01))
            ws_bal_before = ws_get_balance(api_key)
            status_before: dict[str, Any] = {"data": {"remainMoney": round(ws_bal_before * usd_to_cny, 2), "remainUsd": ws_bal_before}}
        else:
            api_key = require_provider_key("runninghub")
            rh_cfg = profile.get("runninghub") or {}
            webapp_id = str(rh_cfg["webapp_id"])
            rh_backend = rh_cfg.get("backend")
            rh_fallbacks = rh_cfg.get("fallback_backends") or []
            max_concurrent = int(rh_cfg.get("max_concurrent", 2))
            status_before = rh_post("/uc/openapi/accountStatus", {"apikey": api_key})

        with wave.open(str(run_dir / "voice.wav"), "rb") as wf:
            ch, sw, rate = wf.getnchannels(), wf.getsampwidth(), wf.getframerate()
            assert rate == SAMPLE_RATE and ch == 1 and sw == 2
            pcm = wf.readframes(wf.getnframes())
            total_voice_frames = int(math.ceil(wf.getnframes() / float(SAMPLE_RATE) * fps)) + pad_frames
        samples_per_frame = SAMPLE_RATE // fps

        # Determine if we are patching a legacy run (no manifest, has legacy avatar_synced.mp4)
        legacy_patch_mode = is_patch and (not manifest_path.is_file()) and out_synced.is_file()

        existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else None
        existing_by_seg = {c["seg_id"]: c for c in ((existing_manifest or {}).get("chunks") or [])}

        # Compute full anchor plan deterministically so patched segments keep consistent base clip selection
        all_anchor_durs: list[tuple[str, float]] = []
        frame_spans: dict[str, tuple[int, int]] = {}
        for sid in all_avatar_segs:
            st_tm = seg_timings[sid]
            f0 = max(0, int(math.floor(float(st_tm["start"]) * fps)) - pad_frames)
            f1 = min(total_voice_frames, max(f0 + 2, int(math.ceil(float(st_tm["end"]) * fps)) + pad_frames))
            frame_spans[sid] = (f0, f1)
            all_anchor_durs.append((sid, (f1 - f0) / float(fps)))
        for sid in avatar_segs:
            if sid not in frame_spans and sid in seg_timings:
                st_tm = seg_timings[sid]
                f0 = max(0, int(math.floor(float(st_tm["start"]) * fps)) - pad_frames)
                f1 = min(total_voice_frames, max(f0 + 2, int(math.ceil(float(st_tm["end"]) * fps)) + pad_frames))
                frame_spans[sid] = (f0, f1)
                all_anchor_durs.append((sid, (f1 - f0) / float(fps)))

        base_plan_list = plan_anchor_base_slices(run_dir.name, profile, all_anchor_durs, rotation_idx=rotation_idx)
        base_plan_by_seg = {item["seg_id"]: item for item in base_plan_list}

        work_dir = run_dir / "rh_chunks"
        work_dir.mkdir(parents=True, exist_ok=True)
        out_chunks_dir = run_dir / "avatar_chunks"
        out_chunks_dir.mkdir(parents=True, exist_ok=True)

        chunks: list[dict[str, Any]] = []
        manifest_voice_matches = bool(
            existing_manifest and str(existing_manifest.get("voice_sha256") or "") == voice_sha
        )
        # Also inspect provider ledgers so already-downloaded chunks survive crashes before manifest_path is first written!
        ledger_completed_by_seg: dict[str, dict[str, Any]] = {}
        for l_name in ("ws_tasks.json", "rh_tasks.json"):
            lp = run_dir / l_name
            if lp.is_file():
                try:
                    l_doc = json.loads(lp.read_text(encoding="utf-8"))
                    for lv in (l_doc.values() if isinstance(l_doc, dict) else []):
                        if not isinstance(lv, dict):
                            continue
                        ls_st = str(lv.get("status") or "").lower()
                        if ls_st in ("completed", "success") and lv.get("seg_id"):
                            ledger_completed_by_seg[str(lv["seg_id"])] = lv
                except Exception:
                    pass

        for idx, sid in enumerate(avatar_segs):
            f0, f1 = frame_spans[sid]
            nf = f1 - f0
            bp = base_plan_by_seg[sid]
            c_mp4 = work_dir / f"chunk_{idx+1}_{sid}_in.mp4"
            c_wav = work_dir / f"chunk_{idx+1}_{sid}_in.wav"
            c_out = out_chunks_dir / f"synced_{sid}.mp4"

            prev_c_meta = existing_by_seg.get(sid) or {}
            prev_c_matches_voice = (
                manifest_voice_matches
                and prev_c_meta.get("f0") == f0
                and prev_c_meta.get("f1") == f1
            ) or (str(prev_c_meta.get("voice_sha256") or "") == voice_sha and prev_c_meta.get("f0") == f0 and prev_c_meta.get("f1") == f1)
            ledger_rec = ledger_completed_by_seg.get(sid) or {}
            ledger_matches = bool(
                ledger_rec
                and (
                    (str(ledger_rec.get("voice_sha256") or "") == voice_sha and ledger_rec.get("f0") == f0 and ledger_rec.get("f1") == f1)
                    or (existing_manifest is None and not ledger_rec.get("voice_sha256") and c_out.is_file() and c_out.stat().st_size > 10000)
                )
            )
            can_reuse_chunk = (
                (not force)
                and (sid not in patch_list)
                and (prev_c_matches_voice or ledger_matches)
                and c_out.is_file()
                and c_out.stat().st_size > 10000
            )
            if not can_reuse_chunk:
                if c_out.is_file():
                    c_out.unlink(missing_ok=True)
                s0, s1 = f0 * samples_per_frame * sw * ch, f1 * samples_per_frame * sw * ch
                slice_pcm = pcm[s0:s1]
                if len(slice_pcm) < (s1 - s0):
                    slice_pcm += b"\x00" * ((s1 - s0) - len(slice_pcm))
                with wave.open(str(c_wav), "wb") as owf:
                    owf.setnchannels(ch)
                    owf.setsampwidth(sw)
                    owf.setframerate(rate)
                    owf.writeframes(slice_pcm)
                _extract_anchor_video_clip(bp["base_path"], bp["base_start"], nf, fps, c_mp4)

            chunks.append({
                "seg_id": sid,
                "f0": f0,
                "f1": f1,
                "nf": nf,
                "dur": round(nf / float(fps), 4),
                "zoom": bp["zoom"],
                "base_file": bp["base_file"],
                "base_start": bp["base_start"],
                "voice_sha256": voice_sha,
                "in_mp4": str(c_mp4),
                "in_wav": str(c_wav),
                "out_mp4": str(c_out),
            })

        if lipsync_provider == "wavespeed":
            total_money, total_usd = _submit_and_download_chunks_wavespeed(
                api_key,
                ws_model,
                max_concurrent,
                chunks,
                ledger_path=run_dir / "ws_tasks.json",
                usd_to_cny=usd_to_cny,
                price_per_sec_usd=ws_price_per_sec,
                progress_cb=progress_cb,
            )
        else:
            total_usd = 0.0
            total_money = _submit_and_download_chunks(
                api_key,
                webapp_id,
                max_concurrent,
                chunks,
                ledger_path=run_dir / "rh_tasks.json",
                progress_cb=progress_cb,
                backend=rh_backend,
                fallback_backends=rh_fallbacks,
            )

        if legacy_patch_mode:
            _splice_legacy_synced_mp4(run_dir, out_synced, chunks, fps, out_synced)
        else:
            # Merge updated chunks into persistent avatar_chunks_manifest.json (zero full-video re-encode!)
            merged_by_seg = dict(existing_by_seg) if is_patch else {}
            for c in chunks:
                merged_by_seg[c["seg_id"]] = {
                    "seg_id": c["seg_id"],
                    "f0": c["f0"],
                    "f1": c["f1"],
                    "start_sec": round(c["f0"] / float(fps), 4),
                    "end_sec": round(c["f1"] / float(fps), 4),
                    "nf": c["nf"],
                    "dur": c["dur"],
                    "zoom": c["zoom"],
                    "base_file": c["base_file"],
                    "base_start": c["base_start"],
                    "src_mp4": str(c["out_mp4"]),
                    "voice_sha256": voice_sha,
                    "taskId": c.get("taskId"),
                    "consumeMoney": float(c.get("consumeMoney") or 0.0),
                }
            ordered_chunks = [merged_by_seg[s] for s in all_avatar_segs if s in merged_by_seg]
            # Keep any patched extra segs if present
            for s, val in merged_by_seg.items():
                if s not in all_avatar_segs:
                    ordered_chunks.append(val)
            ordered_chunks.sort(key=lambda x: x["f0"])
            manifest_doc = {
                "schema_version": "v5.0_chunks",
                "mode": "synced",
                "fps": fps,
                "voice_sha256": voice_sha,
                "updated_at": utc_now_iso(),
                "chunks": ordered_chunks,
            }
            atomic_write_json(manifest_path, manifest_doc)

        if lipsync_provider == "wavespeed":
            ws_bal_after = ws_get_balance(api_key)
            actual_usd_delta = round(max(0.0, ws_bal_before - ws_bal_after), 4)
            # Prefer per-chunk deterministic ledger sum so concurrent WaveSpeed jobs never cross-contaminate billing;
            # only adopt exact balance delta when it is close to chunk-sum (within 0.6x–1.4x, indicating single-job run)
            if total_usd > 0.001 and 0.6 * total_usd <= actual_usd_delta <= 1.4 * total_usd:
                total_usd = actual_usd_delta
                total_money = round(actual_usd_delta * usd_to_cny, 4)
            elif total_usd <= 0.001 and actual_usd_delta > 0.001:
                total_usd = actual_usd_delta
                total_money = round(actual_usd_delta * usd_to_cny, 4)
            status_after: dict[str, Any] = {"data": {"remainMoney": round(ws_bal_after * usd_to_cny, 2), "remainUsd": ws_bal_after}}
        else:
            status_after = rh_post("/uc/openapi/accountStatus", {"apikey": api_key})
        prev_rh = json.loads((run_dir / "rh_summary.json").read_text(encoding="utf-8")) if (run_dir / "rh_summary.json").is_file() else {}
        prev_state = json.loads((run_dir / "state.json").read_text(encoding="utf-8")) if (run_dir / "state.json").is_file() else {}
        prev_cost_map = prev_state.get("cost_cny") or {}
        cost_key = "wavespeed_actual" if lipsync_provider == "wavespeed" else "runninghub_actual"
        prev_engine_cum = float(prev_cost_map.get(cost_key, 0.0) or 0.0)
        # Accumulate per-engine spend independently — NEVER wipe the other provider's historical cost!
        if is_patch or (prev_engine_cum > 0 and total_money > 0 and prev_rh.get("voice_sha256") != voice_sha):
            engine_cum_money = round(prev_engine_cum + total_money, 4)
        else:
            engine_cum_money = round(max(prev_engine_cum, total_money), 4)
        prev_cum = float(prev_rh.get("total_consumeMoney", 0.0) or 0.0)
        cum_money = round(prev_cum + total_money, 4) if (is_patch or (prev_cum > 0 and total_money > 0 and prev_rh.get("voice_sha256") != voice_sha)) else round(max(prev_cum, total_money), 4)
        summary = {
            "provider": lipsync_provider,
            "model": ws_model if lipsync_provider == "wavespeed" else webapp_id,
            "elapsed_sec": round(time.perf_counter() - t0, 2),
            "voice_sha256": voice_sha,
            "storage_mode": "legacy_full" if legacy_patch_mode else "anchor_chunks",
            "patched_seg": patch_list[0] if len(patch_list) == 1 else None,
            "patched_segs": patch_list if is_patch else [],
            "anchors": avatar_segs,
            "anchor_count": len(avatar_segs),
            "balance_before": status_before.get("data", {}).get("remainMoney"),
            "balance_after": status_after.get("data", {}).get("remainMoney"),
            "balance_before_usd": status_before.get("data", {}).get("remainUsd"),
            "balance_after_usd": status_after.get("data", {}).get("remainUsd"),
            "last_consume_usd": total_usd if lipsync_provider == "wavespeed" else None,
            "last_consumeMoney": total_money,
            "total_consumeMoney": cum_money,
        }
        atomic_write_json(run_dir / "rh_summary.json", summary)
        shutil.rmtree(work_dir, ignore_errors=True)
        set_step_status(
            run_dir,
            "lipsync",
            "done",
            summary=summary,
            cost_update={cost_key: engine_cum_money},
        )
        bal_note = (
            f"bal ${summary['balance_after_usd']:.2f} (¥{summary['balance_after']})"
            if lipsync_provider == "wavespeed"
            else f"bal ¥{summary['balance_after']}"
        )
        print(f"[lipsync:{lipsync_provider} DONE] {len(avatar_segs)} anchors | ¥{total_money:.3f} (cum ¥{cum_money:.3f}, {bal_note})", flush=True)
        return summary
    except Exception as e:
        clean_err = sanitize_secret_text(str(e), [locals().get("api_key", "")])
        set_step_status(run_dir, "lipsync", "failed", error=clean_err)
        raise RuntimeError(clean_err) from None


def main() -> None:
    ap = argparse.ArgumentParser(description="Run v4/v5 Lipsync step (Dynamic per-anchor slicing + LatentSync)")
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--profile", default=None)
    ap.add_argument("--rotation-idx", type=int, default=None)
    ap.add_argument("--patch-seg", default=None, help="Only re-sync a single anchor e.g. seg_01")
    ap.add_argument("--patch-segs", default=None, help="Comma-separated anchor segs e.g. seg_01,seg_07")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    profile = load_profile(args.profile)
    p_segs = [s.strip() for s in args.patch_segs.split(",") if s.strip()] if args.patch_segs else None
    run_lipsync_step(
        pathlib.Path(args.run_dir),
        profile,
        rotation_idx=args.rotation_idx,
        patch_seg=args.patch_seg,
        patch_segs=p_segs,
        force=args.force,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
