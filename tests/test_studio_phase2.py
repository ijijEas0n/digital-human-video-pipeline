#!/usr/bin/env python3
"""Zero-cost automated test suite for Studio Phase 2 backend gates, QA, time-lock, rework, and v4 regression."""
from __future__ import annotations

import importlib
import json
import math
import os
import pathlib
import shutil
import subprocess
import sys
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.common import (
    analyze_wav_metrics,
    analyze_wav_windows,
    atomic_write_json,
    compute_script_hash,
    init_or_load_state,
    load_profile,
    load_voice_preset,
)
from pipeline.v4.job_orchestrator import StudioJobManager
from pipeline.v4.rework_engine import (
    ReworkOverflowError,
    build_consolidated_rework_plan,
    compile_natural_language_rework,
    execute_rework_plan,
    locate_at_time,
    validate_and_normalize_rework_item,
)
from pipeline.v4.script_rewrite import (
    rewrite_full_script_candidate,
    rewrite_selection_candidate,
    save_script_with_rev_guard,
)
from pipeline.v4.step_audio import evaluate_paragraph_qa, fit_paragraph_to_slot
from pipeline.v4.studio_config import load_studio_settings
from pipeline.v4.version_store import get_version_bundle, snapshot_current_to_version


def _make_valid_script(line1: str = "工科转算法先发论文", line2: str = "靠成果比刷题更稳") -> dict:
    avatar_ids = {"seg_01", "seg_04", "seg_07", "seg_10", "seg_13", "seg_14"}
    sample_texts = [
        "传统工科想转人工智能算法方向，卡住你的往往不是代码刷题，而是真实的研究经历。",
        "很多同学把大把时间花在刷题上，觉得刷题量够了就能顺利拿到算法岗机会。",
        "但对机械和土木同学来说，刷题只能证明你会做题，很难向导师证明你能做研究。",
        "第一件事，先把论文当成转方向的主线，不要把刷题当成准备的全部内容。",
        "一篇完整的科研论文，能同时体现你的问题定义、实验设计和数据分析能力。",
        "导师在夏令营看简历时，更愿意相信这些能被核验的研究痕迹，而不是刷题总数。",
        "第二件事，传统工科背景并不是负担，关键在于把它和算法方向自然结合起来。",
        "你可以从本专业的真实工程痛点出发，找一个小切口，用算法方法做出改进。",
        "这样既用上了原有的工程积累，也能让整个研究问题显得非常具体和可信。",
        "第三件事，科研和论文要尽早开始，不要等到保研材料提交前才临时赶工。",
        "大二大三提前进组，跟着师兄师姐跑通实验流程，慢慢沉淀自己的方法和结果。",
        "代码和算法题可以放在后面作为补充，用来应对机试、笔试和基础知识考察。",
        "跨方向转人工智能拼的不是谁题刷得多，而是谁更早拿出能被验证的研究成果。",
        "如果你也在准备保研规划和转方向，点击左下角关注并预约直播，我在直播间讲细节。",
    ]
    segs = []
    for i, txt in enumerate(sample_texts, start=1):
        sid = f"seg_{i:02d}"
        segs.append({
            "id": sid,
            "text": txt,
            "guide_text": "点击左下角关注" if sid == "seg_14" else None,
            "visual_type": "avatar" if sid in avatar_ids else "broll_full",
            "broll_tags": [] if sid in avatar_ids else ["校园", "实验室"],
            "highlight": ["论文"] if "论文" in txt else [],
            "est_duration_sec": 5.0,
        })
    return {
        "title_recommended": {"id": "opt_1", "line1": line1, "line2": line2},
        "tagline": "Baoyan / AI / Research / Paper",
        "segments": segs,
        "tts_text_full": "".join(sample_texts),
    }


