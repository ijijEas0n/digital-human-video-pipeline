#!/usr/bin/env python3
"""v3 Sparse LatentSync 1.6 for 4:6 layout:
Syncs the 5 fixed structural anchor segments (seg_01, seg_04, seg_07, seg_10, seg_13)
= Open + Point1 + Point2 + Point3 + Close (~36-40% of body)."""
import json
import math
import os
import pathlib
import shutil
import subprocess
import time
import urllib.request
import wave

import cv2
import numpy as np

os.environ.pop("ALL_PROXY", None)
os.environ.pop("all_proxy", None)

WORK_DIR = pathlib.Path("/Users/eason/dsh_cache/pipeline/assemble/v3")
CHUNKS_DIR = WORK_DIR / "rh_chunks"
RH_ENV = pathlib.Path.home() / ".config/runninghub/.env"
WEBAPP_ID = "1979966169551638530"
FPS = 25
SAMPLE_RATE = 44100
SAMPLES_PER_FRAME = SAMPLE_RATE // FPS  # 1764 exact
PAD_FRAMES = 8  # 0.32s safety pad into adjacent broll/cta
AVATAR_SEGS = ["seg_01", "seg_04", "seg_07", "seg_10", "seg_13"]
MAX_CONCURRENT = 2


def load_rh_key() -> str:
    for line in RH_ENV.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if line.startswith("RUNNINGHUB_API_KEY="):
            return line.split("=", 1)[1].strip().strip("\"'")
    raise RuntimeError("RUNNINGHUB_API_KEY not found")


def rh_post(path: str, body: dict, timeout: int = 60) -> dict:
    req = urllib.request.Request(
        "https://www.runninghub.cn" + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def upload_file(api_key: str, file_path: pathlib.Path, file_type: str) -> str:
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
            timeout=300,
        )
        res = json.loads(res_raw)
        if res.get("code") == 0 and res.get("data", {}).get("fileName"):
            print(f"  Uploaded {file_path.name} ({ft}) -> {res['data']['fileName']}", flush=True)
            return res["data"]["fileName"]
    raise RuntimeError(f"Failed to upload {file_path}")


def prepare_sparse_chunks():
    CHUNKS_DIR.mkdir(parents=True, exist_ok=True)
    subs_data = json.loads((WORK_DIR / "subtitles_aligned.json").read_text(encoding="utf-8"))
    seg_timings = subs_data["seg_timings"]

    avatar_base = WORK_DIR / "avatar_base.mp4"
    voice_wav = WORK_DIR / "voice.wav"

    cap = cv2.VideoCapture(str(avatar_base))
    total_v_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    with wave.open(str(voice_wav), "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        rate = wf.getframerate()
        assert rate == SAMPLE_RATE and ch == 1 and sw == 2
        pcm = wf.readframes(wf.getnframes())

    chunks = []
    for idx, sid in enumerate(AVATAR_SEGS):
        st = seg_timings[sid]
        f0 = max(0, int(math.floor(st["start"] * FPS)) - PAD_FRAMES)
        f1 = min(total_v_frames, int(math.ceil(st["end"] * FPS)) + PAD_FRAMES)
        nf = f1 - f0
        dur = nf / float(FPS)

        c_mp4 = CHUNKS_DIR / f"chunk_{idx+1}_{sid}_in.mp4"
        c_wav = CHUNKS_DIR / f"chunk_{idx+1}_{sid}_in.wav"

        s0 = f0 * SAMPLES_PER_FRAME * sw * ch
        s1 = f1 * SAMPLES_PER_FRAME * sw * ch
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
                "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(FPS), "-i", "pipe:0",
                "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
                str(c_mp4),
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
            "idx": idx + 1,
            "seg_id": sid,
            "f0": f0,
            "f1": f1,
            "nf": nf,
            "dur": dur,
            "in_mp4": str(c_mp4),
            "in_wav": str(c_wav),
            "out_mp4": str(CHUNKS_DIR / f"chunk_{idx+1}_{sid}_out.mp4"),
        })
        print(f"Prepared chunk {idx+1} ({sid}): frames [{f0}, {f1}) ({nf}f = {dur:.2f}s)", flush=True)

    cap.release()
    return chunks, total_v_frames, w, h


def assemble_sparse_synced(chunks, total_v_frames: int, w: int, h: int):
    avatar_base = WORK_DIR / "avatar_base.mp4"
    out_synced = WORK_DIR / "avatar_synced.mp4"

    chunks_sorted = sorted(chunks, key=lambda c: c["f0"])
    cap_base = cv2.VideoCapture(str(avatar_base))

    proc = subprocess.Popen(
        [
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(FPS), "-i", "pipe:0",
            "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
            str(out_synced),
        ],
        stdin=subprocess.PIPE,
    )

    cur = 0
    for c in chunks_sorted:
        if c["f0"] > cur:
            cap_base.set(cv2.CAP_PROP_POS_FRAMES, cur)
            for _ in range(c["f0"] - cur):
                ret, fr = cap_base.read()
                if not ret:
                    fr = np.zeros((h, w, 3), dtype=np.uint8)
                proc.stdin.write(fr.tobytes())
            cur = c["f0"]

        nf = c["nf"]
        cap_c = cv2.VideoCapture(c["out_mp4"])
        cw = int(cap_c.get(cv2.CAP_PROP_FRAME_WIDTH))
        ch = int(cap_c.get(cv2.CAP_PROP_FRAME_HEIGHT))
        last_fr = None
        got = 0
        for _ in range(nf):
            ret, fr = cap_c.read()
            if ret:
                if (cw, ch) != (w, h):
                    fr = cv2.resize(fr, (w, h), interpolation=cv2.INTER_LINEAR)
                last_fr = fr
                got += 1
            elif last_fr is None:
                last_fr = np.zeros((h, w, 3), dtype=np.uint8)
            proc.stdin.write(last_fr.tobytes())
            cur += 1
        cap_c.release()
        print(f"  Spliced synced {c['seg_id']} [{c['f0']}, {c['f1']}): read={got}/{nf} frames", flush=True)

    if cur < total_v_frames:
        cap_base.set(cv2.CAP_PROP_POS_FRAMES, cur)
        while cur < total_v_frames:
            ret, fr = cap_base.read()
            if not ret:
                break
            proc.stdin.write(fr.tobytes())
            cur += 1

    cap_base.release()
    proc.stdin.close()
    assert proc.wait() == 0
    print(f"Assembled {out_synced}: {cur} total frames ({cur/FPS:.2f}s)", flush=True)


