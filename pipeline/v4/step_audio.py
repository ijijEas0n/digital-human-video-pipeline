#!/usr/bin/env python3
"""Step 3 (Phase A): MiniMax TTS (zero voice_modify) + FredTalk clear mastering + Whisper align + Audio QA."""
from __future__ import annotations

import argparse
import hashlib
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
    atomic_write_json,
    clear_proxy_env,
    compute_script_hash,
    load_env_key,
    load_profile,
    load_voice_preset,
    normalize_tts_text,
    set_step_status,
    validate_script_dict,
)
from .runtime_paths import get_hf_cache_dir, require_provider_key
from .script_structure import resolve_script_structure
from .studio_config import load_studio_settings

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


def fit_paragraph_to_slot(
    wav_path: pathlib.Path,
    slot_frames: int,
    sr: int,
    min_gap_sec: float = 0.08,
    max_atempo_ratio: float = 1.08,
    allow_atempo: bool = True,
) -> dict[str, Any]:
    """Deterministically lock paragraph length into an existing slot without clipping speech.

    Returns a structured report with mode:
      - 'direct_fit': fits after safe silence trim only (0.0000s downstream drift)
      - 'atempo_fit': exceeds slot by <= max_atempo_ratio; fitted with FFmpeg atempo + explicit caveat
      - 'overflow_recompute_required': exceeds max_atempo_ratio; caller must NOT silently misalign
    """
    with wave.open(str(wav_path), "rb") as wf:
        w_sr, ch, sw = wf.getframerate(), wf.getnchannels(), wf.getsampwidth()
        x = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).copy()
    assert w_sr == sr
    orig_frames = len(x)
    min_gap_frames = int(round(min_gap_sec * sr))
    target_max_frames = max(int(0.25 * sr), slot_frames - min_gap_frames)

    if orig_frames <= target_max_frames:
        return {
            "mode": "direct_fit",
            "locked": True,
            "orig_sec": round(orig_frames / float(sr), 4),
            "final_sec": round(orig_frames / float(sr), 4),
            "slot_sec": round(slot_frames / float(sr), 4),
            "atempo_ratio": 1.0,
            "quality_caveat": None,
            "needs_downstream_recompute": False,
        }

    # Step 1: Safe silence trim (never touching speech)
    thr = int(32768 * (10 ** (-45 / 20)))
    nz = np.where(np.abs(x) > thr)[0]
    trimmed = x
    if len(nz) > 0:
        avail_lead = max(0, int(nz[0]) - int(0.03 * sr))
        avail_trail = max(0, int(len(x) - 1 - nz[-1]) - int(0.025 * sr))
        need_trim = orig_frames - target_max_frames
        if avail_lead + avail_trail >= need_trim:
            cut_lead = min(avail_lead, need_trim // 3)
            cut_trail = min(avail_trail, need_trim - cut_lead)
            cut_lead = min(avail_lead, need_trim - cut_trail)
            trimmed = x[cut_lead : len(x) - cut_trail].copy()
        elif avail_lead + avail_trail > 0:
            trimmed = x[avail_lead : len(x) - avail_trail].copy()

        fade_n = min(int(0.005 * sr), len(trimmed) // 4)
        if fade_n > 1:
            trimmed[:fade_n] = np.round(trimmed[:fade_n] * np.linspace(0.0, 1.0, fade_n)).astype(np.int16)
            trimmed[-fade_n:] = np.round(trimmed[-fade_n:] * np.linspace(1.0, 0.0, fade_n)).astype(np.int16)

    if len(trimmed) <= target_max_frames:
        with wave.open(str(wav_path), "wb") as owf:
            owf.setnchannels(ch)
            owf.setsampwidth(sw)
            owf.setframerate(sr)
            owf.writeframes(trimmed.tobytes())
        return {
            "mode": "direct_fit",
            "locked": True,
            "orig_sec": round(orig_frames / float(sr), 4),
            "final_sec": round(len(trimmed) / float(sr), 4),
            "slot_sec": round(slot_frames / float(sr), 4),
            "atempo_ratio": 1.0,
            "quality_caveat": None,
            "needs_downstream_recompute": False,
        }

    # Step 2: Check overflow ratio against max_atempo_ratio (e.g. 1.08)
    need_ratio = len(trimmed) / float(target_max_frames)
    if allow_atempo and need_ratio <= max_atempo_ratio:
        tmp_in = wav_path.with_suffix(".trim_tmp.wav")
        tmp_out = wav_path.with_suffix(".atempo_tmp.wav")
        try:
            with wave.open(str(tmp_in), "wb") as owf:
                owf.setnchannels(ch)
                owf.setsampwidth(sw)
                owf.setframerate(sr)
                owf.writeframes(trimmed.tobytes())
            # Slight safety margin (+0.003) so rounding never exceeds target_max_frames
            ratio = min(max_atempo_ratio, round(need_ratio + 0.003, 5))
            subprocess.run(
                ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(tmp_in), "-af", f"atempo={ratio:.5f}", "-ar", str(sr), "-ac", str(ch), str(tmp_out)],
                check=True,
            )
            with wave.open(str(tmp_out), "rb") as wf:
                out_x = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
            if len(out_x) <= target_max_frames:
                tmp_out.replace(wav_path)
                return {
                    "mode": "atempo_fit",
                    "locked": True,
                    "orig_sec": round(orig_frames / float(sr), 4),
                    "final_sec": round(len(out_x) / float(sr), 4),
                    "slot_sec": round(slot_frames / float(sr), 4),
                    "atempo_ratio": ratio,
                    "quality_caveat": f"新配音略长，已按 {ratio:.3f}x 轻微变速对齐时间轴，请在成片审核时重点核听本段自然度",
                    "needs_downstream_recompute": False,
                }
        finally:
            tmp_in.unlink(missing_ok=True)
            tmp_out.unlink(missing_ok=True)

    # Step 3: Exceeds reliable time-lock boundary -> explicit recompute required (never silent drift)
    return {
        "mode": "overflow_recompute_required",
        "locked": False,
        "orig_sec": round(orig_frames / float(sr), 4),
        "trimmed_sec": round(len(trimmed) / float(sr), 4),
        "slot_sec": round(slot_frames / float(sr), 4),
        "overflow_pct": round((need_ratio - 1.0) * 100.0, 2),
        "max_atempo_pct": round((max_atempo_ratio - 1.0) * 100.0, 1),
        "atempo_ratio": round(need_ratio, 4),
        "quality_caveat": f"新配音超出原时间槽 {(need_ratio - 1.0) * 100:.1f}%（上限 {(max_atempo_ratio - 1.0) * 100:.0f}%），强行变速会影响自然度，需重算后续口型锚点",
        "needs_downstream_recompute": True,
    }


def _trim_silence_to_fit(wav_path: pathlib.Path, target_max_frames: int) -> None:
    """Backward-compatible helper delegating to direct_fit."""
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
    fit_paragraph_to_slot(wav_path, target_max_frames + int(round(0.08 * sr)), sr, allow_atempo=False)


def evaluate_paragraph_qa(
    metrics: dict[str, Any],
    asr_text: str,
    match_ratio: float | None,
    qa_cfg: dict[str, Any] | None = None,
) -> tuple[list[str], list[str]]:
    """Classify paragraph audio diagnostics into (hard_defects, soft_hints) per Phase 0 empirical findings.

    Hard defects trigger bounded auto-heal or block before paid lipsync:
      - clipping (clips > 0)
      - severe loudness out-of-range (< -18.5 dB or > -13.5 dB)
      - ASR number misread (985 -> 九百八十五, 211 -> 二百一十一)
      - Whisper match_ratio < 0.45
      - dual-trigger spectral anomaly (low < -8.7 dB AND max_hf_spike > 0.82)
    Single-metric sibilant spikes or mild low-band dips are recorded as soft_hints ONLY (no false-positive block).
    """
    cfg = qa_cfg or load_studio_settings().get("audio_qa", {})
    hard: list[str] = []
    soft: list[str] = []

    clips = int(metrics.get("clips") or 0)
    rms = float(metrics.get("rms_db", -15.5))
    low = float((metrics.get("bands_db") or {}).get("low_80_250", -6.0))
    hf = float(metrics.get("max_hf_spike", 0.0))
    hf_at = metrics.get("max_hf_spike_at_sec", 0.0)

    if clips > 0:
        hard.append(f"音频削波 clips={clips}")
    if rms < float(cfg.get("hard_rms_min_db", -18.5)) or rms > float(cfg.get("hard_rms_max_db", -13.5)):
        hard.append(f"响度严重越界 rms={rms}dB")
    elif rms < float(cfg.get("soft_rms_min_db", -17.5)) or rms > float(cfg.get("soft_rms_max_db", -14.2)):
        soft.append(f"响度轻微偏离目标区 rms={rms}dB")

    for pat, desc in MISREAD_PATTERNS:
        if pat in (asr_text or ""):
            hard.append(desc)

    mr = 1.0 if match_ratio is None else float(match_ratio)
    if mr < float(cfg.get("hard_min_match_ratio", 0.45)):
        hard.append(f"语音回译匹配度过低 ({mr:.2f})")

    dual_low = low < float(cfg.get("dual_trigger_low_db", -8.7))
    dual_hf = hf > float(cfg.get("dual_trigger_hf_spike", 0.82))
    if dual_low and dual_hf:
        hard.append(f"低频偏薄且高频尖峰共振 low={low}dB / spike={hf} @ {hf_at}s（疑似假音/劈音）")
    else:
        if low < float(cfg.get("soft_low_db", -8.6)):
            soft.append(f"低频轻微偏薄 low={low}dB（建议成片听感复核）")
        if hf > float(cfg.get("soft_hf_spike", 0.78)):
            soft.append(f"高频瞬时偏亮 spike={hf} @ {hf_at}s（常见于齿音，建议成片听感复核）")

    return hard, soft


def build_audio_qa(run_dir: pathlib.Path, voice_meta: dict[str, Any], aligned: dict[str, Any]) -> dict[str, Any]:
    qa_cfg = load_studio_settings().get("audio_qa", {})
    report_by_pid = {r["para_id"]: r for r in aligned.get("report", [])}
    para_results = []
    hard_defects: list[str] = []
    soft_hints: list[str] = []

    for p in voice_meta["paragraphs"]:
        pid = p["para_id"]
        pw = run_dir / "tts_paras" / f"{pid}.wav"
        m = analyze_wav_metrics(pw)
        ar = report_by_pid.get(pid, {})
        asr_text = ar.get("asr_text", "")
        p_hard, p_soft = evaluate_paragraph_qa(m, asr_text, ar.get("match_ratio"), qa_cfg=qa_cfg)

        for w in p_hard:
            hard_defects.append(f"{pid}: {w}")
        for w in p_soft:
            soft_hints.append(f"{pid}: {w}")

        para_results.append({
            "para_id": pid,
            "start": p["start"],
            "end": p["end"],
            "metrics": m,
            "asr_text": asr_text,
            "match_ratio": ar.get("match_ratio"),
            "hard_defects": p_hard,
            "soft_hints": p_soft,
            "warnings": p_hard + p_soft,
            "status": "fail" if p_hard else ("soft_warn" if p_soft else "ok"),
        })

    # Cross-paragraph loudness consistency check for multi-paragraph / long videos (soft hint only)
    for idx in range(1, len(para_results)):
        prev_p = para_results[idx - 1]
        cur_p = para_results[idx]
        prev_rms = float((prev_p.get("metrics") or {}).get("rms_db", -15.5))
        cur_rms = float((cur_p.get("metrics") or {}).get("rms_db", -15.5))
        diff_db = abs(cur_rms - prev_rms)
        if diff_db > 1.8:
            hint = f"{cur_p['para_id']}: 与上段响度差异偏大 (Δ{diff_db:.1f}dB: {prev_rms}dB → {cur_rms}dB，建议成片复核衔接)"
            soft_hints.append(hint)
            cur_p["soft_hints"].append(hint)
            cur_p["warnings"].append(hint)
            if cur_p["status"] == "ok":
                cur_p["status"] = "soft_warn"

    voice_metrics = analyze_wav_metrics(run_dir / "voice.wav")
    if voice_metrics.get("clips", 0) > 0:
        hard_defects.append(f"voice.wav: 全片配音削波 clips={voice_metrics['clips']}")
    v_rms = float(voice_metrics.get("rms_db", -15.5))
    if v_rms < float(qa_cfg.get("hard_rms_min_db", -18.5)) or v_rms > float(qa_cfg.get("hard_rms_max_db", -13.5)):
        hard_defects.append(f"voice.wav: 全片响度严重越界 rms={v_rms}dB")

    overall = "fail" if hard_defects else ("soft_warn" if soft_hints else "pass")
    qa = {
        "schema_version": "v4.2_tiered",
        "overall": overall,
        "has_hard_defect": bool(hard_defects),
        "hard_defects": hard_defects,
        "soft_hints": soft_hints,
        "warnings": hard_defects + soft_hints,
        "voice_metrics": voice_metrics,
        "paragraphs": para_results,
    }
    atomic_write_json(run_dir / "audio_qa.json", qa)
    return qa


def run_audio_step(
    run_dir: pathlib.Path,
    profile: dict[str, Any],
    force: bool = False,
    reroll_para: int | None = None,
    reroll_paras: list[int] | None = None,
    lock_downstream: bool = False,
    allow_atempo: bool = True,
    speed_overrides: dict[int, float] | None = None,
    pron_overrides: dict[str, str] | None = None,
    auto_heal: bool = True,
    max_heal_retries: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    script_path = run_dir / "script.json"
    if not script_path.is_file():
        raise FileNotFoundError(f"Missing {script_path}")

    script = json.loads(script_path.read_text(encoding="utf-8"))
    val_errs = validate_script_dict(
        script,
        profile,
        allow_deleted_segments=bool(reroll_para is not None or reroll_paras or script.get("rework_deleted_segments")),
    )
    if val_errs:
        set_step_status(run_dir, "script", "failed", error="; ".join(val_errs))
        raise ValueError("Script validation failed:\n  - " + "\n  - ".join(val_errs))
    set_step_status(run_dir, "script", "done", summary={"title": script["title_recommended"]})

    settings = load_studio_settings()
    if max_heal_retries is None:
        max_heal_retries = int((settings.get("concurrency") or {}).get("max_audio_heal_retries", 2))
    tl_cfg = settings.get("time_lock") or {}
    min_gap_sec = float(tl_cfg.get("min_gap_sec", 0.08))
    max_atempo_ratio = float(tl_cfg.get("max_atempo_ratio", 1.08))

    voice_preset = load_voice_preset(profile)
    pron_map = dict(voice_preset.get("tts_pronunciation_map", {}))
    if pron_overrides:
        pron_map.update(pron_overrides)
    struct_resolved = resolve_script_structure(script, profile)
    para_specs = struct_resolved["paragraphs"]
    seg_by_id = {s["id"]: s for s in script["segments"]}
    para_gap_sec = float(voice_preset.get("para_gap_sec", 0.16))
    script_hash = compute_script_hash(script)

    reroll_set: set[int] = set(reroll_paras or [])
    if reroll_para is not None:
        reroll_set.add(int(reroll_para))

    # Build sanitized paragraph texts + deterministic per-paragraph audio hash (text + voice_id + model + speed)
    voice_id_cur = str(voice_preset.get("voice_id") or "")
    voice_model_cur = str(voice_preset.get("model") or "")
    para_texts = []
    for idx, ps in enumerate(para_specs, start=1):
        raw_joined = "".join(seg_by_id[sid]["text"] for sid in ps["seg_ids"])
        tts_text = normalize_tts_text(raw_joined, pron_map)
        sp = float((speed_overrides or {}).get(idx, ps["speed"]))
        p_sig = hashlib.sha256(
            json.dumps({"v": voice_id_cur, "m": voice_model_cur, "sp": round(sp, 3), "t": tts_text}, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]
        para_texts.append({**ps, "speed": sp, "raw_text": raw_joined, "tts_text": tts_text, "para_hash": p_sig})

    audio_fingerprint = hashlib.sha256(
        json.dumps(
            {
                "script_hash": script_hash,
                "voice_id": voice_id_cur,
                "voice_model": voice_model_cur,
                "para_gap_sec": para_gap_sec,
                "paras": [p["para_hash"] for p in para_texts],
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:16]

    total_chars_est = sum(len(p["tts_text"]) for p in para_texts)
    if dry_run:
        est_cost = round(total_chars_est / 1000.0 * 0.2, 3)
        print(f"[audio dry-run] {run_dir.name}: {total_chars_est} chars, est ~¥{est_cost}")
        for p in para_texts:
            print(f"  {p['para_id']} (sp={p['speed']}): {p['tts_text']}")
        return {"dry_run": True, "chars": total_chars_est, "est_cost_cny": est_cost, "script_hash": script_hash}

    voice_meta_path = run_dir / "voice_meta.json"
    aligned_path = run_dir / "subtitles_aligned.json"
    qa_path = run_dir / "audio_qa.json"
    if not force and not reroll_set and voice_meta_path.is_file() and aligned_path.is_file() and qa_path.is_file():
        existing_meta = json.loads(voice_meta_path.read_text(encoding="utf-8"))
        existing_qa = json.loads(qa_path.read_text(encoding="utf-8"))
        voice_matched = str(existing_meta.get("voice_id") or "") == voice_id_cur
        fp_matched = (
            existing_meta.get("audio_fingerprint") == audio_fingerprint
            if existing_meta.get("audio_fingerprint")
            else (existing_meta.get("script_hash") == script_hash and voice_matched)
        )
        if fp_matched and voice_matched and not existing_qa.get("has_hard_defect"):
            print(f"[audio] Fingerprint matched ({audio_fingerprint}) & QA clean in {run_dir.name}, skipping.", flush=True)
            return existing_qa

    set_step_status(run_dir, "audio", "running")
    t0 = time.perf_counter()
    try:
        api_key = require_provider_key("minimax")
        segs_dir = run_dir / "tts_paras"
        segs_dir.mkdir(parents=True, exist_ok=True)

        prev_meta = json.loads(voice_meta_path.read_text(encoding="utf-8")) if voice_meta_path.is_file() else None
        prev_para_by_id = {
            str(pp.get("para_id") or ""): pp
            for pp in ((prev_meta or {}).get("paragraphs") or [])
            if isinstance(pp, dict)
        }
        prev_script_same = bool(prev_meta and prev_meta.get("script_hash") == script_hash and str(prev_meta.get("voice_id") or "") == voice_id_cur)
        cum_chars = 0
        time_lock_reports: dict[str, dict[str, Any]] = {}

        def _assemble_and_align(target_synth: set[int]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
            nonlocal cum_chars
            records = []
            n_paras = len(para_texts)
            for idx, p in enumerate(para_texts, start=1):
                pid = p["para_id"]
                raw_wav = segs_dir / f"{pid}_raw.wav"
                mas_wav = segs_dir / f"{pid}.wav"
                prev_p = prev_para_by_id.get(pid) or {}
                prev_p_hash = prev_p.get("para_hash")
                if prev_p_hash:
                    para_cache_valid = (prev_p_hash == p["para_hash"]) and mas_wav.is_file()
                else:
                    # Legacy voice_meta without per-para hash: only safe to reuse when script_hash & voice_id match OR explicitly keeping untouched paras during reroll
                    para_cache_valid = mas_wav.is_file() and (prev_script_same or (bool(reroll_set) and idx not in reroll_set))
                need_synth = (idx in target_synth) or (not para_cache_valid)
                if need_synth:
                    rec = synth_paragraph_minimax(api_key, voice_preset, p["tts_text"], float(p["speed"]), raw_wav, mas_wav)
                    cum_chars += rec["usage_characters"]
                    print(f"  [TTS {idx}/{n_paras}] {pid} (sp={p['speed']}): {rec['duration']:.2f}s ({rec['usage_characters']} chars)", flush=True)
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
                        "usage_characters": 0,
                    }
                    print(f"  [TTS {idx}/{n_paras}] {pid} reused ({rec['duration']:.2f}s)", flush=True)

                # Deterministic time-lock when re-rolling paragraph(s) on an existing timeline
                if lock_downstream and (idx in target_synth) and prev_meta and idx < len(para_texts) and idx < len(prev_meta.get("paragraphs") or []):
                    next_start_sec = float(prev_meta["paragraphs"][idx]["start"])
                    cur_start_sec = float(prev_meta["paragraphs"][idx - 1]["start"])
                    slot_frames = int(round((next_start_sec - cur_start_sec) * rec["framerate"]))
                    tl_rep = fit_paragraph_to_slot(
                        mas_wav,
                        slot_frames=slot_frames,
                        sr=rec["framerate"],
                        min_gap_sec=min_gap_sec,
                        max_atempo_ratio=max_atempo_ratio,
                        allow_atempo=allow_atempo,
                    )
                    time_lock_reports[pid] = tl_rep
                    with wave.open(str(mas_wav), "rb") as wf:
                        rec["nframes"] = wf.getnframes()
                        rec["duration"] = round(rec["nframes"] / float(rec["framerate"]), 4)

                records.append({**p, **rec})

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
                        "para_hash": rec.get("para_hash"),
                        "chapter_id": rec.get("chapter_id"),
                        "seg_ids": rec["seg_ids"],
                        "speed": rec["speed"],
                        "start": round(st, 4),
                        "end": round(en, 4),
                        "duration": round(en - st, 4),
                        "usage_characters": rec["usage_characters"],
                        "time_lock": time_lock_reports.get(rec["para_id"]),
                    })
                    if i < len(records) - 1:
                        gf = default_gap_frames
                        pid_cur = rec["para_id"]
                        tl_cur = time_lock_reports.get(pid_cur)
                        if lock_downstream and prev_meta and (i + 1) < len(prev_meta.get("paragraphs") or []) and (tl_cur is None or tl_cur.get("locked")):
                            target_next = int(round(float(prev_meta["paragraphs"][i + 1]["start"]) * sr))
                            if target_next - cur_frame >= int(0.06 * sr):
                                gf = target_next - cur_frame
                        owf.writeframes(b"\x00" * (gf * ch * sw))
                        cur_frame += gf

            total_dur = cur_frame / float(sr)
            vmeta = {
                "voice_wav": str(voice_wav),
                "script_hash": script_hash,
                "audio_fingerprint": audio_fingerprint,
                "duration_tier": struct_resolved["duration_tier"],
                "total_duration": round(total_dur, 4),
                "para_gap_sec": para_gap_sec,
                "total_usage_characters": cum_chars,
                "voice_preset_version": voice_preset.get("version", "v4_fred_clear"),
                "voice_id": voice_preset["voice_id"],
                "elapsed_sec": round(time.perf_counter() - t0, 2),
                "time_lock_reports": time_lock_reports,
                "paragraphs": para_timeline,
            }
            atomic_write_json(voice_meta_path, vmeta)

            whisper_py = profile["paths"]["venv_audio_python"]
            env = os.environ.copy()
            hf_dir = get_hf_cache_dir()
            if hf_dir is not None:
                env["HF_HOME"] = str(hf_dir)
            env.setdefault("HF_HUB_OFFLINE", "1")
            env.pop("ALL_PROXY", None)
            env.pop("all_proxy", None)
            whisper_cmd = [whisper_py, "-u", str(WHISPER_ALIGN_SCRIPT), "--run-dir", str(run_dir)]
            # Incremental per-paragraph Whisper alignment for fast rework on long videos when prior cache exists
            if (
                target_synth
                and len(target_synth) < len(para_texts)
                and aligned_path.is_file()
                and (run_dir / "whisper_words.json").is_file()
                and prev_meta is not None
                and len(prev_meta.get("paragraphs") or []) == len(para_texts)
            ):
                whisper_cmd += ["--only-paras", ",".join(str(i) for i in sorted(target_synth))]
            subprocess.run(whisper_cmd, check=True, env=env)
            aligned_doc = json.loads(aligned_path.read_text(encoding="utf-8"))
            qa_doc = build_audio_qa(run_dir, vmeta, aligned_doc)
            return vmeta, aligned_doc, qa_doc

        initial_targets = reroll_set if reroll_set else (set(range(1, len(para_texts) + 1)) if force else set())
        voice_meta, aligned, qa = _assemble_and_align(initial_targets)

        # Bounded auto-heal ONLY for objective hard defects (never on soft sibilant hints!)
        heal_attempts = 0
        while auto_heal and qa.get("has_hard_defect") and heal_attempts < max_heal_retries:
            bad_indices = [
                idx
                for idx, pr in enumerate(qa.get("paragraphs") or [], start=1)
                if pr.get("hard_defects")
            ]
            if not bad_indices:
                break
            heal_attempts += 1
            print(f"[audio auto-heal {heal_attempts}/{max_heal_retries}] Re-rolling hard-defect paras: {bad_indices}", flush=True)
            voice_meta, aligned, qa = _assemble_and_align(set(bad_indices))

        qa["heal_attempts"] = heal_attempts
        qa["time_lock_reports"] = time_lock_reports
        atomic_write_json(qa_path, qa)

        est_cost = round(cum_chars / 1000.0 * 0.2, 4)
        # Never overwrite prior MiniMax spend with 0.0 on full-cache reuse; accumulate incremental rework spend!
        from .common import read_state_readonly
        prev_minimax_cost = float(((read_state_readonly(run_dir) or {}).get("cost_cny") or {}).get("minimax_est") or 0.0)
        cost_update_payload = (
            {"minimax_est": round(prev_minimax_cost + est_cost, 4)}
            if (cum_chars > 0 and reroll_set)
            else ({"minimax_est": est_cost} if cum_chars > 0 else None)
        )
        step_status = "failed" if qa.get("has_hard_defect") else "done"
        set_step_status(
            run_dir,
            "audio",
            step_status,
            summary={
                "script_hash": script_hash,
                "audio_fingerprint": audio_fingerprint,
                "duration_sec": round(voice_meta["total_duration"], 2),
                "rms_db": qa["voice_metrics"]["rms_db"],
                "peak_db": qa["voice_metrics"]["peak_db"],
                "qa_overall": qa["overall"],
                "hard_defects": qa["hard_defects"],
                "soft_hints": qa["soft_hints"],
                "heal_attempts": heal_attempts,
                "time_lock_reports": time_lock_reports,
            },
            error="; ".join(qa["hard_defects"]) if qa.get("has_hard_defect") else None,
            cost_update=cost_update_payload,
        )
        print(
            f"[audio DONE] {voice_meta['total_duration']:.2f}s | RMS={qa['voice_metrics']['rms_db']}dB | "
            f"QA={qa['overall']} (hard={len(qa['hard_defects'])}, soft={len(qa['soft_hints'])}, heal={heal_attempts})",
            flush=True,
        )
        if qa.get("has_hard_defect"):
            raise RuntimeError(f"音频硬质检未通过（已自愈 {heal_attempts} 次）：{'; '.join(qa['hard_defects'])}")
        return qa
    except Exception as e:
        set_step_status(run_dir, "audio", "failed", error=str(e))
        raise


def prepare_seamless_bgm(
    bgm_path: str | pathlib.Path,
    target_dur: float,
    out_wav: pathlib.Path,
    crossfade_sec: float = 2.5,
) -> pathlib.Path:
    """Extend a short BGM track (e.g. 96s bgm_soft.wav) seamlessly via acrossfade so long videos have zero jump cuts."""
    src = pathlib.Path(bgm_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"BGM not found: {src}")
    probe_out = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(src),
        ],
        text=True,
    ).strip()
    bgm_dur = float(probe_out or 0.0)
    need_dur = float(target_dur) + 2.5
    if bgm_dur <= 0.0 or bgm_dur >= need_dur:
        return src

    cf = min(float(crossfade_sec), max(0.5, bgm_dur * 0.12))
    eff_step = max(1.0, bgm_dur - cf)
    repeats = max(2, int((need_dur - cf) // eff_step) + 2)
    repeats = min(repeats, 20)

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error"]
    for _ in range(repeats):
        cmd += ["-i", str(src)]
    fc_parts: list[str] = []
    for i in range(repeats):
        fc_parts.append(f"[{i}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[b{i}]")
    prev = "[b0]"
    for i in range(1, repeats):
        nxt = f"[m{i}]"
        fc_parts.append(f"{prev}[b{i}]acrossfade=d={cf:.2f}:c1=tri:c2=tri{nxt}")
        prev = nxt
    fade_start = max(0.0, float(target_dur) - 1.5)
    fc_parts.append(f"{prev}atrim=0:{need_dur:.3f},afade=t=out:st={fade_start:.3f}:d=1.5[bout]")
    cmd += [
        "-filter_complex", ";".join(fc_parts),
        "-map", "[bout]",
        "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2",
        str(out_wav),
    ]
    subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL)
    return out_wav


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
