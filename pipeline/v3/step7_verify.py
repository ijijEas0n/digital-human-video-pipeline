#!/usr/bin/env python3
"""v3 Verify & Export to ~/Desktop/保研成片_v3_视频号.mp4"""
import json
import os
import pathlib
import shutil
import subprocess
import cv2
import numpy as np

WORK_DIR = pathlib.Path("/Users/eason/dsh_cache/pipeline/assemble/v3")
TIMELINE_PATH = WORK_DIR / "timeline.json"
FINAL_MP4 = WORK_DIR / "final.mp4"
VOICE_WAV = WORK_DIR / "voice.wav"
CONTACT_JPG = WORK_DIR / "contact.jpg"


def ffprobe_json(path: pathlib.Path) -> dict:
    cmd = ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]
    return json.loads(subprocess.check_output(cmd, text=True))


def main():
    tl = json.loads(TIMELINE_PATH.read_text(encoding="utf-8"))
    v_info = ffprobe_json(VOICE_WAV)
    f_info = ffprobe_json(FINAL_MP4)

    voice_dur = float(v_info["format"]["duration"])
    final_dur = float(f_info["format"]["duration"])
    v_streams = [s for s in f_info["streams"] if s["codec_type"] == "video"]
    a_streams = [s for s in f_info["streams"] if s["codec_type"] == "audio"]
    assert len(v_streams) == 1 and len(a_streams) == 1

    vs, as_ = v_streams[0], a_streams[0]
    v_dur = float(vs.get("duration", final_dur))
    a_dur = float(as_.get("duration", final_dur))
    dur_diff = abs(final_dur - voice_dur)
    av_diff = abs(v_dur - a_dur)
    assert dur_diff <= 0.12, f"Duration mismatch: {dur_diff:.3f}s"
    assert av_diff <= 0.12, f"AV sync mismatch: {av_diff:.3f}s"

    subs = tl["subtitles"]
    for i, s in enumerate(subs):
        st, en, txt = float(s["start"]), float(s["end"]), s["text"]
        assert 0.0 <= st < en <= voice_dur + 0.05, f"Subtitle OOB: {s}"
        assert len(txt) <= 14, f"Subtitle > 14 chars: {txt}"
        if i > 0:
            assert float(subs[i - 1]["end"]) <= st + 1e-6, f"Subtitle overlap: {subs[i-1]} vs {s}"

    seen_src = set()
    for v in tl["visuals"]:
        src = os.path.expanduser(v["src"])
        assert os.path.isfile(src), f"Missing visual: {src}"
        assert src not in seen_src, f"Duplicate visual: {src}"
        seen_src.add(src)
        assert float(v["start"]) < float(v["end"]) <= voice_dur + 0.05

    cap = cv2.VideoCapture(str(FINAL_MP4))
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    indices = [int(round(i * (total_frames - 1) / 11.0)) for i in range(12)]
    cell_w, cell_h = 360, 640
    grid = np.zeros((cell_h * 3, cell_w * 4, 3), dtype=np.uint8)
    for k, fidx in enumerate(indices):
        cap.set(cv2.CAP_PROP_POS_FRAMES, fidx)
        ret, frame = cap.read()
        if not ret:
            continue
        thumb = cv2.resize(frame, (cell_w, cell_h), interpolation=cv2.INTER_AREA)
        t_sec = fidx / fps
        cv2.rectangle(thumb, (6, 6), (138, 36), (0, 0, 0), -1)
        cv2.putText(thumb, f"t={t_sec:5.1f}s", (12, 29), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        r, c = divmod(k, 4)
        grid[r * cell_h:(r + 1) * cell_h, c * cell_w:(c + 1) * cell_w] = thumb
    cap.release()
    cv2.imwrite(str(CONTACT_JPG), grid, [cv2.IMWRITE_JPEG_QUALITY, 90])

    desktop_path = pathlib.Path.home() / "Desktop" / "保研成片_v3_视频号.mp4"
    shutil.copy2(FINAL_MP4, desktop_path)

    report = {
        "voice_dur": round(voice_dur, 3),
        "final_dur": round(final_dur, 3),
        "video_dur": round(v_dur, 3),
        "audio_dur": round(a_dur, 3),
        "dur_diff": round(dur_diff, 4),
        "av_diff": round(av_diff, 4),
        "video_res": f"{vs['width']}x{vs['height']}",
        "video_fps": vs["r_frame_rate"],
        "video_codec": vs["codec_name"],
        "audio_codec": as_["codec_name"],
        "subtitles_count": len(subs),
        "visuals_count": len(tl["visuals"]),
        "bgm": tl["audio"]["bgm"],
        "contact_jpg": str(CONTACT_JPG),
        "desktop_path": str(desktop_path),
        "final_size_mb": round(FINAL_MP4.stat().st_size / (1024 * 1024), 2),
    }
    (WORK_DIR / "verify_result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
