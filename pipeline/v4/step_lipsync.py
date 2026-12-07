#!/usr/bin/env python3
"""Step 5 (Phase B-1): Avatar base rotation + Sparse 5-anchor RunningHub LatentSync 1.6 + single-seg patch."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import shutil
import subprocess
import time
import urllib.request
import wave
from typing import Any

import cv2
import numpy as np

from .common import (
    atomic_write_json,
    clear_proxy_env,
    compute_file_sha256,
    load_env_key,
    load_profile,
    set_step_status,
    utc_now_iso,
)

RH_ENV = pathlib.Path.home() / ".config/runninghub/.env"
SAMPLE_RATE = 44100


def rh_post(path: str, body: dict[str, Any], timeout: int = 60, retries: int = 5) -> dict[str, Any]:
    clear_proxy_env()
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                "https://www.runninghub.cn" + path,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last_err = e
            time.sleep(min(25, 3 * attempt))
    raise RuntimeError(f"rh_post {path} failed: {last_err}")


def rh_upload(api_key: str, file_path: pathlib.Path, file_type: str, retries: int = 5) -> str:
    clear_proxy_env()
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            for ft in (file_type, "input"):
                res_raw = subprocess.check_output(
                    [
                        "curl", "-s", "-X", "POST",
                        "https://www.runninghub.cn/task/openapi/upload",
                        "-F", f"apiKey={api_key}",
                        "-F", f"fileType={ft}",
                        "-F", f"file=@{file_path}",
                    ],
                    text=True,
                    timeout=240,
                )
                res = json.loads(res_raw)
                if res.get("code") == 0 and res.get("data", {}).get("fileName"):
                    return res["data"]["fileName"]
        except Exception as e:
            last_err = e
        time.sleep(min(25, 3 * attempt))
    raise RuntimeError(f"rh_upload failed for {file_path}: {last_err}")


def build_rotated_avatar_base(
    run_dir: pathlib.Path,
    profile: dict[str, Any],
    rotation_idx: int | None = None,
    force: bool = False,
) -> pathlib.Path:
    out_base = run_dir / "avatar_base.mp4"
    if not force and out_base.is_file() and out_base.stat().st_size > 1_000_000:
        return out_base

    voice_meta = json.loads((run_dir / "voice_meta.json").read_text(encoding="utf-8"))
    need_dur = float(voice_meta["total_duration"]) + 1.5
    fps = int(profile["structure"]["fps"])
    base_dir = pathlib.Path(profile["paths"]["avatar_base_dir"])
    rotations = profile["avatar_rotation_pairs"]

    if rotation_idx is None:
        h = int(hashlib.md5(run_dir.name.encode("utf-8")).hexdigest()[:8], 16)
        rotation_idx = h % len(rotations)
    rot = rotations[rotation_idx % len(rotations)]

    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error"]
    filter_parts = []
    concat_inputs = []
    for i, clip in enumerate(rot["clips"]):
        src = base_dir / clip["file"]
        if not src.is_file():
            raise FileNotFoundError(f"Missing avatar base clip: {src}")
        cmd += ["-ss", str(clip["start"]), "-t", str(clip["dur"]), "-i", str(src)]
        filter_parts.append(f"[{i}:v]fps={fps},scale=1088:1920:flags=bicubic,setsar=1,format=yuv420p[v{i}]")
        concat_inputs.append(f"[v{i}]")

    n = len(rot["clips"])
    fc = ";".join(filter_parts) + ";" + "".join(concat_inputs) + f"concat=n={n}:v=1:a=0[vout]"
    cmd += [
        "-filter_complex", fc,
        "-map", "[vout]", "-t", f"{need_dur:.3f}", "-an",
        "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
        str(out_base),
    ]
    subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL)
    print(f"[lipsync] Built avatar_base.mp4 using {rot['id']} ({need_dur:.2f}s)", flush=True)
    return out_base


def _load_rh_ledger(ledger_path: pathlib.Path) -> dict[str, Any]:
    if not ledger_path.is_file():
        return {"tasks": {}}
    try:
        return json.loads(ledger_path.read_text(encoding="utf-8"))
    except Exception:
        return {"tasks": {}}


def _submit_and_download_chunks(
    api_key: str,
    webapp_id: str,
    max_concurrent: int,
    chunks: list[dict[str, Any]],
    ledger_path: pathlib.Path | None = None,
) -> float:
    ledger = _load_rh_ledger(ledger_path) if ledger_path else {"tasks": {}}
    tasks_map: dict[str, Any] = ledger.setdefault("tasks", {})

    def _save_ledger() -> None:
        if ledger_path:
            atomic_write_json(ledger_path, ledger)

    # Compute chunk input fingerprints and reconcile any previously submitted external task before re-submitting!
    pending = []
    active = []
    for c in chunks:
        fp = f"{compute_file_sha256(pathlib.Path(c['in_mp4']))}_{compute_file_sha256(pathlib.Path(c['in_wav']))}"
        c["input_fp"] = fp
        prev = tasks_map.get(fp)
        if pathlib.Path(c["out_mp4"]).is_file() and pathlib.Path(c["out_mp4"]).stat().st_size > 10000:
            if prev and prev.get("consumeMoney") is not None:
                c["consumeMoney"] = float(prev.get("consumeMoney") or 0.0)
                c["taskId"] = prev.get("taskId")
            continue
        if prev and prev.get("taskId") and prev.get("status") not in ("FAILED", "ERROR"):
            st = rh_post("/task/openapi/status", {"apiKey": api_key, "taskId": prev["taskId"]})
            state = st.get("data")
            if state in ("RUNNING", "QUEUED", "CREATE", "INIT", "SUCCESS"):
                c["taskId"] = prev["taskId"]
                active.append(c)
                print(f"  [lipsync] Reconciled existing task {c['seg_id']} -> {c['taskId']} ({state})", flush=True)
                continue
        c["vid_name"] = rh_upload(api_key, pathlib.Path(c["in_mp4"]), "video")
        c["aud_name"] = rh_upload(api_key, pathlib.Path(c["in_wav"]), "audio")
        pending.append(c)

    while pending or active:
        while pending and len(active) < max_concurrent:
            c = pending[0]
            read_dur = math.ceil(c["dur"]) + 1
            nodes = [
                {"nodeId": "40", "fieldName": "video", "fieldValue": c["vid_name"]},
                {"nodeId": "71", "fieldName": "int", "fieldValue": str(read_dur)},
                {"nodeId": "83", "fieldName": "value", "fieldValue": "1"},
                {"nodeId": "79", "fieldName": "audio", "fieldValue": c["aud_name"]},
            ]
            run_res = rh_post("/task/openapi/ai-app/run", {"webappId": webapp_id, "apiKey": api_key, "nodeInfoList": nodes})
            if run_res.get("code") == 0 and run_res.get("data", {}).get("taskId"):
                c["taskId"] = run_res["data"]["taskId"]
                tasks_map[c["input_fp"]] = {
                    "seg_id": c["seg_id"],
                    "taskId": c["taskId"],
                    "status": "SUBMITTED",
                    "submitted_at": utc_now_iso(),
                    "consumeMoney": 0.0,
                }
                _save_ledger()
                pending.pop(0)
                active.append(c)
                print(f"  [lipsync] Submitted {c['seg_id']} ({c['dur']:.2f}s) -> {c['taskId']}", flush=True)
            else:
                if not active:
                    raise RuntimeError(f"RunningHub submit failed: {run_res}")
                break

        if not active:
            break
        time.sleep(12)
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
                if c.get("input_fp") in tasks_map:
                    tasks_map[c["input_fp"]].update({
                        "status": "SUCCESS",
                        "consumeMoney": c["consumeMoney"],
                        "finished_at": utc_now_iso(),
                    })
                    _save_ledger()
                print(f"  [lipsync] {c['seg_id']} DONE: ¥{c['consumeMoney']:.3f} ({c['taskCostTime']}s)", flush=True)
            else:
                err_out = rh_post("/task/openapi/outputs", {"apiKey": api_key, "taskId": c["taskId"]})
                if c.get("input_fp") in tasks_map:
                    tasks_map[c["input_fp"]].update({"status": "FAILED", "error": str(err_out), "finished_at": utc_now_iso()})
                    _save_ledger()
                raise RuntimeError(f"RunningHub {c['seg_id']} FAILED: {err_out}")
        active = still

    return round(sum(float(c.get("consumeMoney") or 0.0) for c in chunks), 4)


def run_lipsync_step(
    run_dir: pathlib.Path,
    profile: dict[str, Any],
    rotation_idx: int | None = None,
    patch_seg: str | None = None,
    patch_segs: list[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    out_synced = run_dir / "avatar_synced.mp4"
    subs_data = json.loads((run_dir / "subtitles_aligned.json").read_text(encoding="utf-8"))
    seg_timings = subs_data["seg_timings"]

    fps = int(profile["structure"]["fps"])
    pad_frames = int(profile["structure"].get("pad_frames", 8))
    patch_list: list[str] = []
    if patch_segs:
        patch_list = list(dict.fromkeys(patch_segs))
    elif patch_seg:
        patch_list = [patch_seg]
    is_patch = bool(patch_list)
    avatar_segs = patch_list if is_patch else list(profile["structure"]["avatar_segs"])

    if dry_run:
        est_sec = sum((seg_timings[s]["end"] - seg_timings[s]["start"]) + 2 * pad_frames / fps for s in avatar_segs)
        est_cost = round(est_sec * 0.032, 3)
        print(f"[lipsync dry-run] {run_dir.name}: {len(avatar_segs)} anchors ({est_sec:.1f}s), est ~¥{est_cost}")
        return {"dry_run": True, "anchors": avatar_segs, "est_sec": round(est_sec, 2), "est_cost_cny": est_cost}

    voice_sha = compute_file_sha256(run_dir / "voice.wav")
    if not force and not is_patch and out_synced.is_file() and out_synced.stat().st_size > 1_000_000:
        prev_rh = json.loads((run_dir / "rh_summary.json").read_text(encoding="utf-8")) if (run_dir / "rh_summary.json").is_file() else {}
        if not prev_rh.get("voice_sha256") or prev_rh.get("voice_sha256") == voice_sha:
            print(f"[lipsync] avatar_synced.mp4 already matches voice ({voice_sha}) in {run_dir.name}, skipping.", flush=True)
            return prev_rh

    set_step_status(run_dir, "lipsync", "running")
    t0 = time.perf_counter()
    try:
        avatar_base = build_rotated_avatar_base(run_dir, profile, rotation_idx=rotation_idx, force=force)
        api_key = load_env_key(RH_ENV, "RUNNINGHUB_API_KEY")
        webapp_id = profile["runninghub"]["webapp_id"]
        max_concurrent = int(profile["runninghub"].get("max_concurrent", 2))

        status_before = rh_post("/uc/openapi/accountStatus", {"apikey": api_key})
        cap = cv2.VideoCapture(str(avatar_base))
        total_v_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

        with wave.open(str(run_dir / "voice.wav"), "rb") as wf:
            ch, sw, rate = wf.getnchannels(), wf.getsampwidth(), wf.getframerate()
            assert rate == SAMPLE_RATE and ch == 1 and sw == 2
            pcm = wf.readframes(wf.getnframes())
        samples_per_frame = SAMPLE_RATE // fps

        chunks_dir = run_dir / "rh_chunks"
        chunks_dir.mkdir(parents=True, exist_ok=True)
        chunks = []
        for idx, sid in enumerate(avatar_segs):
            st = seg_timings[sid]
            f0 = max(0, int(math.floor(st["start"] * fps)) - pad_frames)
            f1 = min(total_v_frames, int(math.ceil(st["end"] * fps)) + pad_frames)
            nf = f1 - f0
            c_mp4 = chunks_dir / f"chunk_{idx+1}_{sid}_in.mp4"
            c_wav = chunks_dir / f"chunk_{idx+1}_{sid}_in.wav"
            c_out = chunks_dir / f"chunk_{idx+1}_{sid}_out.mp4"

            if force or (sid in patch_list) or not (c_out.is_file() and c_out.stat().st_size > 10000):
                s0, s1 = f0 * samples_per_frame * sw * ch, f1 * samples_per_frame * sw * ch
                slice_pcm = pcm[s0:s1]
                if len(slice_pcm) < (s1 - s0):
                    slice_pcm += b"\x00" * ((s1 - s0) - len(slice_pcm))
                with wave.open(str(c_wav), "wb") as owf:
                    owf.setnchannels(ch)
                    owf.setsampwidth(sw)
                    owf.setframerate(rate)
                    owf.writeframes(slice_pcm)

                proc = subprocess.Popen(
                    [
                        "ffmpeg", "-nostdin", "-y", "-v", "error",
                        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0",
                        "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", str(c_mp4),
                    ],
                    stdin=subprocess.PIPE,
                )
                cap.set(cv2.CAP_PROP_POS_FRAMES, f0)
                for _ in range(nf):
                    ret, fr = cap.read()
                    if not ret:
                        raise RuntimeError(f"Short read at frame {f0}")
                    proc.stdin.write(fr.tobytes())
                proc.stdin.close()
                assert proc.wait() == 0

            chunks.append({
                "seg_id": sid,
                "f0": f0,
                "f1": f1,
                "nf": nf,
                "dur": nf / float(fps),
                "in_mp4": str(c_mp4),
                "in_wav": str(c_wav),
                "out_mp4": str(c_out),
            })
        cap.release()

        total_money = _submit_and_download_chunks(
            api_key,
            webapp_id,
            max_concurrent,
            chunks,
            ledger_path=run_dir / "rh_tasks.json",
        )

        # Splice onto existing synced video (if patching) or onto avatar_base
        carrier_path = out_synced if (is_patch and out_synced.is_file()) else avatar_base
        tmp_synced = run_dir / "avatar_synced_tmp.mp4"
        cap_carrier = cv2.VideoCapture(str(carrier_path))
        carrier_frames = int(cap_carrier.get(cv2.CAP_PROP_FRAME_COUNT))
        chunks_sorted = sorted(chunks, key=lambda c: c["f0"])

        proc = subprocess.Popen(
            [
                "ffmpeg", "-nostdin", "-y", "-v", "error",
                "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0",
                "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", str(tmp_synced),
            ],
            stdin=subprocess.PIPE,
        )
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

        status_after = rh_post("/uc/openapi/accountStatus", {"apikey": api_key})
        prev_rh = json.loads((run_dir / "rh_summary.json").read_text(encoding="utf-8")) if (run_dir / "rh_summary.json").is_file() else {}
        cum_money = round(float(prev_rh.get("total_consumeMoney", 0.0)) + total_money, 4) if is_patch else total_money
        summary = {
            "elapsed_sec": round(time.perf_counter() - t0, 2),
            "voice_sha256": voice_sha,
            "patched_seg": patch_list[0] if len(patch_list) == 1 else None,
            "patched_segs": patch_list if is_patch else [],
            "anchors": avatar_segs,
            "balance_before": status_before.get("data", {}).get("remainMoney"),
            "balance_after": status_after.get("data", {}).get("remainMoney"),
            "last_consumeMoney": total_money,
            "total_consumeMoney": cum_money,
        }
        atomic_write_json(run_dir / "rh_summary.json", summary)
        shutil.rmtree(chunks_dir, ignore_errors=True)
        set_step_status(run_dir, "lipsync", "done", summary=summary, cost_update={"runninghub_actual": cum_money})
        print(f"[lipsync DONE] ¥{total_money:.3f} (cum ¥{cum_money:.3f}, bal ¥{summary['balance_after']})", flush=True)
        return summary
    except Exception as e:
        set_step_status(run_dir, "lipsync", "failed", error=str(e))
        raise


def main() -> None:
    ap = argparse.ArgumentParser(description="Run v4 Lipsync step (Base rotation + Sparse 5-anchor LatentSync)")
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