def _write_sine_wav(path: pathlib.Path, dur_sec: float, sr: int = 44100, amp: float = 0.25, lead_sil: float = 0.0, trail_sil: float = 0.0) -> None:
    t = np.linspace(0, dur_sec, int(round(dur_sec * sr)), endpoint=False)
    sig = (amp * np.sin(2 * math.pi * 440.0 * t)).astype(np.float32)
    if lead_sil > 0:
        sig = np.concatenate([np.zeros(int(round(lead_sil * sr)), dtype=np.float32), sig])
    if trail_sil > 0:
        sig = np.concatenate([sig, np.zeros(int(round(trail_sil * sr)), dtype=np.float32)])
    pcm = np.clip(np.round(sig * 32767.0), -32768, 32767).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _seed_video_run(run_dir: pathlib.Path, archived: bool = False) -> dict:
    script = _make_valid_script()
    run_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(run_dir / "script.json", script)
    if archived:
        # Legacy state without review_status
        atomic_write_json(run_dir / "state.json", {"schema_version": "v4.1", "topic_id": run_dir.name, "overall_status": "done", "steps": {}})
    else:
        st = init_or_load_state(
            run_dir,
            topic_id=run_dir.name,
            review_status="video_pending",
            source={"live_name": "主播版7", "batch_id": "test_batch"},
            is_archived=False,
        )
        st["script_locked"] = True
        st["approved_script_rev"] = 1
        st["video_version"] = 1
        atomic_write_json(run_dir / "state.json", st)

    # Create deterministic timings & subtitles & broll_plan & fake mp4/wav
    seg_timings = {}
    subs = []
    t = 0.0
    for i, s in enumerate(script["segments"]):
        seg_timings[s["id"]] = {"start": round(t, 2), "end": round(t + 5.0, 2)}
        subs.append({"start": round(t, 2), "end": round(t + 5.0, 2), "text": s["text"], "seg_id": s["id"]})
        t += 5.0
    atomic_write_json(run_dir / "subtitles_aligned.json", {"seg_timings": seg_timings, "subtitles": subs, "report": []})
    atomic_write_json(
        run_dir / "voice_meta.json",
        {
            "total_duration": t,
            "paragraphs": [
                {"para_id": "para_01", "seg_ids": ["seg_01", "seg_02", "seg_03"], "start": 0.0, "end": 15.0, "duration": 15.0, "speed": 1.09},
                {"para_id": "para_02", "seg_ids": ["seg_04", "seg_05", "seg_06"], "start": 15.0, "end": 30.0, "duration": 15.0, "speed": 1.10},
                {"para_id": "para_03", "seg_ids": ["seg_07", "seg_08", "seg_09"], "start": 30.0, "end": 45.0, "duration": 15.0, "speed": 1.09},
                {"para_id": "para_04", "seg_ids": ["seg_10", "seg_11", "seg_12"], "start": 45.0, "end": 60.0, "duration": 15.0, "speed": 1.10},
                {"para_id": "para_05", "seg_ids": ["seg_13", "seg_14"], "start": 60.0, "end": 70.0, "duration": 10.0, "speed": 1.08},
            ],
        },
    )
    atomic_write_json(
        run_dir / "broll_plan.json",
        {
            "video_shots": 1,
            "photo_shots": 0,
            "visuals": [{"start": 5.0, "end": 15.0, "src": "/fake/clip.mp4", "motion": "none"}],
            "details": [{"shot_idx": 0, "seg_id": "seg_02", "start": 5.0, "end": 15.0, "asset_id": "old_clip", "asset_type": "video", "src": "/fake/clip.mp4", "description": "旧素材"}],
        },
    )
    atomic_write_json(run_dir / "verify_result.json", {"pass": True, "final_size_mb": 10.0, "av_diff": 0.01, "dur_diff": 0.01, "warnings": []})
    (run_dir / "final.mp4").write_bytes(b"FAKE_MP4_V1_DATA")
    _write_sine_wav(run_dir / "voice.wav", 1.0)
    if not archived:
        snapshot_current_to_version(run_dir, 1, rework_summary={"origin": "test_v1"})
    return script


