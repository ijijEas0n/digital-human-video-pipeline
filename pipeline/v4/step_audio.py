#!/usr/bin/env python3
"""Step 3 (Phase A): MiniMax TTS (zero voice_modify) + FredTalk clear mastering + Whisper align + Audio QA."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import time
import urllib.request
import wave
from typing import Any

import numpy as np

from .common import (
    analyze_wav_metrics,
    clear_proxy_env,
    load_env_key,
    load_profile,
    load_voice_preset,
    normalize_tts_text,
    set_step_status,
    validate_script_dict,
)

MINIMAX_ENV = pathlib.Path.home() / ".config/minimax/.env"
WHISPER_ALIGN_SCRIPT = pathlib.Path(__file__).resolve().parent / "whisper_align.py"

# Common ASR mispronunciations that indicate TTS number reading failure
MISREAD_PATTERNS = [
    ("九百八十五", "985 误读为「九百八十五」"),
    ("二百一十一", "211 误读为「二百一十一」"),
]


def synth_paragraph_minimax(
    api_key: str,
    voice_preset: dict[str, Any],
    tts_text: str,
    speed: float,
    raw_wav: pathlib.Path,
    mas_wav: pathlib.Path,
) -> dict[str, Any]:
    clear_proxy_env()
    payload: dict[str, Any] = {
        "model": voice_preset["model"],
        "text": tts_text,
        "stream": False,
        "language_boost": voice_preset.get("language_boost", "Chinese"),
        "voice_setting": {
            "voice_id": voice_preset["voice_id"],
            "speed": speed,
            "vol": float(voice_preset.get("vol", 1.0)),
            "pitch": int(voice_preset.get("pitch", 0)),
        },
        "audio_setting": voice_preset.get(
            "audio_setting",
            {"sample_rate": 44100, "bitrate": 256000, "format": "wav", "channel": 1},
        ),
        "output_format": "hex",
    }
    # CRITICAL RED LINE: never attach voice_modify (cuts 6-14kHz by 12dB!)
    req = urllib.request.Request(
        "https://api.minimaxi.com/v1/t2a_v2",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    last_err = None
    res = None
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            break
        except Exception as e:
            last_err = e
            time.sleep(2 * attempt)
    if res is None:
        raise RuntimeError(f"MiniMax API failed after 3 attempts: {last_err}")

    br = res.get("base_resp", {})
    if br.get("status_code") != 0:
        raise RuntimeError(f"MiniMax error: {br}")

    raw_wav.write_bytes(bytes.fromhex(res["data"]["audio"]))
    af = voice_preset["mastering_ffmpeg_af"]
    sr = int(payload["audio_setting"]["sample_rate"])
    ch = int(payload["audio_setting"]["channel"])
    subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(raw_wav), "-af", af, "-ar", str(sr), "-ac", str(ch), str(mas_wav)],
        check=True,
    )
    chars = int(res.get("extra_info", {}).get("usage_characters", len(tts_text)))
    with wave.open(str(mas_wav), "rb") as wf:
        wch, wsw, wrate, wnf = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()
    return {
        "wav": str(mas_wav),
        "nframes": wnf,
        "framerate": wrate,
        "nchannels": wch,
        "sampwidth": wsw,
        "duration": round(wnf / float(wrate), 4),
        "usage_characters": chars,
    }


def _trim_silence_to_fit(wav_path: pathlib.Path, target_max_frames: int) -> None:
    """Safely trim leading/trailing silence (never touching speech) to preserve downstream start frame."""
    with wave.open(str(wav_path), "rb") as wf:
        sr, ch, sw = wf.getframerate(), wf.getnchannels(), wf.getsampwidth()
        x = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).copy()
    if len(x) <= target_max_frames:
        return
    need_trim = len(x) - target_max_frames
    thr = int(32768 * (10 ** (-45 / 20)))
    nz = np.where(np.abs(x) > thr)[0]
    if len(nz) == 0:
        return
    avail_lead = max(0, int(nz[0]) - int(0.03 * sr))
    avail_trail = max(0, int(len(x) - 1 - nz[-1]) - int(0.025 * sr))
    if avail_lead + avail_trail < need_trim:
        return  # Do not clip speech; caller will recompute timeline
    cut_lead = min(avail_lead, need_trim // 3)
    cut_trail = min(avail_trail, need_trim - cut_lead)
    cut_lead = min(avail_lead, need_trim - cut_trail)
    trimmed = x[cut_lead : len(x) - cut_trail].copy()
    fade_n = min(int(0.005 * sr), len(trimmed) // 4)
    if fade_n > 1:
        trimmed[:fade_n] = np.round(trimmed[:fade_n] * np.linspace(0.0, 1.0, fade_n)).astype(np.int16)
        trimmed[-fade_n:] = np.round(trimmed[-fade_n:] * np.linspace(1.0, 0.0, fade_n)).astype(np.int16)
    with wave.open(str(wav_path), "wb") as owf:
        owf.setnchannels(ch)
        owf.setsampwidth(sw)
        owf.setframerate(sr)
        owf.writeframes(trimmed.tobytes())


def build_audio_qa(run_dir: pathlib.Path, voice_meta: dict[str, Any], aligned: dict[str, Any]) -> dict[str, Any]:
    report_by_pid = {r["para_id"]: r for r in aligned.get("report", [])}
    para_results = []
    warnings = []

    for p in voice_meta["paragraphs"]:
        pid = p["para_id"]
        pw = run_dir / "tts_paras" / f"{pid}.wav"
        m = analyze_wav_metrics(pw)
        ar = report_by_pid.get(pid, {})
        asr_text = ar.get("asr_text", "")
        p_warns = []

        if m["clips"] > 0:
            p_warns.append(f"削波 clips={m['clips']}")
        if not (-17.5 <= m["rms_db"] <= -14.2):
            p_warns.append(f"响度异常 rms={m['rms_db']}dB")
        if m["bands_db"]["low_80_250"] < -8.6:
            p_warns.append(f"低频偏薄 low={m['bands_db']['low_80_250']}dB（警惕假音/发飘）")
        if m["max_hf_spike"] > 0.78:
            p_warns.append(f"高频尖峰 spike={m['max_hf_spike']} @ {m['max_hf_spike_at_sec']}s（警惕劈音/电音）")
        for pat, desc in MISREAD_PATTERNS:
            if pat in asr_text:
                p_warns.append(desc)
        if float(ar.get("match_ratio", 1.0)) < 0.45:
            p_warns.append(f"Whisper 回译匹配度低 ({ar.get('match_ratio')})")

        for w in p_warns:
            warnings.append(f"{pid}: {w}")

        para_results.append({
            "para_id": pid,
            "start": p["start"],
            "end": p["end"],
            "metrics": m,
            "asr_text": asr_text,
            "match_ratio": ar.get("match_ratio"),
            "warnings": p_warns,
            "status": "warn" if p_warns else "ok",
        })

    voice_metrics = analyze_wav_metrics(run_dir / "voice.wav")
    qa = {
        "overall": "warn" if warnings else "pass",
        "warnings": warnings,
        "voice_metrics": voice_metrics,
        "paragraphs": para_results,
    }
    (run_dir / "audio_qa.json").write_text(json.dumps(qa, ensure_ascii=False, indent=2), encoding="utf-8")
    return qa


def run_audio_step(
    run_dir: pathlib.Path,
    profile: dict[str, Any],
    force: bool = False,
    reroll_para: int | None = None,
    lock_downstream: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    script_path = run_dir / "script.json"
    if not script_path.is_file():
        raise FileNotFoundError(f"Missing {script_path}")

    script = json.loads(script_path.read_text(encoding="utf-8"))
    val_errs = validate_script_dict(script, profile)
    if val_errs:
        set_step_status(run_dir, "script", "failed", error="; ".join(val_errs))
        raise ValueError("Script validation failed:\n  - " + "\n  - ".join(val_errs))
    set_step_status(run_dir, "script", "done", summary={"title": script["title_recommended"]})

    voice_preset = load_voice_preset(profile)
    pron_map = voice_preset.get("tts_pronunciation_map", {})
    para_specs = profile["structure"]["paragraphs"]
    seg_by_id = {s["id"]: s for s in script["segments"]}
    para_gap_sec = float(voice_preset.get("para_gap_sec", 0.16))

    # Build sanitized paragraph texts
    para_texts = []
    for ps in para_specs:
        raw_joined = "".join(seg_by_id[sid]["text"] for sid in ps["seg_ids"])
        tts_text = normalize_tts_text(raw_joined, pron_map)
        para_texts.append({**ps, "raw_text": raw_joined, "tts_text": tts_text})

    total_chars_est = sum(len(p["tts_text"]) for p in para_texts)
    if dry_run:
        est_cost = round(total_chars_est / 1000.0 * 0.2, 3)
        print(f"[audio dry-run] {run_dir.name}: {total_chars_est} chars, est ~¥{est_cost}")
        for p in para_texts:
            print(f"  {p['para_id']} (sp={p['speed']}): {p['tts_text']}")
        return {"dry_run": True, "chars": total_chars_est, "est_cost_cny": est_cost}

    voice_meta_path = run_dir / "voice_meta.json"
    aligned_path = run_dir / "subtitles_aligned.json"
    qa_path = run_dir / "audio_qa.json"
    if not force and reroll_para is None and voice_meta_path.is_file() and aligned_path.is_file() and qa_path.is_file():
        print(f"[audio] Already completed in {run_dir.name}, skipping (use --force to regenerate).", flush=True)
        return json.loads(qa_path.read_text(encoding="utf-8"))

    set_step_status(run_dir, "audio", "running")
    t0 = time.perf_counter()
    try:
        api_key = load_env_key(MINIMAX_ENV, "MINIMAX_API_KEY")
        segs_dir = run_dir / "tts_paras"
        segs_dir.mkdir(parents=True, exist_ok=True)

        prev_meta = json.loads(voice_meta_path.read_text(encoding="utf-8")) if voice_meta_path.is_file() else None
        records = []
        total_chars = 0

        for idx, p in enumerate(para_texts, start=1):
            pid = p["para_id"]
            raw_wav = segs_dir / f"{pid}_raw.wav"
            mas_wav = segs_dir / f"{pid}.wav"
            need_synth = force or (not mas_wav.is_file()) or (reroll_para == idx)
            if need_synth:
                rec = synth_paragraph_minimax(api_key, voice_preset, p["tts_text"], float(p["speed"]), raw_wav, mas_wav)
                print(f"  [TTS {idx}/5] {pid} (sp={p['speed']}): {rec['duration']:.2f}s ({rec['usage_characters']} chars)", flush=True)
            else:
                with wave.open(str(mas_wav), "rb") as wf:
                    wch, wsw, wrate, wnf = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()
                rec = {
                    "wav": str(mas_wav),
                    "nframes": wnf,
                    "framerate": wrate,
                    "nchannels": wch,
                    "sampwidth": wsw,
                    "duration": round(wnf / float(wrate), 4),
                    "usage_characters": len(p["tts_text"]),
                }
                print(f"  [TTS {idx}/5] {pid} reused ({rec['duration']:.2f}s)", flush=True)

            # Optional downstream frame-lock when re-rolling a single paragraph
            if lock_downstream and reroll_para == idx and prev_meta and idx < len(para_texts):
                next_start_sec = float(prev_meta["paragraphs"][idx]["start"])
                cur_start_sec = float(prev_meta["paragraphs"][idx - 1]["start"])
                slot_frames = int(round((next_start_sec - cur_start_sec) * rec["framerate"]))
                min_gap_frames = int(round(0.08 * rec["framerate"]))
                _trim_silence_to_fit(mas_wav, slot_frames - min_gap_frames)
                with wave.open(str(mas_wav), "rb") as wf:
                    rec["nframes"] = wf.getnframes()
                    rec["duration"] = round(rec["nframes"] / float(rec["framerate"]), 4)

            total_chars += rec["usage_characters"]
            records.append({**p, **rec})

        # Concatenate voice.wav (supporting locked downstream frame starts)
        sr, ch, sw = records[0]["framerate"], records[0]["nchannels"], records[0]["sampwidth"]
        default_gap_frames = int(round(para_gap_sec * sr))
        voice_wav = run_dir / "voice.wav"
        cur_frame = 0
        para_timeline = []
        with wave.open(str(voice_wav), "wb") as owf:
            owf.setnchannels(ch)
            owf.setsampwidth(sw)
            owf.setframerate(sr)
            for i, rec in enumerate(records):
                with wave.open(rec["wav"], "rb") as iwf:
                    owf.writeframes(iwf.readframes(iwf.getnframes()))
                st = cur_frame / float(sr)
                cur_frame += rec["nframes"]
                en = cur_frame / float(sr)
                para_timeline.append({
                    "para_id": rec["para_id"],
                    "seg_ids": rec["seg_ids"],
                    "speed": rec["speed"],
                    "start": round(st, 4),
                    "end": round(en, 4),
                    "duration": round(en - st, 4),
                    "usage_characters": rec["usage_characters"],
                })
                if i < len(records) - 1:
                    gf = default_gap_frames
                    if lock_downstream and reroll_para == (i + 1) and prev_meta:
                        target_next = int(round(float(prev_meta["paragraphs"][i + 1]["start"]) * sr))
                        if target_next - cur_frame >= int(0.06 * sr):
                            gf = target_next - cur_frame
                    owf.writeframes(b"\x00" * (gf * ch * sw))
                    cur_frame += gf

        total_dur = cur_frame / float(sr)
        voice_meta = {
            "voice_wav": str(voice_wav),
            "total_duration": round(total_dur, 4),
            "para_gap_sec": para_gap_sec,
            "total_usage_characters": total_chars,
            "voice_preset_version": voice_preset.get("version", "v4_fred_clear"),
            "voice_id": voice_preset["voice_id"],
            "elapsed_sec": round(time.perf_counter() - t0, 2),
            "paragraphs": para_timeline,
        }
        voice_meta_path.write_text(json.dumps(voice_meta, ensure_ascii=False, indent=2), encoding="utf-8")

        # Run offline faster-whisper small alignment
        whisper_py = profile["paths"]["venv_audio_python"]
        env = os.environ.copy()
        env["HF_HUB_OFFLINE"] = "1"
        env.pop("ALL_PROXY", None)
        env.pop("all_proxy", None)
        subprocess.run([whisper_py, "-u", str(WHISPER_ALIGN_SCRIPT), "--run-dir", str(run_dir)], check=True, env=env)

        aligned = json.loads(aligned_path.read_text(encoding="utf-8"))
        qa = build_audio_qa(run_dir, voice_meta, aligned)

        est_cost = round(total_chars / 1000.0 * 0.2, 4)
        status = "waiting_review" if qa["overall"] == "warn" else "done"
        set_step_status(
            run_dir,
            "audio",
            status,
            summary={
                "duration_sec": round(total_dur, 2),
                "rms_db": qa["voice_metrics"]["rms_db"],
                "peak_db": qa["voice_metrics"]["peak_db"],
                "qa_overall": qa["overall"],
                "warnings": qa["warnings"],
            },
            cost_update={"minimax_est": est_cost},
        )
        print(f"[audio DONE] {total_dur:.2f}s | RMS={qa['voice_metrics']['rms_db']}dB | QA={qa['overall']} ({len(qa['warnings'])} warns)", flush=True)
        return qa
    except Exception as e:
        set_step_status(run_dir, "audio", "failed", error=str(e))
        raise


def main() -> None:
    ap = argparse.ArgumentParser(description="Run v4 Audio step (TTS + Mastering + Whisper Align + QA)")
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--profile", default=None)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--reroll-para", type=int, default=None, help="Re-roll only paragraph 1..5")
    ap.add_argument("--lock-downstream", action="store_true", help="Keep downstream paragraph start frames locked")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    profile = load_profile(args.profile)
    run_audio_step(
        pathlib.Path(args.run_dir),
        profile,
        force=args.force,
        reroll_para=args.reroll_para,
        lock_downstream=args.lock_downstream,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