def main():
    t0 = time.perf_counter()
    api_key = load_rh_key()
    status_before = rh_post("/uc/openapi/accountStatus", {"apikey": api_key})
    print("Account before:", json.dumps(status_before, ensure_ascii=False), flush=True)

    chunks, total_v_frames, w, h = prepare_sparse_chunks()

    for c in chunks:
        if pathlib.Path(c["out_mp4"]).is_file() and pathlib.Path(c["out_mp4"]).stat().st_size > 10000:
            continue
        c["vid_name"] = upload_file(api_key, pathlib.Path(c["in_mp4"]), "video")
        c["aud_name"] = upload_file(api_key, pathlib.Path(c["in_wav"]), "audio")

    pending = [c for c in chunks if not (pathlib.Path(c["out_mp4"]).is_file() and pathlib.Path(c["out_mp4"]).stat().st_size > 10000)]
    active = []

    while pending or active:
        while pending and len(active) < MAX_CONCURRENT:
            c = pending[0]
            read_dur = math.ceil(c["dur"]) + 1
            nodes = [
                {"nodeId": "40", "fieldName": "video", "fieldValue": c["vid_name"]},
                {"nodeId": "71", "fieldName": "int", "fieldValue": str(read_dur)},
                {"nodeId": "83", "fieldName": "value", "fieldValue": "1"},
                {"nodeId": "79", "fieldName": "audio", "fieldValue": c["aud_name"]},
            ]
            run_res = rh_post("/task/openapi/ai-app/run", {"webappId": WEBAPP_ID, "apiKey": api_key, "nodeInfoList": nodes})
            if run_res.get("code") == 0 and run_res.get("data", {}).get("taskId"):
                c["taskId"] = run_res["data"]["taskId"]
                c["submit_t"] = time.perf_counter()
                pending.pop(0)
                active.append(c)
                print(f"Submitted {c['seg_id']} ({c['dur']:.2f}s, node71={read_dur}) -> taskId={c['taskId']}", flush=True)
            else:
                print(f"Submit deferred/retrying: {run_res}", flush=True)
                if not active:
                    raise RuntimeError(f"Submit failed: {run_res}")
                break

        if not active:
            break

        time.sleep(15)
        still_active = []
        for c in active:
            st = rh_post("/task/openapi/status", {"apiKey": api_key, "taskId": c["taskId"]})
            state = st.get("data")
            dt = time.perf_counter() - c["submit_t"]
            print(f"  [{c['seg_id']} @ {dt:.0f}s] status={state}", flush=True)
            if state in ("RUNNING", "QUEUED", "CREATE", "INIT"):
                still_active.append(c)
            elif state == "SUCCESS":
                out_res = rh_post("/task/openapi/outputs", {"apiKey": api_key, "taskId": c["taskId"]})
                data_list = out_res.get("data") or []
                mp4_item = next(
                    (d for d in data_list if str(d.get("fileType", "")).lower() == "mp4" or str(d.get("fileUrl", "")).endswith(".mp4")),
                    data_list[0],
                )
                subprocess.run(["curl", "-s", "-L", "-o", c["out_mp4"], mp4_item["fileUrl"]], check=True, timeout=300)
                c["consumeMoney"] = mp4_item.get("consumeMoney")
                c["taskCostTime"] = mp4_item.get("taskCostTime")
                print(f"  [{c['seg_id']} DONE] cost={c['consumeMoney']} rh_time={c['taskCostTime']}s", flush=True)
            else:
                out_err = rh_post("/task/openapi/outputs", {"apiKey": api_key, "taskId": c["taskId"]})
                raise RuntimeError(f"{c['seg_id']} FAILED: {out_err}")
        active = still_active

    assemble_sparse_synced(chunks, total_v_frames, w, h)
    status_after = rh_post("/uc/openapi/accountStatus", {"apikey": api_key})

    total_money = sum(float(c.get("consumeMoney") or 0.0) for c in chunks)
    summary = {
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "balance_before": status_before.get("data", {}).get("remainMoney"),
        "balance_after": status_after.get("data", {}).get("remainMoney"),
        "total_consumeMoney": round(total_money, 4),
        "chunks": [
            {k: c.get(k) for k in ("idx", "seg_id", "f0", "f1", "nf", "dur", "taskId", "consumeMoney", "taskCostTime")}
            for c in chunks
        ],
    }
    (WORK_DIR / "rh_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.rmtree(CHUNKS_DIR, ignore_errors=True)
    print("ALL V3 CHUNKS DONE:", json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