@pytest.fixture()
def studio_client(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    runs_dir = tmp_path / "runs"
    export_dir = tmp_path / "exports"
    runs_dir.mkdir()
    export_dir.mkdir()
    monkeypatch.setenv("STUDIO_RUNS_ROOT", str(runs_dir))
    monkeypatch.setenv("STUDIO_EXPORT_DIR", str(export_dir))

    import studio.server as srv

    srv = importlib.reload(srv)
    client = TestClient(srv.app)
    return client, srv, runs_dir, export_dir


# 1. Archive Isolation & Historical Data Protection
def test_archive_isolation_and_readonly_protection(studio_client):
    client, _srv, runs_dir, _export_dir = studio_client
    legacy_dir = runs_dir / "legacy_run"
    _seed_video_run(legacy_dir, archived=True)
    mtime_before = (legacy_dir / "state.json").stat().st_mtime_ns

    active_dir = runs_dir / "batch_01" / "topic_01"
    _seed_video_run(active_dir, archived=False)

    r = client.get("/api/video/runs")
    assert r.status_code == 200
    data = r.json()
    assert len(data["runs"]) == 1
    assert data["runs"][0]["run_id"] == "batch_01__topic_01"
    assert len(data["archived_runs"]) == 1
    assert data["archived_runs"][0]["run_id"] == "legacy_run"
    # Reading summaries must NEVER touch legacy state.json
    assert (legacy_dir / "state.json").stat().st_mtime_ns == mtime_before

    # Archived run rejects mutations with 403
    assert client.put("/api/video/runs/legacy_run/script", json={"script": _make_valid_script()}).status_code == 403
    assert client.post("/api/video/runs/legacy_run/script/approve", json={}).status_code == 403
    assert client.post("/api/video/runs/legacy_run/video/approve-export", json={"version": "v1"}).status_code == 403


# 2. Exact-Offset Selection Rewrite, Full Rewrite Validation & Rev Optimistic Lock
def test_script_rewrite_exact_offset_and_rev_guard(tmp_path: pathlib.Path):
    profile = load_profile()
    run_dir = tmp_path / "r_script"
    script = _make_valid_script()
    # Put repeated phrase in seg_02 to prove exact offset (not first match!)
    script["segments"][1]["text"] = "刷题不能代替科研，只靠刷题很难拿到算法岗机会。"
    run_dir.mkdir()
    atomic_write_json(run_dir / "script.json", script)
    init_or_load_state(run_dir, review_status="script_pending", is_archived=False)

    # Select the SECOND occurrence of "刷题" (offset 11..13)
    second_idx = script["segments"][1]["text"].rindex("刷题")

    def fake_chat_sel(_msgs, **_kw):
        return {"replacement": "盲目做题", "reason": "避免重复"}, {"est_cny": 0.001}

    res = rewrite_selection_candidate(
        script=script,
        base_script_rev=1,
        seg_id="seg_02",
        start_offset=second_idx,
        end_offset=second_idx + 2,
        expected_span="刷题",
        instruction="换个说法",
        source_quotes=None,
        profile=profile,
        chat_fn=fake_chat_sel,
    )
    assert res["ok"] is True
    assert res["full_segment_after"] == "刷题不能代替科研，只靠盲目做题很难拿到算法岗机会。"
    # Other 13 segments strictly byte-identical
    for i, s in enumerate(script["segments"]):
        if i != 1:
            assert res["candidate_script"]["segments"][i]["text"] == s["text"]

    # Full rewrite returning broken 10-segment output MUST NOT overwrite original
    def fake_chat_broken(_msgs, **_kw):
        return {"title_recommended": {"line1": "坏", "line2": "稿"}, "segments": script["segments"][:10]}, {"est_cny": 0.01}

    bad_full = rewrite_full_script_candidate(script, 1, "改写", None, profile, chat_fn=fake_chat_broken)
    assert bad_full["ok"] is False
    assert bad_full["kept_original"] is True
    assert bad_full["candidate_script"] is None

    # Save with rev=1 succeeds -> bumps to rev=2
    saved = save_script_with_rev_guard(run_dir, res["candidate_script"], profile, expected_rev=1, expected_hash=compute_script_hash(script))
    assert saved["script_rev"] == 2

    # Stale rev=1 save MUST raise conflict
    with pytest.raises(RuntimeError, match="CONFLICT"):
        save_script_with_rev_guard(run_dir, script, profile, expected_rev=1)


# 3. Review Gate #1 & #2 Backend Export Gate + Version Snapshot Isolation
def test_backend_approval_and_export_gates(studio_client):
    client, _srv, runs_dir, export_dir = studio_client
    run_dir = runs_dir / "b1" / "t1"
    _seed_video_run(run_dir, archived=False)

    # Create v2 with different subtitle override and different video bytes
    atomic_write_json(run_dir / "subtitle_overrides.json", {"items": [{"sub_idx": 0, "new_text": "V2修正后的字幕"}]})
    (run_dir / "final.mp4").write_bytes(b"FAKE_MP4_V2_DATA")
    snapshot_current_to_version(run_dir, 2, rework_summary={"origin": "rework_v2"})

    # Version bundle isolation: v1 vs v2 return strictly corresponding video & subtitles!
    d1 = client.get("/api/video/runs/b1__t1?version=v1").json()
    d2 = client.get("/api/video/runs/b1__t1?version=v2").json()
    assert d1["active_version"] == "v1"
    assert d2["active_version"] == "v2"
    assert d1["subtitles_aligned"]["subtitles"][0]["text"] != "V2修正后的字幕"
    assert d2["subtitles_aligned"]["subtitles"][0]["text"] == "V2修正后的字幕"

    # Unapproved export utilities MUST be blocked by backend with 403!
    assert client.post("/api/video/runs/b1__t1/actions/copy_clipboard", json={"version": "v2"}).status_code == 403
    assert client.post("/api/video/runs/b1__t1/actions/reveal_finder", json={"version": "v2"}).status_code == 403

    # Approve & export v2 explicitly -> copies v2 bytes into export_dir
    ap = client.post("/api/video/runs/b1__t1/video/approve-export", json={"version": "v2"})
    assert ap.status_code == 200
    exp_path = pathlib.Path(ap.json()["exported_path"])
    assert exp_path.parent == export_dir.resolve()
    assert exp_path.read_bytes() == b"FAKE_MP4_V2_DATA"

    # Mismatched version v1 STILL blocked after v2 approved!
    assert client.post("/api/video/runs/b1__t1/actions/copy_clipboard", json={"version": "v1"}).status_code == 403

    # Confirm zero hardcoded Desktop export remains in studio/server.py
    server_src = (REPO_ROOT / "studio/server.py").read_text(encoding="utf-8")
    assert "--export-dir" not in server_src


# 4. Tiered Audio QA (Hard vs Soft) & Full-Film Windowed Detection
def test_tiered_audio_qa_and_full_film_windows(tmp_path: pathlib.Path):
    qa_cfg = load_studio_settings()["audio_qa"]
    # Single-metric sibilant spike -> soft hint ONLY (no false-positive hard block!)
    hard, soft = evaluate_paragraph_qa(
        {"clips": 0, "rms_db": -15.4, "bands_db": {"low_80_250": -7.5}, "max_hf_spike": 0.81, "max_hf_spike_at_sec": 3.2},
        asr_text="传统工科转AI算法",
        match_ratio=0.92,
        qa_cfg=qa_cfg,
    )
    assert hard == []
    assert len(soft) == 1

    # Dual-trigger (low < -8.7 AND hf > 0.82) -> hard defect!
    hard2, _ = evaluate_paragraph_qa(
        {"clips": 0, "rms_db": -15.4, "bands_db": {"low_80_250": -9.1}, "max_hf_spike": 0.86, "max_hf_spike_at_sec": 2.1},
        asr_text="测试",
        match_ratio=0.9,
        qa_cfg=qa_cfg,
    )
    assert len(hard2) == 1

    # Number misread -> hard defect!
    hard3, _ = evaluate_paragraph_qa(
        {"clips": 0, "rms_db": -15.4, "bands_db": {"low_80_250": -6.0}, "max_hf_spike": 0.5},
        asr_text="保研到九百八十五高校",
        match_ratio=0.9,
        qa_cfg=qa_cfg,
    )
    assert any("985" in x for x in hard3)

    # Full-film windowed check catches silence dropout at 40s (past old 16s limit!)
    wpath = tmp_path / "full_50s.wav"
    sr = 44100
    good = (0.25 * np.sin(2 * math.pi * 440.0 * np.linspace(0, 35, 35 * sr, endpoint=False))).astype(np.float32)
    dead = np.zeros(15 * sr, dtype=np.float32)
    pcm = np.round(np.concatenate([good, dead]) * 32767.0).astype(np.int16)
    with wave.open(str(wpath), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    wins = analyze_wav_windows(wpath, window_sec=15.0)
    assert len(wins) >= 3
    assert wins[0]["rms_db"] > -20.0
    assert wins[-1]["rms_db"] < -35.0  # Caught late-film dropout!


# 5. Time-Lock Boundary Tests (direct_fit / atempo_fit / overflow_recompute_required)
def test_time_lock_three_regimes(tmp_path: pathlib.Path):
    sr = 44100
    slot_frames = int(5.0 * sr)  # 5.0s slot, target_max = 4.92s

    # Case A: direct_fit (4.8s speech + 0.3s trailing silence -> trims silence cleanly)
    w_direct = tmp_path / "direct.wav"
    _write_sine_wav(w_direct, dur_sec=4.7, sr=sr, trail_sil=0.4)
    rep_a = fit_paragraph_to_slot(w_direct, slot_frames=slot_frames, sr=sr, max_atempo_ratio=1.08)
    assert rep_a["mode"] == "direct_fit"
    assert rep_a["locked"] is True
    assert rep_a["needs_downstream_recompute"] is False

    # Case B: atempo_fit (5.15s pure speech -> ~4.7% over 4.92s, within 8% cap -> fits + explicit caveat!)
    w_atempo = tmp_path / "atempo.wav"
    _write_sine_wav(w_atempo, dur_sec=5.15, sr=sr)
    rep_b = fit_paragraph_to_slot(w_atempo, slot_frames=slot_frames, sr=sr, max_atempo_ratio=1.08)
    assert rep_b["mode"] == "atempo_fit"
    assert rep_b["locked"] is True
    assert rep_b["quality_caveat"] is not None
    assert rep_b["final_sec"] <= 4.92

    # Case C: overflow_recompute_required (5.9s pure speech -> ~20% over 4.92s -> refuses silent drift!)
    w_over = tmp_path / "overflow.wav"
    _write_sine_wav(w_over, dur_sec=5.9, sr=sr)
    rep_c = fit_paragraph_to_slot(w_over, slot_frames=slot_frames, sr=sr, max_atempo_ratio=1.08)
    assert rep_c["mode"] == "overflow_recompute_required"
    assert rep_c["locked"] is False
    assert rep_c["needs_downstream_recompute"] is True


# 6. Rework Compiler Validation, Single-Render Merge, Draft Isolation & Rollback
def test_rework_compiler_validation_and_rollback(studio_client, tmp_path: pathlib.Path):
    client, _srv, runs_dir, _export_dir = studio_client
    profile = load_profile()
    settings = load_studio_settings()
    run_dir = runs_dir / "b2" / "t2"
    _seed_video_run(run_dir, archived=False)
    bundle = get_version_bundle(run_dir, "v1")

    # Invalid / missing timestamp NEVER falls back to seg_01
    assert locate_at_time(None, bundle, profile)["valid"] is False
    assert locate_at_time(999.0, bundle, profile)["valid"] is False

    # Phase 0C Pitfall #1: raw float speed=0.9 clamped to safe tier 'slow' (1.04)
    rw_speed = validate_and_normalize_rework_item(
        {"kind": "executable", "action": "reroll_audio", "time_sec": 2.0, "params": {"speed": 0.9}},
        bundle,
        profile,
        settings,
    )
    assert rw_speed["params"]["speed_tier"] == "slow"
    assert rw_speed["params"]["speed"] == settings["speed_tiers"]["slow"]
    assert len(rw_speed["warnings"]) >= 1

    # Phase 0C Pitfall #2: non-existent find_text downgraded to need_clarification
    rw_bad_find = validate_and_normalize_rework_item(
        {"kind": "executable", "action": "edit_subtitle", "time_sec": 2.0, "params": {"find_text": "不存在的词", "replace_text": "新词"}},
        bundle,
        profile,
        settings,
    )
    assert rw_bad_find["kind"] == "need_clarification"

    # Phase 0C Pitfall #3: edit_title routes cleanly at ¥0 without audio reroll
    rw_title = validate_and_normalize_rework_item(
        {"kind": "executable", "action": "edit_title", "params": {"line1": "工科转AI靠论文", "line2": "比刷题更稳"}},
        bundle,
        profile,
        settings,
    )
    assert rw_title["kind"] == "executable"
    assert rw_title["action"] == "edit_title"
    assert rw_title["est_cost_cny"] == 0.0

    # Consolidated plan deduplicates para_01 audio + seg_01 lipsync into ONE seg_01 patch & ONE render!
    plan = build_consolidated_rework_plan(
        [
            {"kind": "executable", "action": "reroll_audio", "time_sec": 2.0, "params": {"speed_tier": "normal"}},
            {"kind": "executable", "action": "patch_lipsync", "time_sec": 2.0, "params": {}},
            {"kind": "executable", "action": "edit_title", "params": {"line1": "新主标题", "line2": "新副标题"}},
            {"kind": "unsupported", "time_sec": 10.0, "label": "给主播换蓝色衣服", "reason": "底片固定", "alternatives": [{"label": "换底片"}]},
        ],
        bundle,
        profile,
        settings,
    )
    assert plan["merged_summary"]["patch_lipsync_segs"] == ["seg_01"]
    assert plan["merged_summary"]["render_count"] == 1
    assert len(plan["unsupported_items"]) == 1

    # Submitting with unsupported items requires explicit confirm_executable_only
    sub_res = client.post("/api/video/runs/b2__t2/rework/submit", json={"version": "v1", "items": plan["executable_items"] + plan["unsupported_items"]})
    assert sub_res.status_code == 409
    assert sub_res.json()["detail"]["code"] == "HAS_UNSUPPORTED_ITEMS"

    # Draft persistence isolated per version
    client.put("/api/video/runs/b2__t2/rework-draft", json={"version": "v1", "items": [{"id": "a", "kind": "executable", "label": "v1项"}]})
    client.put("/api/video/runs/b2__t2/rework-draft", json={"version": "v2", "items": [{"id": "b", "kind": "executable", "label": "v2项"}]})
    assert client.get("/api/video/runs/b2__t2?version=v1").json()["rework_draft"][0]["label"] == "v1项"

    # Execution rollback on render failure keeps v1 intact!
    from pipeline.v4 import rework_engine as re_mod

    orig_render = re_mod.run_render_step
    try:
        re_mod.run_render_step = lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("simulated render crash"))
        title_plan = build_consolidated_rework_plan([rw_title], bundle, profile, settings)
        with pytest.raises(RuntimeError, match="simulated render crash"):
            execute_rework_plan(run_dir, title_plan, profile)
        # Original script title & v1 mp4 strictly preserved after rollback!
        assert json.loads((run_dir / "script.json").read_text(encoding="utf-8"))["title_recommended"]["line1"] == "工科转算法先发论文"
        assert (run_dir / "versions/v1/final.mp4").read_bytes() == b"FAKE_MP4_V1_DATA"
    finally:
        re_mod.run_render_step = orig_render


# 7. Restart Recovery & Orphaned Job Cleanup
def test_restart_recovery_orphaned_jobs(tmp_path: pathlib.Path):
    runs_dir = tmp_path / "runs"
    run_dir = runs_dir / "batch_rec" / "t_rec"
    _seed_video_run(run_dir, archived=False)
    st = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    st["review_status"] = "producing"
    st["active_job"] = {"job_id": "dead_job", "type": "auto_produce", "status": "running", "stage": "lipsync", "pid": 999999}
    atomic_write_json(run_dir / "state.json", st)

    mgr = StudioJobManager(runs_dir)
    recovered = mgr.recover_orphaned_jobs()
    assert "t_rec" in recovered
    st_after = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    assert st_after["review_status"] == "failed"
    assert st_after["active_job"] is None
    assert st_after["error_info"]["recoverable"] is True


# 8. Review Gate #1 Script Lock & Stale-Rev Rejection + Idempotency
def test_script_approve_locks_and_blocks_post_lock_edits(studio_client):
    client, _srv, runs_dir, _export_dir = studio_client
    run_dir = runs_dir / "b_gate1" / "t_gate1"
    run_dir.mkdir(parents=True)
    script = _make_valid_script()
    atomic_write_json(run_dir / "script.json", script)
    init_or_load_state(run_dir, review_status="script_pending", is_archived=False)

    # Stale rev rejected on approve
    bad = client.post("/api/video/runs/b_gate1__t_gate1/script/approve", json={"expected_rev": 99, "start_produce": False})
    assert bad.status_code == 409

    # Valid rev locks script cleanly (start_produce=False to avoid spawning external APIs in zero-cost test)
    ok = client.post("/api/video/runs/b_gate1__t_gate1/script/approve", json={"expected_rev": 1, "start_produce": False})
    assert ok.status_code == 200
    assert ok.json()["approved_script_rev"] == 1

    # Editing or AI-rewriting a locked script MUST be blocked with 403!
    assert client.put("/api/video/runs/b_gate1__t_gate1/script", json={"script": script}).status_code == 403
    assert (
        client.post(
            "/api/video/runs/b_gate1__t_gate1/script/ai-rewrite",
            json={"mode": "full", "instruction": "重写", "expected_rev": 1},
        ).status_code
        == 403
    )


# 9. Existing v4 Core Standards Regression Check (zero mutation, zero paid API)
def test_v4_core_standards_regression():
    profile = load_profile()
    vp = load_voice_preset(profile)
    # Red line: zero voice_modify (null/absent), -32dB BGM, FredTalk mastering intact
    assert not vp.get("voice_modify")
    assert vp["mix_spec"]["bgm_gain_db"] == -32.0
    assert "mastering_ffmpeg_af" in vp

    render_src = (REPO_ROOT / "pipeline/render/render.py").read_text(encoding="utf-8")
    assert "pan=stereo|c0=c0|c1=c0" in render_src

    # Verify real existing v4_e2e_demo/t05_ai_transfer audio passes full-film windowed QA & tiered QA
    real_voice = REPO_ROOT / "runs/v4_e2e_demo/t05_ai_transfer/voice.wav"
    if real_voice.is_file():
        m = analyze_wav_metrics(real_voice)
        wins = analyze_wav_windows(real_voice, window_sec=15.0)
        assert m["clips"] == 0
        assert -17.5 <= m["rms_db"] <= -14.2
        assert len(wins) >= 4
        assert all(w["clips"] == 0 and w["rms_db"] > -30.0 for w in wins)
        hard, _soft = evaluate_paragraph_qa(m, "传统工科转AI算法", 0.95)
        assert hard == []


# 10. Phase 3 Concurrency & Resume Cost Accounting Regression
def test_lipsync_resume_cost_accounting_and_render_lock(tmp_path: pathlib.Path):
    from pipeline.v4.common import compute_file_sha256
    from pipeline.v4.step_lipsync import _submit_and_download_chunks
    from pipeline.v4.step_render import _LOCAL_RENDER_LOCK

    # Verify local render lock is a working mutual-exclusion lock
    assert _LOCAL_RENDER_LOCK.acquire(blocking=False) is True
    try:
        assert _LOCAL_RENDER_LOCK.acquire(blocking=False) is False
    finally:
        _LOCAL_RENDER_LOCK.release()

    # Verify already-downloaded chunk backfills consumeMoney from rh_tasks.json without API call
    in_mp4 = tmp_path / "in.mp4"
    in_wav = tmp_path / "in.wav"
    out_mp4 = tmp_path / "out.mp4"
    in_mp4.write_bytes(b"mp4data" * 100)
    in_wav.write_bytes(b"wavdata" * 100)
    out_mp4.write_bytes(b"doneout" * 3000)  # > 10000 bytes -> already completed before crash

    fp = f"{compute_file_sha256(in_mp4)}_{compute_file_sha256(in_wav)}"
    ledger_path = tmp_path / "rh_tasks.json"
    ledger_path.write_text(
        json.dumps({"tasks": {fp: {"seg_id": "seg_04", "taskId": "tid_prev_1", "status": "SUCCESS", "consumeMoney": 0.172}}}),
        encoding="utf-8",
    )
    chunks = [{"seg_id": "seg_04", "in_mp4": str(in_mp4), "in_wav": str(in_wav), "out_mp4": str(out_mp4), "dur": 4.4}]
    total = _submit_and_download_chunks("dummy_key", "dummy_app", 2, chunks, ledger_path=ledger_path)
    assert total == 0.172
    assert chunks[0]["taskId"] == "tid_prev_1"


# 11. Mother-Topic Pool Persistence & 1x/2x/3x Multi-Derivative Generation
def test_mother_topic_pool_and_multi_derivatives(studio_client, tmp_path: pathlib.Path, monkeypatch):
    import time
    import pipeline.v4.job_orchestrator as jo

    client, srv, _runs_dir, _export_dir = studio_client

    # Isolate transcript root and pool cache dir to tmp_path
    live_root = tmp_path / "livestreams"
    live_dir = live_root / "test_live_pool"
    live_dir.mkdir(parents=True, exist_ok=True)
    tpath = live_dir / "normalized.txt"
    tpath.write_text(
        "\n".join(f"第{i}行：北航机械学院保研夏令营只认第一作者SCI论文，本科进课题组打杂排六作完全没用。" for i in range(1, 45)),
        encoding="utf-8",
    )
    pools_dir = live_root / "_pools"
    monkeypatch.setattr(jo, "POOLS_DIR", pools_dir)
    monkeypatch.setattr(jo, "get_transcript_roots", lambda: [live_root])
    monkeypatch.setattr(srv, "get_transcript_roots", lambda: [live_root])

    # Before analysis: pool is absent
    r0 = client.get("/api/video/livestreams/pool", params={"transcript": str(tpath)})
    assert r0.status_code == 200
    assert r0.json()["has_pool"] is False

    # Seed a cached mother-topic pool directly (simulating finished adaptive analysis)
    mother_topic = {
        "topic_id": "topic_01",
        "title_line1": "进课题组就能发论文?",
        "title_line2": "本科生打杂的真相",
        "hook": "很多工科生以为进课题组就能发论文。",
        "evidence_summary": "北航机械夏令营只认一作论文，挂六作无效。",
        "core_points": ["本科生进组多打杂", "保研只认一作"],
        "audience": "工科保研生",
        "line_ranges": [[1, 20]],
        "source_line_count": 20,
        "evidence_preview": "北航机械学院保研夏令营只认第一作者SCI论文。",
    }
    jo.save_livestream_pool(
        tpath,
        {
            "pool_id": "test_live_pool",
            "live_name": "test_live_pool",
            "transcript_path": str(tpath.resolve()),
            "transcript_lines": 44,
            "analyzed_at": "2026-12-08T05:00:00Z",
            "est_cost_cny": 0.05,
            "topics": [mother_topic],
        },
    )

    # Non-forced analyze hits cache immediately without launching a job
    r_an = client.post("/api/video/livestreams/analyze", json={"transcript": str(tpath), "force": False})
    assert r_an.status_code == 200
    assert r_an.json()["cached"] is True
    assert len(r_an.json()["pool"]["topics"]) == 1

    # Mock mine_topics (must NOT be called) and generate_script_three_stage (captures angle directives)
    mine_called = {"n": 0}

    def _forbid_mine(*_a, **_kw):
        mine_called["n"] += 1
        raise AssertionError("mine_topics_from_transcript must be skipped when selected_items is provided")

    calls: list[dict] = []

    def _fake_write(topic_brief, evidence_quotes, out_run_dir, profile, variation_directive=None, existing_angles=None, **_kw):
        idx = len(calls) + 1
        calls.append({
            "variation_directive": variation_directive,
            "existing_angles": list(existing_angles or []),
            "out_run_dir": str(out_run_dir),
        })
        script = _make_valid_script()
        script["title_recommended"] = {"id": f"opt_{idx}", "line1": f"测试标题第{idx}版", "line2": f"不同切入角度{idx}"}
        (out_run_dir / "script.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
        return script

    monkeypatch.setattr(jo, "mine_topics_from_transcript", _forbid_mine)
    monkeypatch.setattr(jo, "generate_script_three_stage", _fake_write)

    # Submit 1 mother topic with count=2 (1st + 2nd derivative)
    r_batch = client.post(
        "/api/video/livestreams/create-batch",
        json={
            "transcript": str(tpath),
            "num_topics": 2,
            "selected_items": [{"topic": mother_topic, "count": 2}],
        },
    )
    assert r_batch.status_code == 200
    jid = r_batch.json()["job"]["job_id"]

    # Wait briefly for background worker thread
    for _ in range(50):
        j = client.get(f"/api/video/jobs/{jid}").json()
        if j["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert j["status"] == "done"
    assert len(j["created_runs"]) == 2
    assert mine_called["n"] == 0
    assert len(calls) == 2
    assert calls[0]["variation_directive"] != calls[1]["variation_directive"]
    assert calls[0]["existing_angles"] == []
    assert len(calls[1]["existing_angles"]) == 1
    assert "测试标题第1版" in calls[1]["existing_angles"][0]

    # Pool usage count reflects 2 newly generated scripts in real time
    r_pool2 = client.get("/api/video/livestreams/pool", params={"transcript": str(tpath)})
    assert r_pool2.status_code == 200
    assert r_pool2.json()["pool"]["topics"][0]["generated_count"] == 2

    # Test angle-driven derivative workflow: suggest -> cache -> append -> pick explicit angles -> used status & archive release
    first_run_id = j["created_runs"][0]
    suggest_calls: list[dict] = []

    def _fake_suggest(topic_title, core_points, audience, evidence_quotes, existing_branches=None, exclude_angle_names=None, target_count=6):
        suggest_calls.append({"exclude": list(exclude_angle_names or []), "existing": len(existing_branches or [])})
        if len(suggest_calls) == 1:
            return {
                "angles": [
                    {
                        "id": "ang_lab_trap",
                        "name": "进组打杂避坑",
                        "target_audience": "大二想进组同学",
                        "hook_preview": "别一进课题组就给师兄师姐打下手，挂六作保研根本不认。",
                        "description": "放大原话里挂六作无效的事实，拆解本科进组怎么谈一作归属。",
                        "source": "ai",
                    },
                    {
                        "id": "ang_first_author",
                        "name": "一作论文硬门槛",
                        "target_audience": "冲刺北航夏令营",
                        "hook_preview": "北航机械夏令营只认第一作者SCI，论文署名排错全白干。",
                        "description": "从夏令营初审筛选视角切入，对比一作与挂名论文的真实权重。",
                        "source": "ai",
                    },
                ],
                "provider": "mock",
                "model": "mock",
                "est_cost_cny": 0.0,
            }
        return {
            "angles": [
                {
                    "id": "ang_mentor_view",
                    "name": "导师选人标准",
                    "target_audience": "准备套磁同学",
                    "hook_preview": "导师招本科生干活不等于给一作，套磁前必须问清这三句。",
                    "description": "站在导师课题推进的利益结构讲清楚为什么本科生容易沦为工具人。",
                    "source": "ai",
                }
            ],
            "provider": "mock",
            "model": "mock",
            "est_cost_cny": 0.0,
        }

    monkeypatch.setattr(srv, "suggest_derivative_angles", _fake_suggest)

    # First fetch mines grounded angles and caches them
    r_ang1 = client.get(f"/api/video/runs/{first_run_id}/derivative-angles")
    assert r_ang1.status_code == 200
    d_ang1 = r_ang1.json()
    assert d_ang1["cached"] is False
    assert len(d_ang1["existing_branches"]) == 2
    assert [a["name"] for a in d_ang1["angles"]] == ["进组打杂避坑", "一作论文硬门槛"]
    assert len(suggest_calls) == 1

    # Second fetch hits disk cache cleanly without another LLM call
    r_ang2 = client.get(f"/api/video/runs/{first_run_id}/derivative-angles")
    assert r_ang2.status_code == 200
    assert r_ang2.json()["cached"] is True
    assert len(suggest_calls) == 1

    # Append ("再挖一批角度") excludes already cached angles and appends new ones
    r_ang_more = client.get(f"/api/video/runs/{first_run_id}/derivative-angles", params={"append": "true"})
    assert r_ang_more.status_code == 200
    assert len(suggest_calls) == 2
    assert "进组打杂避坑" in suggest_calls[1]["exclude"]
    assert [a["name"] for a in r_ang_more.json()["angles"]] == ["进组打杂避坑", "一作论文硬门槛", "导师选人标准"]

    # Reject empty angle selection
    assert client.post(f"/api/video/runs/{first_run_id}/derivatives", json={"angles": []}).status_code == 400

    # Pick 2 recommended angles + 1 user custom angle -> generates 3 scripts with exact chosen angles
    r_deriv = client.post(
        f"/api/video/runs/{first_run_id}/derivatives",
        json={
            "angles": [
                {
                    "name": "进组打杂避坑",
                    "hook_preview": "别一进课题组就给师兄师姐打下手，挂六作保研根本不认。",
                    "description": "放大原话里挂六作无效的事实，拆解本科进组怎么谈一作归属。",
                },
                {
                    "name": "导师选人标准",
                    "description": "站在导师课题推进的利益结构讲清楚为什么本科生容易沦为工具人。",
                },
                {
                    "name": "双非机械怎么破局",
                    "description": "侧重双非机械大二学生如何避开打杂陷阱",
                },
            ]
        },
    )
    assert r_deriv.status_code == 200
    assert r_deriv.json()["existing_count"] == 2
    assert r_deriv.json()["creating_count"] == 3
    assert r_deriv.json()["selected_angles"] == ["进组打杂避坑", "导师选人标准", "双非机械怎么破局"]
    djid = r_deriv.json()["job"]["job_id"]
    for _ in range(50):
        dj = client.get(f"/api/video/jobs/{djid}").json()
        if dj["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert dj["status"] == "done"
    assert len(dj["created_runs"]) == 3
    assert len(calls) == 5
    assert "进组打杂避坑" in (calls[2]["variation_directive"] or "")
    assert "导师选人标准" in (calls[3]["variation_directive"] or "")
    assert "侧重双非机械大二学生" in (calls[4]["variation_directive"] or "")

    # Cached angle list now reflects used=True for the 2 chosen preset angles & leaves "一作论文硬门槛" available!
    r_ang_after = client.get(f"/api/video/runs/{first_run_id}/derivative-angles")
    assert r_ang_after.status_code == 200
    ang_map = {a["name"]: a for a in r_ang_after.json()["angles"]}
    assert ang_map["进组打杂避坑"]["used"] is True
    assert ang_map["导师选人标准"]["used"] is True
    assert ang_map["一作论文硬门槛"]["used"] is False
    assert r_ang_after.json()["available_count"] == 1

    # Pool now reflects 5 total generated scripts for this mother topic
    r_pool3 = client.get("/api/video/livestreams/pool", params={"transcript": str(tpath)})
    assert r_pool3.json()["pool"]["topics"][0]["generated_count"] == 5

    # Archiving the "进组打杂避坑" branch immediately frees that angle back to selectable!
    trap_run_id = dj["created_runs"][0]
    r_arch_trap = client.post(f"/api/video/runs/{trap_run_id}/archive")
    assert r_arch_trap.status_code == 200
    r_ang_freed = client.get(f"/api/video/runs/{first_run_id}/derivative-angles")
    ang_map_freed = {a["name"]: a for a in r_ang_freed.json()["angles"]}
    assert ang_map_freed["进组打杂避坑"]["used"] is False
    assert client.post(f"/api/video/runs/{trap_run_id}/unarchive").status_code == 200

    # Test single branch archive + unarchive + whole-mother archive
    r_arch1 = client.post(f"/api/video/runs/{first_run_id}/archive")
    assert r_arch1.status_code == 200
    assert r_arch1.json()["archived"] is True
    assert client.get("/api/video/livestreams/pool", params={"transcript": str(tpath)}).json()["pool"]["topics"][0]["generated_count"] == 4

    r_unarch = client.post(f"/api/video/runs/{first_run_id}/unarchive")
    assert r_unarch.status_code == 200
    assert r_unarch.json()["archived"] is False
    assert client.get("/api/video/livestreams/pool", params={"transcript": str(tpath)}).json()["pool"]["topics"][0]["generated_count"] == 5

    # Archive whole mother group
    all_ids = j["created_runs"] + dj["created_runs"]
    r_m_arch = client.post("/api/video/mothers/archive", json={"run_ids": all_ids})
    assert r_m_arch.status_code == 200
    assert r_m_arch.json()["archived_count"] == 5
    assert client.get("/api/video/livestreams/pool", params={"transcript": str(tpath)}).json()["pool"]["topics"][0]["generated_count"] == 0
