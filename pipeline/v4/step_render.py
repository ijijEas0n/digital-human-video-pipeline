#!/usr/bin/env python3
"""Step 6 (Phase B-2): Dynamic timeline builder + parallel chunked render.py + seamless BGM + full-film verify."""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

import cv2
import numpy as np

from .common import (
    analyze_wav_metrics,
    analyze_wav_windows,
    atomic_write_json,
    load_profile,
    load_voice_preset,
    resolve_repo_path,
    set_step_status,
)
from .script_structure import resolve_script_structure
from .step_audio import prepare_seamless_bgm
from .step_lipsync import build_preview_avatar_manifest
from .studio_config import load_studio_settings, normalize_audio_mix, normalize_disclaimer, normalize_subtitle_style
from .version_store import apply_subtitle_overrides

# Serialize heavy CPU local render.py subprocesses while allowing parallel chunk workers inside each render.
_LOCAL_RENDER_LOCK = threading.Lock()


def ffprobe_json(path: pathlib.Path) -> dict[str, Any]:
    return json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
            text=True,
        )
    )


def build_contact_sheet(video_path: pathlib.Path, out_jpg: pathlib.Path) -> None:
    cap = cv2.VideoCapture(str(video_path))
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    dur = total_frames / float(fps)
    n_samples = 20 if dur >= 210.0 else (16 if dur >= 110.0 else 12)
    cols = 4
    rows = n_samples // cols
    indices = [int(round(i * max(0, total_frames - 1) / float(max(1, n_samples - 1)))) for i in range(n_samples)]
    cell_w, cell_h = 360, 640
    grid = np.zeros((cell_h * rows, cell_w * cols, 3), dtype=np.uint8)
    for k, fidx in enumerate(indices):
        cap.set(cv2.CAP_PROP_POS_FRAMES, fidx)
        ret, frame = cap.read()
        if not ret:
            continue
        thumb = cv2.resize(frame, (cell_w, cell_h), interpolation=cv2.INTER_AREA)
        cv2.rectangle(thumb, (6, 6), (146, 36), (0, 0, 0), -1)
        cv2.putText(thumb, f"t={fidx / fps:5.1f}s", (12, 29), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        r, c = divmod(k, cols)
        grid[r * cell_h : (r + 1) * cell_h, c * cell_w : (c + 1) * cell_w] = thumb
    cap.release()
    cv2.imwrite(str(out_jpg), grid, [cv2.IMWRITE_JPEG_QUALITY, 88])


def _resolve_avatar_timeline_spec(
    run_dir: pathlib.Path,
    profile: dict[str, Any],
    preview_no_lipsync: bool,
) -> dict[str, Any]:
    """Prefer lightweight per-anchor chunks manifest; seamlessly fall back to legacy full avatar_synced/base.mp4."""
    if preview_no_lipsync:
        prev_manifest = run_dir / "avatar_preview_manifest.json"
        if not prev_manifest.is_file() and not (run_dir / "avatar_base.mp4").is_file():
            build_preview_avatar_manifest(run_dir, profile)
        if prev_manifest.is_file():
            doc = json.loads(prev_manifest.read_text(encoding="utf-8"))
            if doc.get("chunks"):
                return {"chunks": doc["chunks"]}
        av_base = run_dir / "avatar_base.mp4"
        if av_base.is_file():
            return {"video": str(av_base)}
        raise FileNotFoundError(f"Missing preview avatar assets in {run_dir}")

    synced_manifest = run_dir / "avatar_chunks_manifest.json"
    if synced_manifest.is_file():
        doc = json.loads(synced_manifest.read_text(encoding="utf-8"))
        if doc.get("chunks"):
            return {"chunks": doc["chunks"]}
    av_synced = run_dir / "avatar_synced.mp4"
    if av_synced.is_file():
        return {"video": str(av_synced)}
    raise FileNotFoundError(f"Missing avatar_chunks_manifest.json and avatar_synced.mp4 in {run_dir}")


def run_render_step(
    run_dir: pathlib.Path,
    profile: dict[str, Any],
    preview_no_lipsync: bool = False,
    export_dir: pathlib.Path | None = None,
    force: bool = False,
    enable_chunk_cache: bool = True,
    render_workers: int | None = None,
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    final_mp4 = run_dir / ("preview.mp4" if preview_no_lipsync else "final.mp4")
    verify_path = run_dir / "verify_result.json"

    if not force and not preview_no_lipsync and final_mp4.is_file() and verify_path.is_file():
        print(f"[render] final.mp4 already rendered & verified in {run_dir.name}, skipping.", flush=True)
        return json.loads(verify_path.read_text(encoding="utf-8"))

    set_step_status(run_dir, "render", "running")
    t0 = time.perf_counter()
    try:
        script = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
        subs_raw = json.loads((run_dir / "subtitles_aligned.json").read_text(encoding="utf-8"))
        ov_path = run_dir / "subtitle_overrides.json"
        subs_ov = json.loads(ov_path.read_text(encoding="utf-8")) if ov_path.is_file() else None
        subs_data = apply_subtitle_overrides(subs_raw, subs_ov) or subs_raw
        broll_plan = json.loads((run_dir / "broll_plan.json").read_text(encoding="utf-8")) if (run_dir / "broll_plan.json").is_file() else {"visuals": []}
        voice_meta = json.loads((run_dir / "voice_meta.json").read_text(encoding="utf-8"))
        voice_preset = load_voice_preset(profile)

        seg_timings = subs_data["seg_timings"]
        struct = profile["structure"]
        pkg = profile["packaging"]
        st_resolved = resolve_script_structure(script, profile)
        seg_by_id = {s["id"]: s for s in script["segments"]}
        total_voice_dur = float(voice_meta["total_duration"])

        # Guides: explicit guide_text from script.json; default_guides only on legacy short scripts
        cta_seg = st_resolved["cta_seg"]
        guide_map: dict[str, str] = {}
        if st_resolved["is_legacy_v4"]:
            for sid, gtxt in (struct.get("default_guides") or {}).items():
                if gtxt and gtxt in str(seg_by_id.get(sid, {}).get("text", "")):
                    guide_map[sid] = gtxt
        for s in script["segments"]:
            if s.get("guide_text") and s["id"] != cta_seg:
                guide_map[s["id"]] = str(s["guide_text"])
        guides = [
            {
                "start": round(float(seg_timings[sid]["start"]), 3),
                "end": round(float(seg_timings[sid]["start"]) + 1.3, 3),
                "text": gtxt,
            }
            for sid, gtxt in guide_map.items()
            if sid in seg_timings
        ]

        cta_start = float(seg_timings[cta_seg]["start"]) if (cta_seg and cta_seg in seg_timings) else total_voice_dur
        cta_end = total_voice_dur

        # Build timed chapters for top collapsing progress bar (medium / long)
        chapters_tl: list[dict[str, Any]] = []
        if st_resolved["enable_chapter_bar"]:
            for ch in st_resolved["chapters"]:
                valid_sids = [sid for sid in ch["seg_ids"] if sid in seg_timings]
                if not valid_sids:
                    continue
                chapters_tl.append({
                    "chapter_id": ch["chapter_id"],
                    "label": ch["label"],
                    "title": ch["title"],
                    "start": round(float(seg_timings[valid_sids[0]]["start"]), 3),
                    "end": round(float(seg_timings[valid_sids[-1]]["end"]), 3),
                })

        # Build programmatic info_cards track
        seg_order = list(st_resolved["seg_ids"])
        avatar_set = set(st_resolved["avatar_segs"]) | ({cta_seg} if cta_seg else set())
        info_cards_tl: list[dict[str, Any]] = []
        for idx, sid in enumerate(seg_order):
            if sid not in st_resolved["info_card_segs"] or sid not in seg_timings:
                continue
            s_obj = seg_by_id[sid]
            c_start = float(seg_timings[sid]["start"])
            c_end = float(seg_timings[sid]["end"])
            # Seamlessly close tiny inter-paragraph gaps before next non-avatar visual
            if idx + 1 < len(seg_order):
                nxt = seg_order[idx + 1]
                if nxt in seg_timings and nxt not in avatar_set:
                    nxt_s = float(seg_timings[nxt]["start"])
                    if nxt_s > c_end:
                        c_end = nxt_s
            info_cards_tl.append({
                "seg_id": sid,
                "start": round(c_start, 3),
                "end": round(c_end, 3),
                "card_spec": s_obj.get("card_spec") or {
                    "template": "bullet_points",
                    "kicker": "核心要点",
                    "heading": str(s_obj.get("text", ""))[:18],
                    "items": [str(s_obj.get("text", ""))[:30]],
                },
            })

        # Pick BGM from pool & extend seamlessly if video duration exceeds source BGM length (e.g. 96s)
        bgm_pool = [p for p in (profile["paths"].get("bgm_pool") or []) if pathlib.Path(p).is_file()]
        bgm_path: str | None = None
        if bgm_pool:
            h = int(hashlib.md5(run_dir.name.encode("utf-8")).hexdigest()[:8], 16)
            raw_bgm = pathlib.Path(bgm_pool[h % len(bgm_pool)])
            seamless_bgm = prepare_seamless_bgm(raw_bgm, total_voice_dur, run_dir / "bgm_seamless.wav")
            bgm_path = str(seamless_bgm)

        default_bgm_db = float(voice_preset.get("mix_spec", {}).get("bgm_gain_db", -32.0))
        studio_cfg = load_studio_settings()
        audio_mix_path = run_dir / "audio_mix.json"
        raw_audio_mix = json.loads(audio_mix_path.read_text(encoding="utf-8")) if audio_mix_path.is_file() else None
        mix_fallback = dict(studio_cfg.get("audio_mix") or {})
        mix_fallback.setdefault("bgm_gain_db", default_bgm_db)
        audio_mix = normalize_audio_mix(raw_audio_mix, fallback=mix_fallback)
        atomic_write_json(audio_mix_path, audio_mix)

        avatar_spec = _resolve_avatar_timeline_spec(run_dir, profile, preview_no_lipsync=preview_no_lipsync)

        sub_style_path = run_dir / "subtitle_style.json"
        raw_sub_style = json.loads(sub_style_path.read_text(encoding="utf-8")) if sub_style_path.is_file() else None
        sub_style = normalize_subtitle_style(raw_sub_style, fallback=studio_cfg.get("subtitle_style"))
        atomic_write_json(sub_style_path, sub_style)

        disc_path = run_dir / "disclaimer.json"
        raw_disc = json.loads(disc_path.read_text(encoding="utf-8")) if disc_path.is_file() else None
        disc_fallback = studio_cfg.get("disclaimer") or {"enabled": True, "lines": pkg.get("disclaimer") or []}
        disc_cfg = normalize_disclaimer(raw_disc, fallback=disc_fallback)
        atomic_write_json(disc_path, disc_cfg)

        # Build paragraph-aligned render_segments for parallel chunked rendering & rework fingerprint caching
        render_segments: list[dict[str, Any]] = []
        v_paras = voice_meta.get("paragraphs") or []
        for idx, vp in enumerate(v_paras):
            seg_st = 0.0 if idx == 0 else float(vp["start"])
            seg_en = float(v_paras[idx + 1]["start"]) if idx + 1 < len(v_paras) else total_voice_dur
            if seg_en > seg_st + 0.2:
                render_segments.append({
                    "id": vp["para_id"],
                    "start": round(seg_st, 4),
                    "end": round(seg_en, 4),
                })

        title = script["title_recommended"]
        tl: dict[str, Any] = {
            "canvas": {"w": int(struct["canvas_w"]), "h": int(struct["canvas_h"]), "fps": int(struct["fps"])},
            "duration_tier": st_resolved["duration_tier"],
            "subtitle_style": sub_style,
            "title": {
                "line1": title["line1"],
                "line2": title["line2"],
                "tagline": script.get("tagline") or pkg["default_tagline"],
            },
            "title_hold_sec": st_resolved["title_hold_sec"],
            "chapters": chapters_tl,
            "disclaimer": disc_cfg["lines"] if disc_cfg["enabled"] else [],
            "audio": {
                "voice": str(run_dir / "voice.wav"),
                "bgm": bgm_path,
                "voice_gain_db": float(audio_mix["voice_gain_db"]),
                "bgm_gain_db": float(audio_mix["bgm_gain_db"]),
                "bgm_muted": bool(audio_mix["bgm_muted"]),
            },
            "avatar": avatar_spec,
            "subtitles": [
                {"start": s["start"], "end": s["end"], "text": s["text"], "highlight": s.get("highlight") or []}
                for s in subs_data["subtitles"]
            ],
            "visuals": broll_plan.get("visuals") or [],
            "info_cards": info_cards_tl,
            "guides": guides,
            "cta": {
                "start": round(cta_start, 3),
                "end": round(cta_end, 3),
                "avatar_image": profile["paths"]["cta_avatar"],
                "cta_text": pkg["cta_text"],
            },
            "render_segments": render_segments,
        }
        tl_path = run_dir / "timeline.json"
        tl_path.write_text(json.dumps(tl, ensure_ascii=False, indent=2), encoding="utf-8")

        render_py = resolve_repo_path(profile["paths"]["render_py"])
        stats_path = run_dir / "render_stats.json"
        cmd = [sys.executable, str(render_py), str(tl_path), str(final_mp4), "--stats-out", str(stats_path)]
        if enable_chunk_cache and len(render_segments) >= 2:
            cmd += ["--cache-dir", str(run_dir / ("render_cache_preview" if preview_no_lipsync else "render_cache"))]
            if render_workers is not None:
                cmd += ["--workers", str(int(render_workers))]

        with _LOCAL_RENDER_LOCK:
            subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL)

        render_stats = json.loads(stats_path.read_text(encoding="utf-8")) if stats_path.is_file() else {}

        # Verify A/V sync & FULL-FILM stereo audio loudness + true peak (never mask single-channel clips via mono downmix)
        chk_wav = run_dir / "final_check_full.wav"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(final_mp4), "-vn", "-ac", "2", "-ar", "44100", str(chk_wav)],
            check=True,
        )
        aud_m = analyze_wav_metrics(chk_wav)
        aud_windows = analyze_wav_windows(chk_wav, window_sec=15.0)
        chk_wav.unlink(missing_ok=True)
        # Measure EBU R128 True Peak on final AAC stream to catch inter-sample overshoots
        true_peak_db: float | None = None
        try:
            eb_proc = subprocess.run(
                ["ffmpeg", "-nostdin", "-i", str(final_mp4), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"],
                capture_output=True, text=True, timeout=60, check=False,
            )
            import re as _re_tp
            tp_matches = _re_tp.findall(r"Peak:\s*([-+]?\d+(?:\.\d+)?)\s*dBFS", eb_proc.stderr or "")
            if tp_matches:
                true_peak_db = float(tp_matches[-1])
                aud_m["true_peak_db"] = true_peak_db
        except Exception:
            true_peak_db = None
        v_info = ffprobe_json(run_dir / "voice.wav")
        f_info = ffprobe_json(final_mp4)
        voice_dur = float(v_info["format"]["duration"])
        final_dur = float(f_info["format"]["duration"])
        vs = [s for s in f_info["streams"] if s["codec_type"] == "video"][0]
        as_ = [s for s in f_info["streams"] if s["codec_type"] == "audio"][0]
        dur_diff = abs(final_dur - voice_dur)
        av_diff = abs(float(vs.get("duration", final_dur)) - float(as_.get("duration", final_dur)))

        contact_jpg = run_dir / "contact.jpg"
        build_contact_sheet(final_mp4, contact_jpg)

        broll_full_sec = sum(float(v["end"]) - float(v["start"]) for v in tl["visuals"] if v.get("type", "broll_full") != "broll_pip")
        pip_sec = sum(float(v["end"]) - float(v["start"]) for v in tl["visuals"] if v.get("type") == "broll_pip")
        info_card_sec = sum(float(c["end"]) - float(c["start"]) for c in tl["info_cards"])
        body_sec = max(0.1, cta_start)
        avatar_sec = max(0.0, body_sec - broll_full_sec - info_card_sec)

        qa_cfg = load_studio_settings().get("audio_qa", {})
        hard_warnings: list[str] = []
        soft_warnings: list[str] = []
        if dur_diff > 0.15 or av_diff > 0.15:
            hard_warnings.append(f"音画同步偏差超限: dur_diff={dur_diff:.3f}s av_diff={av_diff:.3f}s")
        if aud_m["clips"] > 0:
            hard_warnings.append(f"全片音频削波: {aud_m['clips']} samples")
        if true_peak_db is not None and true_peak_db > 0.0:
            hard_warnings.append(f"全片音频 True Peak 削波: {true_peak_db:+.2f} dBTP")
        if not (float(qa_cfg.get("hard_rms_min_db", -18.5)) <= aud_m["rms_db"] <= float(qa_cfg.get("hard_rms_max_db", -13.5))):
            hard_warnings.append(f"全片响度严重越界: {aud_m['rms_db']} dB")
        elif not (float(qa_cfg.get("soft_rms_min_db", -17.5)) <= aud_m["rms_db"] <= float(qa_cfg.get("soft_rms_max_db", -14.2))):
            soft_warnings.append(f"全片响度轻微偏离目标区: {aud_m['rms_db']} dB")

        for win in aud_windows:
            if win["clips"] > 0:
                hard_warnings.append(f"窗口 {win['start_sec']:.0f}-{win['end_sec']:.0f}s 削波 ({win['clips']})")
            if win["rms_db"] < -35.0:
                hard_warnings.append(f"窗口 {win['start_sec']:.0f}-{win['end_sec']:.0f}s 疑似丢音 (rms={win['rms_db']}dB)")

        warnings = hard_warnings + soft_warnings
        exported_path = None
        if export_dir:
            export_dir.mkdir(parents=True, exist_ok=True)
            safe_title = f"{run_dir.name}_{title['line1']}_{title['line2']}".replace("/", "_")[:60]
            dst = export_dir / f"{safe_title}.mp4"
            shutil.copy2(final_mp4, dst)
            exported_path = str(dst)

        report = {
            "schema_version": "v5.0_full_film",
            "duration_tier": st_resolved["duration_tier"],
            "mode": "preview" if preview_no_lipsync else "final",
            "elapsed_sec": round(time.perf_counter() - t0, 2),
            "voice_dur": round(voice_dur, 3),
            "final_dur": round(final_dur, 3),
            "dur_diff": round(dur_diff, 4),
            "av_diff": round(av_diff, 4),
            "avatar_body_pct": round(avatar_sec / body_sec * 100, 1),
            "pip_body_pct": round(pip_sec / body_sec * 100, 1),
            "broll_body_pct": round(broll_full_sec / body_sec * 100, 1),
            "info_card_body_pct": round(info_card_sec / body_sec * 100, 1),
            "subtitles_count": len(tl["subtitles"]),
            "visuals_count": len(tl["visuals"]),
            "info_cards_count": len(tl["info_cards"]),
            "chapters_count": len(tl["chapters"]),
            "render_stats": render_stats,
            "final_audio": aud_m,
            "audio_windows": aud_windows,
            "final_size_mb": round(final_mp4.stat().st_size / (1024 * 1024), 2),
            "contact_jpg": str(contact_jpg),
            "final_mp4": str(final_mp4),
            "exported_path": exported_path,
            "hard_warnings": hard_warnings,
            "soft_warnings": soft_warnings,
            "warnings": warnings,
            "pass": len(hard_warnings) == 0,
        }
        atomic_write_json(verify_path, report)
        set_step_status(
            run_dir,
            "render",
            "done" if report["pass"] else "failed",
            summary=report,
            error="; ".join(hard_warnings) if hard_warnings else None,
        )
        print(
            f"[render DONE] {final_mp4.name} ({report['final_size_mb']}MB, {final_dur:.2f}s, "
            f"RMS={aud_m['rms_db']}dB, clips={aud_m['clips']}, av_diff={av_diff:.3f}s, "
            f"cache={render_stats.get('cache_hit_chunks', 0)}/{render_stats.get('total_chunks', 1)})",
            flush=True,
        )
        return report
    except Exception as e:
        set_step_status(run_dir, "render", "failed", error=str(e))
        raise


def main() -> None:
    ap = argparse.ArgumentParser(description="Run v4/v5 Render & Verify step (supports parallel chunk cache)")
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--profile", default=None)
    ap.add_argument("--preview", action="store_true", help="Render fast preview using avatar preview chunks without lipsync")
    ap.add_argument("--export-dir", default=None)
    ap.add_argument("--no-cache", action="store_true", help="Disable per-segment parallel render cache")
    ap.add_argument("--workers", type=int, default=None, help="Parallel chunk worker count")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    profile = load_profile(args.profile)
    run_render_step(
        pathlib.Path(args.run_dir),
        profile,
        preview_no_lipsync=args.preview,
        export_dir=pathlib.Path(args.export_dir) if args.export_dir else None,
        force=args.force,
        enable_chunk_cache=not args.no_cache,
        render_workers=args.workers,
    )


if __name__ == "__main__":
    main()
