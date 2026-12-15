#!/usr/bin/env python3
"""Targeted regression tests for UX & workflow fixes:
1. Touching-boundary subtitle click / locate_at_time never jumps to previous segment.
2. Full-sentence search & @seg_id targeting for text edits (fixes false '未在当前字幕找到').
3. Mandatory 3-level edit_scope (subtitle_only / subtitle_audio / subtitle_audio_lipsync) enforcement.
4. Registered historical pool/run transcript whitelist auto-allow (while blocking arbitrary external paths).
5. Livestream media fingerprint deduplication & safe cleanup data-integrity guards.
"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.common import atomic_write_json, load_profile
from pipeline.v4.job_orchestrator import _validate_transcript_path, is_allowed_transcript_path
from pipeline.v4.livestream_transcriber import (
    LivestreamTranscribeManager,
    cleanup_livestream_item,
    compute_media_fingerprint,
)
from pipeline.v4.rework_engine import (
    _apply_delete_segments,
    build_consolidated_rework_plan,
    compile_natural_language_rework,
    execute_rework_plan,
    locate_at_time,
    validate_and_normalize_rework_item,
)


def _make_sample_bundle() -> dict:
    return {
        "script": {
            "schema_version": "v4.2",
            "title_recommended": {"line1": "高校导师考核大改制", "line2": "科研论文成保研硬通货"},
            "segments": [
                {
                    "id": "seg_01",
                    "text": "很多同学以为保研只看绩点和竞赛，其实高校考核改制后，科研论文成了导师选人的核心依据。",
                    "visual_type": "avatar",
                },
                {
                    "id": "seg_02",
                    "text": "以北航为例，去年年底推行三年合同制考核，年初一口气辞退了十几个没达标的老师。",
                    "visual_type": "broll",
                },
            ],
        },
        "voice_meta": {"total_duration": 14.0},
        "broll_plan": {"visuals": [], "details": []},
        "subtitles_aligned": {
            "seg_timings": {
                "seg_01": {"start": 0.0, "end": 7.02},
                "seg_02": {"start": 7.02, "end": 14.0},
            },
            "subtitles": [
                {"start": 0.0, "end": 1.8, "text": "很多同学以为保研只看绩点", "seg_id": "seg_01"},
                {"start": 1.8, "end": 2.5, "text": "和竞赛", "seg_id": "seg_01"},
                {"start": 2.5, "end": 4.4, "text": "其实高校考核改制后", "seg_id": "seg_01"},
                {"start": 4.4, "end": 7.02, "text": "科研论文成了导师选人的核心依据", "seg_id": "seg_01"},
                {"start": 7.02, "end": 10.5, "text": "以北航为例去年年底推行三年合同制考核", "seg_id": "seg_02"},
                {"start": 10.5, "end": 14.0, "text": "年初一口气辞退了十几个没达标的老师", "seg_id": "seg_02"},
            ],
        },
    }


def test_locate_at_time_touching_boundary_picks_clicked_next_segment():
    profile = load_profile()
    bundle = _make_sample_bundle()
    # Exact touching boundary 7.02 must resolve to seg_02, never seg_01
    loc_exact = locate_at_time(7.02, bundle, profile)
    assert loc_exact["valid"] is True
    assert loc_exact["seg_id"] == "seg_02"

    # Small gap between seg_01 (end=7.00) and seg_02 (start=7.02): browser snap 7.01 resolves to seg_02
    bundle["subtitles_aligned"]["seg_timings"]["seg_01"]["end"] = 7.00
    loc_snap = locate_at_time(7.01, bundle, profile)
    assert loc_snap["valid"] is True
    assert loc_snap["seg_id"] == "seg_02"


def test_full_sentence_search_and_mandatory_edit_scope(tmp_path: pathlib.Path):
    profile = load_profile()
    bundle = _make_sample_bundle()
    settings = {"speed_tiers": {"slow": 1.04, "normal": 1.09, "fast": 1.13}, "budgets": {"rework_confirm_threshold_cny": 1.0}}

    def _fake_chat(msgs, model=None, max_tokens=None):
        return (
            {
                "items": [
                    {
                        "kind": "executable",
                        "action": "edit_subtitle",
                        "time_sec": 2.0,
                        "params": {"find_text": "高校考核改制后", "replace_text": "高校考核结束后"},
                    }
                ]
            },
            {"est_cny": 0.001},
        )

    # Even when paused at 2.0s ("和竞赛"), full-sentence search finds card [2] "其实高校考核改制后" inside seg_01!
    compiled = compile_natural_language_rework(
        "把高校考核改制后改成高校考核结束后",
        2.0,
        bundle,
        profile,
        settings,
        chat_fn=_fake_chat,
        seg_id="seg_01",
        require_scope=True,
    )
    assert len(compiled["items"]) == 1
    item = compiled["items"][0]
    assert item["kind"] == "executable"
    assert item["scope_missing"] is True
    assert item["params"]["sub_idx"] == 2
    assert item["params"]["new_text"] == "其实高校考核结束后"
    assert "高校考核结束后" in item["params"]["new_seg_text"]

    # Mandatory guard: plan reports missing_scope_count=1 and execute refuses to run
    plan_missing = build_consolidated_rework_plan([item], bundle, profile, settings)
    assert plan_missing["missing_scope_count"] == 1
    assert len(plan_missing["pending_scope_items"]) == 1
    with pytest.raises(ValueError, match="未选择改动类型"):
        execute_rework_plan(tmp_path, plan_missing, profile, dry_run=True)

    # Scope 1: subtitle_only -> ¥0, no audio reroll, no lipsync
    it_sub = {**item, "params": {**item["params"], "edit_scope": "subtitle_only"}}
    plan_sub = build_consolidated_rework_plan([it_sub], bundle, profile, settings)
    assert plan_sub["missing_scope_count"] == 0
    assert plan_sub["est_cost_cny"] == 0.0
    assert plan_sub["merged_summary"]["reroll_audio_paras"] == []
    assert plan_sub["merged_summary"]["patch_lipsync_segs"] == []
    assert plan_sub["merged_summary"]["edit_subtitle_indices"] == [2]

    # Scope 2: subtitle_audio -> updates script + rerolls para 1, deliberately SKIPS lipsync
    it_aud = {**item, "params": {**item["params"], "edit_scope": "subtitle_audio"}}
    plan_aud = build_consolidated_rework_plan([it_aud], bundle, profile, settings)
    assert plan_aud["missing_scope_count"] == 0
    assert plan_aud["est_cost_cny"] == 0.03
    assert plan_aud["merged_summary"]["reroll_audio_paras"] == [1]
    assert plan_aud["merged_summary"]["patch_lipsync_segs"] == []
    assert len(plan_aud["merged_summary"]["edit_script_segs"]) == 1

    # Scope 3: subtitle_audio_lipsync on avatar seg_01 -> updates script + rerolls para 1 + patches seg_01 lipsync
    it_ls = {**item, "params": {**item["params"], "edit_scope": "subtitle_audio_lipsync"}}
    plan_ls = build_consolidated_rework_plan([it_ls], bundle, profile, settings)
    assert plan_ls["missing_scope_count"] == 0
    assert plan_ls["merged_summary"]["reroll_audio_paras"] == [1]
    assert plan_ls["merged_summary"]["patch_lipsync_segs"] == ["seg_01"]
    assert plan_ls["est_cost_cny"] > 0.03

    # Cross-card spanning phrase ("以为保研只看绩点和竞赛" spans sub[0] + sub[1] inside seg_01!)
    span_item = validate_and_normalize_rework_item(
        {
            "kind": "executable",
            "action": "edit_subtitle",
            "time_sec": 0.04,
            "seg_id": "seg_01",
            "params": {
                "seg_id": "seg_01",
                "find_text": "以为保研只看绩点和竞赛",
                "replace_text": "以为保研只看成绩和比赛",
                "edit_scope": "subtitle_only",
                "scope_required": True,
            },
        },
        bundle,
        profile,
        settings,
    )
    assert span_item["kind"] == "executable"
    assert len(span_item["params"]["sub_overrides"]) == 2
    assert span_item["params"]["sub_overrides"][0]["new_text"] == "很多同学以为保研只看成绩和比赛"
    assert span_item["params"]["sub_overrides"][1]["new_text"] == ""
    assert "以为保研只看成绩和比赛" in span_item["params"]["new_seg_text"]

    # Pure deletion of a phrase inside a sentence (replace_text == "")
    del_item = validate_and_normalize_rework_item(
        {
            "kind": "executable",
            "action": "edit_subtitle",
            "time_sec": 2.5,
            "seg_id": "seg_01",
            "params": {
                "seg_id": "seg_01",
                "find_text": "其实",
                "replace_text": "",
                "edit_scope": "subtitle_audio",
                "scope_required": True,
            },
        },
        bundle,
        profile,
        settings,
    )
    assert del_item["kind"] == "executable"
    assert del_item["label"] == "删文字：「其实」"
    assert "其实" not in del_item["params"]["new_seg_text"]


def test_registered_pool_transcript_auto_allowed_while_arbitrary_blocked(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    import pipeline.v4.job_orchestrator as jo

    ext_dir = tmp_path / "external_live" / "主播版_历史"
    ext_dir.mkdir(parents=True)
    ext_txt = ext_dir / "normalized.txt"
    ext_txt.write_text("\n".join([f"第{i}行保研直播原话内容足够长用来通过校验测试" for i in range(30)]), encoding="utf-8")

    unreg_txt = tmp_path / "unregistered_secret.txt"
    unreg_txt.write_text("x" * 500, encoding="utf-8")

    pools_dir = tmp_path / "livestreams" / "_pools"
    pools_dir.mkdir(parents=True)
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir(parents=True)
    monkeypatch.setattr(jo, "POOLS_DIR", pools_dir)
    monkeypatch.setattr(jo, "get_transcript_roots", lambda: [tmp_path / "livestreams"])

    # Before registering in pool: blocked
    assert not is_allowed_transcript_path(ext_txt, runs_root=runs_dir)

    # Register in pool cache -> automatically allowed without rewriting path!
    atomic_write_json(pools_dir / "live_test.json", {"transcript_path": str(ext_txt), "topics": []})
    assert is_allowed_transcript_path(ext_txt, runs_root=runs_dir)
    assert _validate_transcript_path(ext_txt, runs_root=runs_dir) == ext_txt.resolve()

    # Unregistered external file stays strictly blocked!
    assert not is_allowed_transcript_path(unreg_txt, runs_root=runs_dir)


def test_livestream_transcriber_dedup_and_safe_cleanup(tmp_path: pathlib.Path):
    lroot = tmp_path / "livestreams"
    runs_root = tmp_path / "runs"
    media_dir = lroot / "raw_mp4"
    media_dir.mkdir(parents=True)
    runs_root.mkdir(parents=True)

    fake_mp4 = media_dir / "live_demo.mp4"
    fake_mp4.write_bytes(b"FAKE_MP4_DATA_" * 10000)
    fp = compute_media_fingerprint(fake_mp4)

    # Simulate already-transcribed transcript + meta
    out_dir = lroot / "live_demo"
    out_dir.mkdir(parents=True)
    txt_path = out_dir / "normalized.txt"
    txt_path.write_text("\n".join([f"这是第{i}行保研直播转录文本内容" for i in range(25)]), encoding="utf-8")
    atomic_write_json(
        out_dir / "transcribe_meta.json",
        {
            "schema_version": "1.0",
            "live_name": "live_demo",
            "media_fp": fp,
            "source_media_path": str(fake_mp4.resolve()),
            "source_media_name": fake_mp4.name,
            "source_media_size_bytes": fake_mp4.stat().st_size,
            "source_media_exists": True,
            "transcript_path": str(txt_path.resolve()),
            "lines": 25,
            "duration_sec": 120.0,
            "transcribed_at": "2026-12-14T08:00:00Z",
        },
    )

    mgr = LivestreamTranscribeManager(livestreams_root=lroot)
    discovered = mgr.discover_media()
    assert len(discovered) == 1
    assert discovered[0]["status"] == "transcribed"

    # Enqueueing same media must reuse cache (never re-transcribe!)
    res = mgr.enqueue_media(fake_mp4)
    assert res["status"] == "transcribed"
    assert res["reused"] is True

    # Link a run to this transcript -> transcript_and_pool cleanup MUST be blocked!
    run_dir = runs_root / "batch_01" / "topic_01"
    run_dir.mkdir(parents=True)
    atomic_write_json(
        run_dir / "state.json",
        {"review_status": "script_pending", "source": {"transcript_path": str(txt_path.resolve())}},
    )
    with pytest.raises(ValueError, match="已有 1 篇文案"):
        cleanup_livestream_item(txt_path, mode="transcript_and_pool", runs_root=runs_root, livestreams_root=lroot)
    assert txt_path.is_file()

    # media_only cleanup MUST succeed, removing ONLY fake_mp4 while keeping normalized.txt intact!
    res_clean = cleanup_livestream_item(txt_path, mode="media_only", runs_root=runs_root, livestreams_root=lroot)
    assert res_clean["ok"] is True
    assert not fake_mp4.exists()
    assert txt_path.is_file()


def test_delete_segment_audio_cut_and_timeline_shift(tmp_path: pathlib.Path):
    import subprocess
    from pipeline.v4.livestream_transcriber import probe_media_duration as probe_duration

    profile = load_profile()
    run_dir = tmp_path / "run_del"
    run_dir.mkdir(parents=True)

    # Generate a real 16.0s 24kHz mono WAV using FFmpeg
    voice_wav = run_dir / "voice.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=16", "-ar", "24000", "-ac", "1", str(voice_wav)],
        check=True,
    )
    assert abs(probe_duration(voice_wav) - 16.0) < 0.05

    script = {
        "schema_version": "v5.0",
        "duration_tier": "short",
        "title_recommended": {"line1": "测试标题", "line2": "副标题"},
        "paragraphs": [
            {"para_id": "para_01", "chapter_id": None, "seg_ids": ["seg_01", "seg_02"], "speed": 1.09},
            {"para_id": "para_02", "chapter_id": None, "seg_ids": ["seg_03", "seg_04"], "speed": 1.09},
        ],
        "segments": [
            {"id": "seg_01", "text": "第一句开场露脸", "visual_type": "avatar"},
            {"id": "seg_02", "text": "第二句要被整句删掉", "visual_type": "broll"},
            {"id": "seg_03", "text": "第三句后面露脸锚点", "visual_type": "avatar"},
            {"id": "seg_04", "text": "点击左下角关注我", "visual_type": "cta"},
        ],
    }
    subs = {
        "seg_timings": {
            "seg_01": {"start": 0.0, "end": 4.0},
            "seg_02": {"start": 4.0, "end": 8.0},
            "seg_03": {"start": 8.0, "end": 12.0},
            "seg_04": {"start": 12.0, "end": 16.0},
        },
        "subtitles": [
            {"start": 0.0, "end": 4.0, "text": "第一句开场露脸", "seg_id": "seg_01"},
            {"start": 4.0, "end": 8.0, "text": "第二句要被整句删掉", "seg_id": "seg_02"},
            {"start": 8.0, "end": 12.0, "text": "第三句后面露脸锚点", "seg_id": "seg_03"},
            {"start": 12.0, "end": 16.0, "text": "点击左下角关注我", "seg_id": "seg_04"},
        ],
    }
    manifest = {
        "schema_version": "v5.0_chunks",
        "fps": 25,
        "chunks": [
            {"seg_id": "seg_01", "f0": 0, "f1": 100, "start_sec": 0.0, "end_sec": 4.0, "nf": 100, "dur": 4.0, "src_mp4": "/tmp/a1.mp4"},
            {"seg_id": "seg_03", "f0": 200, "f1": 300, "start_sec": 8.0, "end_sec": 12.0, "nf": 100, "dur": 4.0, "src_mp4": "/tmp/a3.mp4"},
        ],
    }
    broll = {
        "visuals": [
            {"start": 4.0, "end": 8.0, "src": "/tmp/b2.mp4", "seg_id": "seg_02"},
            {"start": 12.0, "end": 16.0, "src": "/tmp/b4.mp4", "seg_id": "seg_04"},
        ],
        "details": [
            {"start": 4.0, "end": 8.0, "seg_id": "seg_02", "asset_type": "video"},
            {"start": 12.0, "end": 16.0, "seg_id": "seg_04", "asset_type": "photo"},
        ],
    }
    atomic_write_json(run_dir / "script.json", script)
    atomic_write_json(run_dir / "subtitles_aligned.json", subs)
    atomic_write_json(run_dir / "voice_meta.json", {"total_duration": 16.0, "paragraphs": script["paragraphs"]})
    atomic_write_json(run_dir / "avatar_chunks_manifest.json", manifest)
    atomic_write_json(run_dir / "broll_plan.json", broll)
    atomic_write_json(run_dir / "subtitle_overrides.json", {"items": [{"sub_idx": 2, "old_text": "第三句后面露脸锚点", "new_text": "第三句已改字"}]})

    bundle = {"script": script, "subtitles_aligned": subs, "voice_meta": {"total_duration": 16.0}, "broll_plan": broll}
    # CTA deletion must be blocked
    cta_del = validate_and_normalize_rework_item(
        {"kind": "executable", "action": "delete_segment", "time_sec": 13.0, "seg_id": "seg_04"},
        bundle, profile, {},
    )
    assert cta_del["kind"] == "unsupported"

    # Normal segment deletion validates at ¥0
    seg2_del = validate_and_normalize_rework_item(
        {"kind": "executable", "action": "delete_segment", "time_sec": 5.0, "seg_id": "seg_02"},
        bundle, profile, {},
    )
    assert seg2_del["kind"] == "executable"
    assert seg2_del["est_cost_cny"] == 0.0

    plan = build_consolidated_rework_plan([seg2_del], bundle, profile, {})
    assert plan["merged_summary"]["delete_segs"] == ["seg_02"]
    assert plan["est_cost_cny"] == 0.0

    # Execute actual FFmpeg audio snip & timeline shift
    res = _apply_delete_segments(run_dir, ["seg_02"], profile)
    assert res["deleted"] == ["seg_02"]
    assert abs(res["removed_sec"] - 4.0) < 0.05
    assert abs(probe_duration(voice_wav) - 12.0) < 0.08

    # Verify all downstream tracks shifted forward by 4.0s cleanly
    new_script = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
    assert [s["id"] for s in new_script["segments"]] == ["seg_01", "seg_03", "seg_04"]

    new_subs = json.loads((run_dir / "subtitles_aligned.json").read_text(encoding="utf-8"))
    assert "seg_02" not in new_subs["seg_timings"]
    assert abs(new_subs["seg_timings"]["seg_03"]["start"] - 4.0) < 0.05
    assert abs(new_subs["seg_timings"]["seg_04"]["start"] - 8.0) < 0.05

    new_man = json.loads((run_dir / "avatar_chunks_manifest.json").read_text(encoding="utf-8"))
    ch3 = next(c for c in new_man["chunks"] if c["seg_id"] == "seg_03")
    assert abs(ch3["start_sec"] - 4.0) < 0.05
    assert ch3["f0"] == 100 and ch3["nf"] == 100 and ch3["f1"] == 200

    new_ov = json.loads((run_dir / "subtitle_overrides.json").read_text(encoding="utf-8"))
    assert len(new_ov["items"]) == 1 and new_ov["items"][0]["sub_idx"] == 1


def test_wavespeed_lipsync_resume_skips_completed_chunk_without_temp_input(tmp_path: pathlib.Path):
    from pipeline.v4.step_lipsync import _submit_and_download_chunks_wavespeed

    out_mp4 = tmp_path / "avatar_chunks" / "synced_seg_01.mp4"
    out_mp4.parent.mkdir(parents=True)
    out_mp4.write_bytes(b"0" * 20000)

    ledger_path = tmp_path / "ws_tasks.json"
    atomic_write_json(
        ledger_path,
        {"tasks": {"ws_old_fp": {"seg_id": "seg_01", "taskId": "tid_ok", "consumeUsd": 0.07, "consumeMoney": 0.51}}},
    )

    chunks = [
        {
            "seg_id": "seg_01",
            "dur": 6.8,
            "in_mp4": str(tmp_path / "rh_chunks" / "missing_chunk_1_seg_01_in.mp4"),
            "in_wav": str(tmp_path / "rh_chunks" / "missing_chunk_1_seg_01_in.wav"),
            "out_mp4": str(out_mp4),
        }
    ]
    money, usd = _submit_and_download_chunks_wavespeed(
        api_key="dummy",
        model_slug="wavespeed-ai/latentsync",
        max_concurrent=1,
        chunks=chunks,
        ledger_path=ledger_path,
    )
    assert chunks[0].get("_done") is True
    assert chunks[0].get("taskId") == "tid_ok"
    assert abs(money - 0.51) < 1e-4 and abs(usd - 0.07) < 1e-4


def test_derivatives_api_supports_duration_tier_and_capacity(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    from fastapi.testclient import TestClient
    import studio.server as srv
    import pipeline.v4.job_orchestrator as jo

    lroot = tmp_path / "livestreams"
    pools_dir = lroot / "_pools"
    runs_root = tmp_path / "runs"
    (lroot / "live_demo").mkdir(parents=True)
    pools_dir.mkdir(parents=True)
    run_dir = runs_root / "batch_1" / "topic_01"
    run_dir.mkdir(parents=True)

    tpath = lroot / "live_demo" / "normalized.txt"
    tpath.write_text("\n".join([f"第{i}行真实保研直播干货内容讲解科研论文和导师考核标准" for i in range(1, 120)]), encoding="utf-8")
    atomic_write_json(
        run_dir / "state.json",
        {
            "review_status": "script_pending",
            "source": {
                "transcript_path": str(tpath),
                "live_name": "live_demo",
                "mother_topic_id": "topic_01",
                "mother_title": "导师考核与科研论文",
                "line_ranges": [[1, 100]],
            },
        },
    )
    atomic_write_json(
        run_dir / "topic.json",
        {
            "topic_id": "topic_01",
            "mother_topic_id": "topic_01",
            "mother_title": "导师考核与科研论文",
            "title_line1": "导师考核大变天",
            "title_line2": "论文成硬通货",
            "transcript": str(tpath),
            "line_ranges": [[1, 100]],
        },
    )

    monkeypatch.setattr(srv, "RUNS_ROOT", runs_root)
    monkeypatch.setattr(jo, "POOLS_DIR", pools_dir)
    monkeypatch.setattr(jo, "get_transcript_roots", lambda: [lroot])

    captured: dict = {}

    def _fake_submit(tp, **kwargs):
        captured["tp"] = str(tp)
        captured.update(kwargs)
        return {"job_id": "batch_fake", "status": "queued"}

    monkeypatch.setattr(srv.JOB_MANAGER, "submit_livestream_batch", _fake_submit)
    monkeypatch.setattr(
        srv,
        "suggest_derivative_angles",
        lambda **kwargs: {"angles": [{"name": "反常识切入", "description": "拆误区", "hook_preview": "别再盲目刷竞赛"}]},
    )

    client = TestClient(srv.app)
    run_id = "batch_1__topic_01"

    r_ang = client.get(f"/api/video/runs/{run_id}/derivative-angles")
    assert r_ang.status_code == 200
    d_ang = r_ang.json()
    assert "capacity_by_tier" in d_ang
    assert set(d_ang["capacity_by_tier"].keys()) == {"short", "medium", "long"}

    r_sub = client.post(
        f"/api/video/runs/{run_id}/derivatives",
        json={
            "angles": [{"name": "反常识切入", "description": "拆误区", "hook_preview": "别再盲目刷竞赛"}],
            "duration_tier": "medium",
        },
    )
    assert r_sub.status_code == 200
    assert r_sub.json()["duration_tier"] == "medium"
    assert captured["duration_tier"] == "medium"


def test_suggest_selection_rewrite_options_ai_and_fallback():
    from pipeline.v4.script_rewrite import suggest_selection_rewrite_options

    script = {
        "segments": [
            {"id": "seg_01", "text": "双非想保研冲顶尖985，很多人觉得希望不大，但我一直建议重点看北航。", "visual_type": "avatar"},
            {"id": "seg_02", "text": "第一个关键点，北航是各个学院完全分开、独立招生的。", "visual_type": "avatar"},
            {"id": "seg_03", "text": "学校没有统一卡双非排名的系统，每个学院标准不同。", "visual_type": "broll_full"},
        ]
    }
    quotes = {"excerpts": [{"line_start": 10, "line_end": 15, "text": "北航每个学院都是各招各的，没有全校统一卡双非的系统。"}]}
    seg2_text = script["segments"][1]["text"]
    span = "北航是各个学院完全分开、独立招生的。"
    s_off = seg2_text.index(span)
    e_off = s_off + len(span)

    # 1) AI response filters generic clichés & returns 3 tailored options
    def _fake_chat(msgs, model="deepseek-flash", max_tokens=512):
        assert "[[北航是各个学院完全分开、独立招生的。]]" in msgs[0]["content"]
        return (
            {
                "options": [
                    {"label": "更口语", "instruction": "泛泛口语", "hint": "会被过滤"},
                    {"label": "点出各招各的", "instruction": "用直播原话“各招各的”替代书面语，突出没有全校一刀切", "hint": "用原话表达更接地气"},
                    {"label": "强调反差机会", "instruction": "强调与其他985统一卡门槛不同，突出双非机会", "hint": "对比其他985更容易抓人"},
                    {"label": "拆短加强重音", "instruction": "把独立招生拆成短促强调句，出镜口播更有节奏", "hint": "出镜重点句适合加停顿"},
                ]
            },
            {"est_cny": 0.0005},
        )

    res_ai = suggest_selection_rewrite_options(
        script=script,
        seg_id="seg_02",
        start_offset=s_off,
        end_offset=e_off,
        expected_span=span,
        source_quotes=quotes,
        chat_fn=_fake_chat,
    )
    assert res_ai["ok"] is True
    assert res_ai["source"] == "ai"
    assert len(res_ai["options"]) == 3
    labels = [o["label"] for o in res_ai["options"]]
    assert "更口语" not in labels
    assert labels == ["点出各招各的", "强调反差机会", "拆短加强重音"]

    # 2) Graceful fallback to deterministic sentence-aware heuristics when LLM raises
    def _boom(*args, **kwargs):
        raise RuntimeError("network timeout")

    res_fb = suggest_selection_rewrite_options(
        script=script,
        seg_id="seg_01",
        start_offset=0,
        end_offset=10,
        expected_span=script["segments"][0]["text"][:10],
        source_quotes=quotes,
        chat_fn=_boom,
    )
    assert res_fb["ok"] is True
    assert res_fb["source"] == "heuristic"
    assert len(res_fb["options"]) == 3
    assert any("反问" in o["label"] or "结论" in o["label"] for o in res_fb["options"])


def test_suggest_selection_api_endpoint_with_unsaved_text(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    from fastapi.testclient import TestClient
    import studio.server as srv

    runs_root = tmp_path / "runs"
    run_dir = runs_root / "batch_x" / "topic_01"
    run_dir.mkdir(parents=True)
    atomic_write_json(run_dir / "state.json", {"review_status": "script_pending", "script_rev": 1})
    atomic_write_json(run_dir / "topic.json", {"topic_id": "topic_01", "title_line1": "测试", "title_line2": "副标"})
    atomic_write_json(
        run_dir / "script.json",
        {
            "title_recommended": {"line1": "测试", "line2": "副标"},
            "segments": [
                {"id": "seg_01", "text": "旧的句子内容", "visual_type": "avatar"},
            ],
        },
    )
    monkeypatch.setattr(srv, "RUNS_ROOT", runs_root)
    monkeypatch.setattr(
        srv,
        "suggest_selection_rewrite_options",
        lambda **kwargs: {
            "ok": True,
            "seg_id": kwargs["seg_id"],
            "span": kwargs["expected_span"],
            "options": [
                {"label": "补案例佐证", "instruction": "结合原话补细节", "hint": "更有真实感"},
                {"label": "改反问钩子", "instruction": "开头改反问", "hint": "留住前3秒"},
                {"label": "去冗余提速", "instruction": "删虚词提节奏", "hint": "口播更干脆"},
            ],
            "source": "ai",
            "est_cost_cny": 0.0004,
        },
    )

    client = TestClient(srv.app)
    r = client.post(
        "/api/video/runs/batch_x__topic_01/script/suggest-selection",
        json={
            "seg_id": "seg_01",
            "start_offset": 0,
            "end_offset": 6,
            "expected_span": "刚改还没保存",
            "current_seg_text": "刚改还没保存的新句子",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["source"] == "ai"
    assert len(body["options"]) == 3
