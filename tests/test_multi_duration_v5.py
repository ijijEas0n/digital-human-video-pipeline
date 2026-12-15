#!/usr/bin/env python3
"""Comprehensive zero-cost automated tests for v5 multi-duration (short/medium/long) upgrade."""
from __future__ import annotations

import json
import math
import os
import pathlib
import subprocess
import sys
import wave

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.broll_manager import run_broll_step
from pipeline.v4.common import (
    analyze_wav_metrics,
    atomic_write_json,
    init_or_load_state,
    load_profile,
    validate_script_dict,
)
from pipeline.v4.rework_engine import (
    build_consolidated_rework_plan,
    compile_natural_language_rework,
    locate_at_time,
    validate_and_normalize_rework_item,
)
from pipeline.v4.script_structure import (
    estimate_material_capacity,
    estimate_production_metrics,
    resolve_script_structure,
)
from pipeline.v4.step_audio import prepare_seamless_bgm
from pipeline.v4.step_lipsync import plan_anchor_base_slices
from pipeline.v4.step_render import run_render_step
from pipeline.v4.step_script_gen import (
    _check_script_quality,
    _normalize_v5_script,
    check_topics_capacity,
    merge_line_ranges,
)


def _make_wav(path: pathlib.Path, dur_sec: float, sr: int = 44100, amp: float = 0.22) -> None:
    n = int(round(dur_sec * sr))
    t = np.linspace(0, dur_sec, n, endpoint=False)
    sig = (amp * np.sin(2 * math.pi * 320.0 * t)).astype(np.float32)
    pcm = np.clip(np.round(sig * 32767.0), -32768, 32767).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _make_synthetic_mp4(path: pathlib.Path, dur_sec: float = 4.0, w: int = 360, h: int = 640, fps: int = 25, color=(60, 110, 170)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    nframes = max(2, int(round(dur_sec * fps)))
    proc = subprocess.Popen(
        [
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p", str(path),
        ],
        stdin=subprocess.PIPE,
    )
    assert proc.stdin is not None
    base = np.full((h, w, 3), color, dtype=np.uint8)
    # Draw a face-like light oval in center so framing detectors stay stable
    cv2.ellipse(base, (w // 2, int(h * 0.42)), (w // 5, h // 9), 0, 0, 360, (210, 195, 185), -1)
    for f in range(nframes):
        fr = base.copy()
        cv2.putText(fr, f"f={f}", (20, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
        proc.stdin.write(fr.tobytes())
    proc.stdin.close()
    assert proc.wait() == 0


def _make_medium_script() -> dict:
    """Build a valid 24-segment / 8-paragraph / 3-chapter medium (~150s) script covering all 5 visual types."""
    templates = ["bullet_points", "compare_table", "metric_callout", "timeline_steps"]
    visual_pattern = [
        # ch_01 (8 segs): 3 avatar/pip, 2 info_card, 3 broll
        ("ch_01", "avatar"), ("ch_01", "broll_full"), ("ch_01", "info_card"),
        ("ch_01", "broll_full"), ("ch_01", "avatar"), ("ch_01", "broll_full"),
        ("ch_01", "info_card"), ("ch_01", "avatar_pip"),
        # ch_02 (8 segs): 2 avatar, 2 info_card, 4 broll
        ("ch_02", "broll_full"), ("ch_02", "avatar"), ("ch_02", "info_card"),
        ("ch_02", "broll_full"), ("ch_02", "broll_full"), ("ch_02", "avatar"),
        ("ch_02", "info_card"), ("ch_02", "broll_full"),
        # ch_03 (8 segs): 2 avatar/pip, 1 info_card, 4 broll, 1 cta
        ("ch_03", "avatar"), ("ch_03", "broll_full"), ("ch_03", "info_card"),
        ("ch_03", "broll_full"), ("ch_03", "avatar_pip"), ("ch_03", "broll_full"),
        ("ch_03", "broll_full"), ("ch_03", "cta"),
    ]
    segs = []
    card_i = 0
    for idx, (cid, vt) in enumerate(visual_pattern, start=1):
        sid = f"seg_{idx:02d}"
        if vt == "cta":
            txt = "如果你正在规划工科保研，点击左下角关注并预约直播，我在直播间继续拆细节。"
        else:
            txt = f"第{idx}步要看清北航工科考核标准，把论文实验和机试拆开做实，复试才更有把握。"
        seg = {
            "id": sid,
            "chapter_id": cid,
            "text": txt,
            "visual_type": vt,
            "broll_tags": ["校园", "科研", "代码"] if vt in ("broll_full", "avatar_pip") else [],
            "highlight": ["北航", "论文"] if "北航" in txt else ["保研"],
            "guide_text": "点击左下角关注" if vt == "cta" else None,
        }
        if vt == "info_card":
            tpl = templates[card_i % len(templates)]
            card_i += 1
            if tpl == "compare_table":
                seg["card_spec"] = {
                    "template": "compare_table",
                    "kicker": "路径对比",
                    "heading": "只刷题 vs 科研项目",
                    "columns": ["维度", "只刷题", "科研加论文"],
                    "rows": [["初筛通过率", "偏低", "高"], ["面试抓手", "薄弱", "有完整实验"]],
                }
            elif tpl == "metric_callout":
                seg["card_spec"] = {
                    "template": "metric_callout",
                    "kicker": "核心门槛",
                    "heading": "机试不过直接止步",
                    "metric": "前 30%",
                    "subtext": "带机试的计算机与自动化学院会先卡编程实操成绩",
                    "note": "依据主播实测复盘",
                }
            elif tpl == "timeline_steps":
                seg["card_spec"] = {
                    "template": "timeline_steps",
                    "kicker": "准备顺序",
                    "heading": "大二到大三关键节奏",
                    "steps": [
                        {"stage": "大二下", "detail": "选定课题组并跑通首个实验"},
                        {"stage": "大三上", "detail": "沉淀论文初稿与代码仓"},
                        {"stage": "大三下", "detail": "冲刺机试和夏令营面试"},
                    ],
                }
            else:
                seg["card_spec"] = {
                    "template": "bullet_points",
                    "kicker": "复试拆解",
                    "heading": "导师真正看重的三项指标",
                    "items": ["能否独立讲清实验设计", "代码与工程复现能力", "专业基础和抗压逻辑"],
                }
        segs.append(seg)

    raw = {
        "schema_version": "v5.0",
        "duration_tier": "medium",
        "title_recommended": {"id": "opt_1", "line1": "双非保研北航的路径", "line2": "早就和你想的不一样"},
        "tagline": "Baoyan / Beihang / Research / Strategy",
        "chapters": [
            {"chapter_id": "ch_01", "label": "规则拆解", "title": "北航复试与初筛真实规则"},
            {"chapter_id": "ch_02", "label": "路径算账", "title": "科研产出与纯刷题的差距"},
            {"chapter_id": "ch_03", "label": "实操节奏", "title": "大二大三可执行准备顺序"},
        ],
        "segments": segs,
    }
    return _normalize_v5_script(raw, "medium", load_profile())


def test_v5_medium_structure_validation_and_normalization():
    profile = load_profile()
    script = _make_medium_script()
    assert validate_script_dict(script, profile) == []
    assert _check_script_quality(script, profile) == []

    st = resolve_script_structure(script, profile)
    assert st["duration_tier"] == "medium"
    assert st["is_legacy_v4"] is False
    assert st["enable_chapter_bar"] is True
    assert st["title_hold_sec"] == 9.0
    assert len(st["chapters"]) == 3
    assert len(st["paragraphs"]) >= 7
    assert len(st["avatar_segs"]) == 7  # 5 avatar + 2 avatar_pip
    assert len(st["pip_segs"]) == 2
    assert len(st["info_card_segs"]) == 5
    assert st["cta_seg"] == "seg_24"

    est = estimate_production_metrics(script, profile, {"budgets": {"single_video_cap_cny": 12.0}})
    assert est["duration_tier"] == "medium"
    assert est["anchor_count"] == 7
    assert est["est_total_cny"] > 0.5
    assert est["exceeds_single_cap"] is False
    est_tight = estimate_production_metrics(script, profile, {"budgets": {"single_video_cap_cny": 1.0}})
    assert est_tight["exceeds_single_cap"] is True


def test_consecutive_lipsync_auto_capped_by_normalizer():
    profile = load_profile()
    script = _make_medium_script()
    # Force 4 consecutive avatar segments in the middle -> normalizer must cap consecutive lipsync at 2
    for i in (1, 2, 3, 4):
        script["segments"][i]["visual_type"] = "avatar"
        script["segments"][i]["card_spec"] = None
    norm = _normalize_v5_script(script, "medium", profile)
    consec = 0
    for s in norm["segments"]:
        if s["visual_type"] in ("avatar", "avatar_pip"):
            consec += 1
            assert consec <= 2
        else:
            consec = 0


def test_merge_line_ranges_and_capacity_check(tmp_path: pathlib.Path):
    merged = merge_line_ranges([[100, 150], [148, 200], [10, 40], [42, 60]])
    assert merged == [(10, 60), (100, 200)]

    tr = tmp_path / "live.txt"
    tr.write_text("\n".join(f"这是一段真实保研直播原话内容第{i}句，包含北航复试与科研案例细节。" for i in range(1, 220)), encoding="utf-8")
    t1 = {"topic_id": "topic_01", "line_ranges": [[1, 45]], "core_points": ["要点1", "要点2"]}
    t2 = {"topic_id": "topic_02", "line_ranges": [[40, 160]], "core_points": ["要点3", "要点4"]}

    cap_thin_long = check_topics_capacity(tr, [t1], "long")
    assert cap_thin_long["status"] == "insufficient"
    assert cap_thin_long["recommended_tier"] in ("short", "medium")

    cap_merged_long = check_topics_capacity(tr, [t1, t2], "long")
    assert cap_merged_long["status"] == "sufficient"
    assert cap_merged_long["mother_count"] == 2
    assert cap_merged_long["merged_line_ranges"] == [[1, 160]]


def test_dynamic_anchor_base_slicing_zero_overlap(tmp_path: pathlib.Path):
    profile = load_profile()
    base_dir = tmp_path / "bases"
    for name, dur in [("b1.mp4", 40.0), ("b2.mp4", 35.0), ("b3.mp4", 45.0)]:
        _make_synthetic_mp4(base_dir / name, dur_sec=dur, w=360, h=640, fps=25)
    profile["paths"]["avatar_base_dir"] = str(base_dir)
    profile["avatar_base_pool"] = [
        {"file": "b1.mp4", "start": 1.0, "dur": 38.0},
        {"file": "b2.mp4", "start": 1.0, "dur": 33.0},
        {"file": "b3.mp4", "start": 1.0, "dur": 43.0},
    ]

    anchors = [(f"seg_{i:02d}", 6.0) for i in range(1, 15)]  # 14 anchors = 84s speaking total
    slices = plan_anchor_base_slices("test_long_video", profile, anchors)
    assert len(slices) == 14
    assert all(s["wrap_round"] == 0 for s in slices)
    assert any(s["zoom"] > 1.01 for s in slices)  # subtle framing variation enabled on >= 7 anchors
    # Verify non-overlapping ranges per file
    by_file: dict[str, list[tuple[float, float]]] = {}
    for s in slices:
        by_file.setdefault(s["base_file"], []).append((s["base_start"], s["base_start"] + s["slice_dur"]))
    for fname, spans in by_file.items():
        spans.sort()
        for i in range(len(spans) - 1):
            assert spans[i][1] <= spans[i + 1][0] + 0.01, f"Overlap in {fname}: {spans}"


def test_seamless_bgm_extension(tmp_path: pathlib.Path):
    src_bgm = REPO_ROOT / "assets/render/bgm_soft.wav"
    assert src_bgm.is_file()
    out_wav = tmp_path / "bgm_extended.wav"
    res_path = prepare_seamless_bgm(src_bgm, target_dur=210.0, out_wav=out_wav, crossfade_sec=2.5)
    assert res_path == out_wav
    assert out_wav.is_file()
    m = analyze_wav_metrics(out_wav)
    assert m["duration_sec"] >= 211.0
    assert m["clips"] == 0


def test_broll_four_level_fallback_on_tiny_pool(tmp_path: pathlib.Path):
    profile = load_profile()
    broll_dir = tmp_path / "broll"
    img_dir = broll_dir / "images"
    vid_dir = broll_dir / "clips"
    img_dir.mkdir(parents=True)
    vid_dir.mkdir(parents=True)

    # Tiny library of only 4 assets (2 videos + 2 photos) for a 24-seg medium script needing 20+ shots!
    v1 = vid_dir / "v1.mp4"
    v2 = vid_dir / "v2.mp4"
    _make_synthetic_mp4(v1, dur_sec=6.0, w=360, h=456, color=(40, 80, 120))
    _make_synthetic_mp4(v2, dur_sec=6.0, w=360, h=456, color=(80, 50, 110))
    p1 = img_dir / "p1.jpg"
    p2 = img_dir / "p2.jpg"
    cv2.imwrite(str(p1), np.full((456, 360, 3), (50, 90, 60), dtype=np.uint8))
    cv2.imwrite(str(p2), np.full((456, 360, 3), (90, 70, 50), dtype=np.uint8))

    idx_path = broll_dir / "index.json"
    idx_path.write_text(
        json.dumps([
            {"id": "v1", "file": str(v1), "type": "video", "prefer": True, "tags": ["校园", "科研"], "duration_sec": 6.0, "description": "校园视频"},
            {"id": "v2", "file": str(v2), "type": "video", "prefer": True, "tags": ["代码", "实验室"], "duration_sec": 6.0, "description": "代码视频"},
            {"id": "p1", "file": str(p1), "type": "photo", "prefer": True, "tags": ["校园"], "description": "校园图"},
            {"id": "p2", "file": str(p2), "type": "photo", "prefer": True, "tags": ["科研"], "description": "科研图"},
        ], ensure_ascii=False),
        encoding="utf-8",
    )
    profile["paths"]["broll_dir"] = str(broll_dir)
    profile["paths"]["broll_index"] = str(idx_path)
    profile["paths"]["broll_usage"] = str(broll_dir / "usage.json")

    run_dir = tmp_path / "run_med"
    run_dir.mkdir()
    script = _make_medium_script()
    atomic_write_json(run_dir / "script.json", script)

    plan = run_broll_step(run_dir, profile, commit_usage=True, force=True)
    assert plan["total_shots"] >= 14
    assert plan["pip_shots"] == 2
    assert plan["reuse_fallback_count"] > 0
    assert (run_dir / "broll_preview.jpg").is_file()


def test_parallel_chunked_render_with_cards_chapter_bar_and_cache_hit(tmp_path: pathlib.Path):
    """End-to-end real render: collapsing title -> chapter bar, all 4 info cards, avatar.chunks, PIP, and cache hit!"""
    profile = load_profile()
    # Use smaller 540x960 canvas for fast CI verification while testing 100% real PIL + FFmpeg + ProcessPool path
    profile["structure"]["canvas_w"] = 540
    profile["structure"]["canvas_h"] = 960

    run_dir = tmp_path / "run_render_e2e"
    run_dir.mkdir()

    # Build a crisp 16s 4-paragraph 2-chapter run with all visual types
    segs = [
        {"id": "seg_01", "chapter_id": "ch_01", "text": "传统工科转算法先看论文", "visual_type": "avatar", "broll_tags": [], "highlight": ["论文"], "est_duration_sec": 3.0},
        {"id": "seg_02", "chapter_id": "ch_01", "text": "只靠刷题很难过夏令营初筛", "visual_type": "info_card", "broll_tags": [], "highlight": ["初筛"], "est_duration_sec": 3.0, "card_spec": {"template": "compare_table", "kicker": "路径对比", "heading": "刷题 vs 论文", "columns": ["维度", "刷题", "论文"], "rows": [["初筛", "弱", "强"], ["复试", "被动", "主动"]]}},
        {"id": "seg_03", "chapter_id": "ch_02", "text": "北航机试是实打实的硬门槛", "visual_type": "avatar_pip", "broll_tags": ["代码"], "highlight": ["北航"], "est_duration_sec": 3.0},
        {"id": "seg_04", "chapter_id": "ch_02", "text": "前百分之三十才能进复试", "visual_type": "info_card", "broll_tags": [], "highlight": ["复试"], "est_duration_sec": 3.0, "card_spec": {"template": "metric_callout", "kicker": "数据锚点", "heading": "机试淘汰线", "metric": "前 30%", "subtext": "机考成绩直接决定面试资格"}},
        {"id": "seg_05", "chapter_id": "ch_02", "text": "按大二到大三顺序推进最稳", "visual_type": "info_card", "broll_tags": [], "highlight": ["顺序"], "est_duration_sec": 2.0, "card_spec": {"template": "timeline_steps", "kicker": "时间轴", "heading": "三步准备节奏", "steps": [{"stage": "大二", "detail": "进组做实验"}, {"stage": "大三", "detail": "产出论文与机试"}]}},
        {"id": "seg_06", "chapter_id": "ch_02", "text": "点击左下角关注预约直播", "visual_type": "cta", "broll_tags": [], "highlight": ["关注"], "guide_text": "点击左下角关注", "est_duration_sec": 2.0},
    ]
    script = {
        "schema_version": "v5.0",
        "duration_tier": "medium",
        "title_hold_sec": 3.5,
        "title_recommended": {"id": "opt_1", "line1": "双非保研北航路径", "line2": "早就和你想的不一样"},
        "tagline": "Baoyan / Beihang / Research",
        "chapters": [
            {"chapter_id": "ch_01", "label": "规则拆解", "title": "初筛核心规则", "para_ids": ["para_01", "para_02"]},
            {"chapter_id": "ch_02", "label": "机试节奏", "title": "机试与准备顺序", "para_ids": ["para_03", "para_04"]},
        ],
        "paragraphs": [
            {"para_id": "para_01", "chapter_id": "ch_01", "seg_ids": ["seg_01"], "speed": 1.09},
            {"para_id": "para_02", "chapter_id": "ch_01", "seg_ids": ["seg_02"], "speed": 1.09},
            {"para_id": "para_03", "chapter_id": "ch_02", "seg_ids": ["seg_03", "seg_04"], "speed": 1.09},
            {"para_id": "para_04", "chapter_id": "ch_02", "seg_ids": ["seg_05", "seg_06"], "speed": 1.08},
        ],
        "segments": segs,
        "tts_text_full": "".join(s["text"] for s in segs),
    }
    atomic_write_json(run_dir / "script.json", script)
    _make_wav(run_dir / "voice.wav", 16.0, amp=0.22)

    voice_meta = {
        "voice_wav": str(run_dir / "voice.wav"),
        "total_duration": 16.0,
        "paragraphs": [
            {"para_id": "para_01", "chapter_id": "ch_01", "seg_ids": ["seg_01"], "start": 0.0, "end": 3.0, "duration": 3.0, "speed": 1.09},
            {"para_id": "para_02", "chapter_id": "ch_01", "seg_ids": ["seg_02"], "start": 3.0, "end": 6.0, "duration": 3.0, "speed": 1.09},
            {"para_id": "para_03", "chapter_id": "ch_02", "seg_ids": ["seg_03", "seg_04"], "start": 6.0, "end": 12.0, "duration": 6.0, "speed": 1.09},
            {"para_id": "para_04", "chapter_id": "ch_02", "seg_ids": ["seg_05", "seg_06"], "start": 12.0, "end": 16.0, "duration": 4.0, "speed": 1.08},
        ],
    }
    atomic_write_json(run_dir / "voice_meta.json", voice_meta)

    seg_timings = {
        "seg_01": {"start": 0.0, "end": 3.0},
        "seg_02": {"start": 3.0, "end": 6.0},
        "seg_03": {"start": 6.0, "end": 9.0},
        "seg_04": {"start": 9.0, "end": 12.0},
        "seg_05": {"start": 12.0, "end": 14.0},
        "seg_06": {"start": 14.0, "end": 16.0},
    }
    subtitles = [
        {"seg_id": s["id"], "start": seg_timings[s["id"]]["start"], "end": seg_timings[s["id"]]["end"], "text": s["text"], "highlight": s["highlight"]}
        for s in segs
    ]
    atomic_write_json(run_dir / "subtitles_aligned.json", {"seg_timings": seg_timings, "subtitles": subtitles, "report": []})

    # Synthetic anchor chunks + PIP image + CTA avatar
    ac_dir = run_dir / "avatar_chunks"
    _make_synthetic_mp4(ac_dir / "synced_seg_01.mp4", dur_sec=3.5, w=540, h=960, color=(70, 90, 130))
    _make_synthetic_mp4(ac_dir / "synced_seg_03.mp4", dur_sec=3.5, w=540, h=960, color=(90, 110, 140))
    atomic_write_json(
        run_dir / "avatar_chunks_manifest.json",
        {
            "schema_version": "v5.0_chunks",
            "fps": 25,
            "chunks": [
                {"seg_id": "seg_01", "f0": 0, "f1": 80, "start_sec": 0.0, "end_sec": 3.2, "zoom": 1.0, "src_mp4": str(ac_dir / "synced_seg_01.mp4")},
                {"seg_id": "seg_03", "f0": 145, "f1": 230, "start_sec": 5.8, "end_sec": 9.2, "zoom": 1.07, "src_mp4": str(ac_dir / "synced_seg_03.mp4")},
            ],
        },
    )

    pip_img = run_dir / "pip_code.jpg"
    cv2.imwrite(str(pip_img), np.full((340, 480, 3), (40, 140, 180), dtype=np.uint8))
    atomic_write_json(
        run_dir / "broll_plan.json",
        {
            "visuals": [{"start": 6.0, "end": 9.0, "type": "broll_pip", "src": str(pip_img), "motion": "kenburns_in"}],
            "details": [{"seg_id": "seg_03", "visual_type": "broll_pip", "asset_id": "pip_code", "asset_type": "photo", "src": str(pip_img), "start": 6.0, "end": 9.0}],
        },
    )
    cta_img = run_dir / "cta_av.jpg"
    cv2.imwrite(str(cta_img), np.full((360, 360, 3), (120, 150, 200), dtype=np.uint8))
    profile["paths"]["cta_avatar"] = str(cta_img)

    # First render: all 4 chunks rendered in parallel
    rep1 = run_render_step(run_dir, profile, force=True, enable_chunk_cache=True, render_workers=2)
    assert rep1["pass"] is True
    assert rep1["info_cards_count"] == 3
    assert rep1["chapters_count"] == 2
    assert rep1["render_stats"]["chunked_mode"] is True
    assert rep1["render_stats"]["total_chunks"] == 4
    assert rep1["render_stats"]["cache_hit_chunks"] == 0
    assert rep1["render_stats"]["rendered_chunks"] == 4
    assert rep1["av_diff"] <= 0.12

    # Edit ONE subtitle in para_03 only -> second render MUST hit cache on 3/4 chunks and re-render only 1 chunk!
    atomic_write_json(
        run_dir / "subtitle_overrides.json",
        {"items": [{"sub_idx": 2, "old_text": "北航机试是实打实的硬门槛", "new_text": "北航上机考试是硬门槛"}]},
    )
    rep2 = run_render_step(run_dir, profile, force=True, enable_chunk_cache=True, render_workers=2)
    assert rep2["pass"] is True
    assert rep2["render_stats"]["cache_hit_chunks"] == 3
    assert rep2["render_stats"]["rendered_chunks"] == 1


def test_long_rework_locating_info_card_and_no_50_sub_truncation():
    profile = load_profile()
    script = _make_medium_script()
    st = resolve_script_structure(script, profile)

    # Build 65 subtitles spanning 195 seconds so the last segments sit well past index 50
    subtitles = []
    seg_timings = {}
    t = 0.0
    for s in script["segments"]:
        s0 = t
        for k in range(3):
            subtitles.append({"seg_id": s["id"], "start": round(t, 2), "end": round(t + 2.7, 2), "text": f"{s['id']}分句{k+1}测试字幕"})
            t += 2.7
        seg_timings[s["id"]] = {"start": round(s0, 2), "end": round(t, 2)}

    bundle = {
        "script": script,
        "voice_meta": {"total_duration": t, "paragraphs": st["paragraphs"]},
        "subtitles_aligned": {"seg_timings": seg_timings, "subtitles": subtitles},
        "broll_plan": {"visuals": [], "details": []},
    }

    # 1. Locate paragraph 7+ (well past legacy para 1..5 cap!)
    late_seg_id = "seg_21"
    late_t = seg_timings[late_seg_id]["start"] + 1.0
    loc = locate_at_time(late_t, bundle, profile)
    assert loc["valid"] is True
    assert loc["seg_id"] == late_seg_id
    assert loc["para_idx"] > 5

    # 2. Reroll audio on paragraph > 5 must succeed
    rr = validate_and_normalize_rework_item(
        {"kind": "executable", "action": "reroll_audio", "time_sec": late_t, "params": {"speed_tier": "normal"}},
        bundle, profile, {"speed_tiers": {"slow": 1.04, "normal": 1.09, "fast": 1.13}},
    )
    assert rr["kind"] == "executable"
    assert rr["params"]["para_idx"] == loc["para_idx"]

    # 3. Edit info_card on an info_card segment must succeed at ¥0
    card_seg_id = st["info_card_segs"][0]
    card_t = seg_timings[card_seg_id]["start"] + 1.0
    loc_card = locate_at_time(card_t, bundle, profile)
    assert loc_card["is_info_card"] is True
    assert "edit_info_card" in loc_card["applicable_quick_actions"]
    ic_item = validate_and_normalize_rework_item(
        {
            "kind": "executable",
            "action": "edit_info_card",
            "time_sec": card_t,
            "params": {"card_spec": {"template": "metric_callout", "heading": "新标题", "metric": "80%", "subtext": "测试说明"}},
        },
        bundle, profile, {},
    )
    assert ic_item["kind"] == "executable"
    assert ic_item["est_cost_cny"] == 0.0
    plan = build_consolidated_rework_plan([ic_item], bundle, profile, {})
    assert card_seg_id in plan["merged_summary"]["edit_info_cards"]

    # 4. Verify compile_natural_language_rework prompt includes late subtitle (> index 50, no [:50] truncation!)
    captured_prompts: list[str] = []

    def _fake_chat(msgs, model=None, max_tokens=None):
        captured_prompts.append(msgs[0]["content"])
        return {"items": [{"kind": "executable", "action": "edit_subtitle", "time_sec": late_t, "params": {"new_text": "修正后的末段字幕"}}]}, {"est_cny": 0.001}

    compiled = compile_natural_language_rework("这里改一下错字", late_t, bundle, profile, {}, chat_fn=_fake_chat)
    assert captured_prompts and f"{late_seg_id}分句1测试字幕" in captured_prompts[0]
    assert compiled["items"][0]["kind"] == "executable"


def test_server_api_capacity_estimate_and_audio_review_gate(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    import studio.server as srv

    runs_root = tmp_path / "runs"
    runs_root.mkdir()
    monkeypatch.setattr(srv, "RUNS_ROOT", runs_root)
    monkeypatch.setattr(srv, "JOB_MANAGER", srv.StudioJobManager(runs_root))
    monkeypatch.setenv("STUDIO_TRANSCRIPT_ROOTS", str(tmp_path))

    # Prepare transcript inside allowed root + medium run
    tr = tmp_path / "demo_live.txt"
    tr.write_text("\n".join(f"L{i} 北航计算机学院复试考核真实细则与科研论文准备建议。" for i in range(1, 150)), encoding="utf-8")

    # Stub preflight for this mocked audio-review-gate plumbing test (separate tests verify real preflight blocking!)
    monkeypatch.setattr(
        srv,
        "check_task_preflight",
        lambda *a, **kw: {"ok": True, "ready": True, "blocking": [], "warnings": []},
    )

    run_dir = runs_root / "b1" / "med_01"
    run_dir.mkdir(parents=True)
    script = _make_medium_script()
    atomic_write_json(run_dir / "script.json", script)
    init_or_load_state(run_dir, topic_id="med_01", review_status="script_pending", source={"live_name": "demo_live", "duration_tier": "medium"}, is_archived=False)

    # Stub submit_auto_produce to verify pause_after_audio & resume_from_audio plumbing without spending money
    calls: list[dict] = []

    def _fake_submit(run_id, rdir, idempotency_key, force=False, pause_after_audio=False, resume_from_audio=False):
        calls.append({"run_id": run_id, "pause_after_audio": pause_after_audio, "resume_from_audio": resume_from_audio})
        if pause_after_audio:
            from pipeline.v4.common import update_state_atomic
            update_state_atomic(rdir, lambda s: s.update({"review_status": "audio_review_pending"}))
        return {"job_id": "job_test", "status": "done", "pause_after_audio": pause_after_audio, "resume_from_audio": resume_from_audio}

    monkeypatch.setattr(srv.JOB_MANAGER, "submit_auto_produce", _fake_submit)
    client = TestClient(srv.app)

    # 1. Capacity check API
    r_cap = client.post(
        "/api/video/livestreams/check-capacity",
        json={"transcript": str(tr), "topics": [{"topic_id": "t1", "line_ranges": [[1, 120]], "core_points": ["a"]}], "duration_tier": "medium"},
    )
    assert r_cap.status_code == 200
    assert r_cap.json()["status"] == "sufficient"

    # 2. Estimate API
    run_id = "b1__med_01"
    r_est = client.get(f"/api/video/runs/{run_id}/estimate")
    assert r_est.status_code == 200
    assert r_est.json()["duration_tier"] == "medium"
    assert r_est.json()["anchor_count"] == 7

    # 3. Approve with pause_after_audio=True -> transitions cleanly to audio_review_pending
    r_app = client.post(f"/api/video/runs/{run_id}/script/approve", json={"expected_rev": 1, "pause_after_audio": True})
    assert r_app.status_code == 200
    assert r_app.json()["paused_after_audio"] is True
    assert calls[-1]["pause_after_audio"] is True

    # 4. Confirm audio and continue -> launches Phase B with resume_from_audio=True
    r_cont = client.post(f"/api/video/runs/{run_id}/audio/confirm-continue")
    assert r_cont.status_code == 200
    assert calls[-1]["resume_from_audio"] is True


def test_card_spec_qc_catches_degenerate_fallbacks_and_cleans_tagline():
    from pipeline.v4.step_script_gen import _sanitize_card_spec

    profile = load_profile()
    script = _make_medium_script()
    script["tagline"] = "BUAA_Admission / Late_Interview / Department_Matrix / Strategy"
    norm = _normalize_v5_script(script, "medium", profile)
    assert "_" not in norm["tagline"]
    assert _check_script_quality(norm, profile) == []

    # Synonym keys in _sanitize_card_spec should normalize cleanly
    mc = _sanitize_card_spec({"template": "metric_callout", "title": "北航双非占比", "value": "一大半双非", "description": "三十余人过半为双非"})
    assert mc["heading"] == "北航双非占比"
    assert mc["metric"] == "一大半双非"

    # Degenerate fallback cards must be rejected by _check_script_quality so auto-repair fixes them
    bad = json.loads(json.dumps(norm))
    for s in bad["segments"]:
        if s["visual_type"] == "info_card" and s["card_spec"]["template"] == "compare_table":
            s["card_spec"] = _sanitize_card_spec({"template": "compare_table"}, fallback_heading="双非友好度", fallback_text="北航对双非友好")
        elif s["visual_type"] == "info_card" and s["card_spec"]["template"] == "timeline_steps":
            s["card_spec"] = _sanitize_card_spec({"template": "timeline_steps"}, fallback_heading="时间轴", fallback_text="早早被锁定")
        elif s["visual_type"] == "info_card" and s["card_spec"]["template"] == "metric_callout":
            s["card_spec"] = _sanitize_card_spec({"template": "metric_callout"}, fallback_heading="中强985里的破局特例到底有多友好", fallback_text="一大半双非")
    errs = _check_script_quality(bad, profile)
    assert any("compare_table" in e for e in errs)
    assert any("timeline_steps" in e for e in errs)
    assert any("metric_callout" in e for e in errs)

