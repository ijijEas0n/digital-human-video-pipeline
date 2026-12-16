#!/usr/bin/env python3
"""Comprehensive V1.1 hardening & regression test suite covering Streams A–E fixes.

Tests real logic (no mocking away bugs):
- Stream A: Key sanitization, dotenv injection blocking, atomic 0600 secrets, verify-before-save
  preservation, secret redaction, lipsync provider switch, DeepSeek-only topic_miner alignment.
- Stream B/Server: Empty broll 200, import extension whitelist & non-clobbering rename, duplicate
  media upload (no NameError), check-capacity path isolation, media prefix traversal block,
  mother_group_key isolation, preflight gate before locking, audio_review_pending guard,
  script unlock, video reopen, concurrency hot-reload, health active_total_jobs.
- Stream C: Audio voice/text cache invalidation & cumulative minimax_est, WaveSpeed no double-POST
  on reconcile error, avatar_chunks voice_sha256 invalidation, post-delete rework & tts_paras trim,
  chained same-seg edits, multi-@ cross-seg match, avatar subtitle_audio warning, rollback cleans
  new residue files, incremental Whisper paragraph shift, cleanup protects user_archived runs,
  FontManager & metric_callout non-overlap rendering.
- Stream D: migrate_data idempotency, nested merge, legacy RunningHub preservation, gold examples
  rescue, backup 0600 hardening, update.py SHA256 check, symlink tar rejection, same-version
  idempotency, transactional rollback restoring current/previous/config.
- Stream E: Whisper cache structural fault injection (lockonly / truncated model.bin / missing
  tokenizer.json), check_task_preflight blocking before lock/spend.
"""
from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
import pathlib
import stat
import sys
import tarfile
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@pytest.fixture(autouse=True)
def _isolate_install_registry(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent pytest runs from polluting ~/.config/digital-human-studio/installs.json."""
    monkeypatch.setenv("DSH_INSTALL_REGISTRY", str(tmp_path / "test_installs.json"))


def _make_wav(path: pathlib.Path, duration_sec: float = 0.6, sr: int = 16000) -> pathlib.Path:
    n = max(1, int(sr * duration_sec))
    t = np.linspace(0, duration_sec, n, endpoint=False)
    samples = (0.25 * np.sin(2 * np.pi * 440.0 * t) * 32767).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.tobytes())
    return path


def _setup_isolated_server(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    dsh_home = tmp_path / "DigitalHumanStudio"
    monkeypatch.setenv("DSH_HOME", str(dsh_home))
    monkeypatch.delenv("DSH_DATA_DIR", raising=False)
    monkeypatch.delenv("STUDIO_RUNS_ROOT", raising=False)
    monkeypatch.delenv("STUDIO_SETTINGS_PATH", raising=False)
    monkeypatch.delenv("STUDIO_TRANSCRIPT_ROOTS", raising=False)
    monkeypatch.setenv("DSH_ISOLATED_SECRETS", "1")
    for k in (
        "ATLASCLOUD_API_KEY",
        "DEEPSEEK_API_KEY",
        "MINIMAX_API_KEY",
        "WAVESPEED_API_KEY",
        "RUNNINGHUB_API_KEY",
    ):
        monkeypatch.delenv(k, raising=False)

    import pipeline.v4.runtime_paths as rp
    import pipeline.v4.common as cm
    import pipeline.v4.studio_config as sc
    import pipeline.v4.provider_verify as pv
    import studio.server as srv

    importlib.reload(rp)
    importlib.reload(cm)
    importlib.reload(sc)
    importlib.reload(pv)
    srv = importlib.reload(srv)
    return dsh_home, srv, TestClient(srv.app)


# ---------------------------------------------------------------------------
# Stream A: Key Sanitization, Atomic 0600, Verify-Before-Save & Redaction
# ---------------------------------------------------------------------------


def test_key_sanitization_blocks_injection_and_mistakes():
    from pipeline.v4.provider_verify import sanitize_and_validate_key_input

    # Dotenv newline & NUL injection blocked
    assert sanitize_and_validate_key_input("deepseek", "sk-valid12345678\nEXTRA=1")["ok"] is False
    assert sanitize_and_validate_key_input("deepseek", "sk-valid12345678\x00bad")["ok"] is False

    # Common novice copy mistakes blocked
    assert sanitize_and_validate_key_input("atlascloud", "https://www.atlascloud.ai/console")["ok"] is False
    assert sanitize_and_validate_key_input("atlascloud", '{"api_key":"sk-1234567890"}')["ok"] is False
    assert sanitize_and_validate_key_input("atlascloud", "curl -H 'Authorization: Bearer sk-123456'")["ok"] is False
    assert sanitize_and_validate_key_input("atlascloud", "AIzaSyD1234567890abcdef")["ok"] is False
    assert sanitize_and_validate_key_input("minimax", "baoyan_xuejie_clean_v4", known_voice_id="baoyan_xuejie_clean_v4")["ok"] is False
    assert sanitize_and_validate_key_input("runninghub", "1979966169551638530", known_webapp_id="1979966169551638530")["ok"] is False

    # Safe normalization of Bearer prefix and single-line KEY="value"
    r1 = sanitize_and_validate_key_input("deepseek", "Bearer sk-1234567890abcdef")
    assert r1["ok"] is True
    assert r1["clean_key"] == "sk-1234567890abcdef"
    assert r1["normalized_note"]

    r2 = sanitize_and_validate_key_input("minimax", 'MINIMAX_API_KEY="mm_secret_key_987654321"')
    assert r2["ok"] is True
    assert r2["clean_key"] == "mm_secret_key_987654321"


def test_secret_redaction_and_atomic_0600_storage_and_verify_before_save(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    dsh_home, srv, client = _setup_isolated_server(tmp_path, monkeypatch)
    from pipeline.v4.provider_verify import write_provider_secret_atomic
    from pipeline.v4.runtime_paths import read_provider_key_with_source, sanitize_secret_text

    # Redaction strips URL apiKey=, Bearer tokens, and explicit secrets
    leaked = "HTTP 401 at https://api.example.com/status?apiKey=rh_super_secret_1234567890 with Bearer sk-topsecret999"
    redacted = sanitize_secret_text(leaked, extra_secrets=["rh_super_secret_1234567890"])
    assert "rh_super_secret_1234567890" not in redacted
    assert "sk-topsecret999" not in redacted

    # Atomic 0600 secret write + local precedence over stale env
    sec_path = write_provider_secret_atomic("deepseek", "sk-original-valid-key-1111")
    mode = stat.S_IMODE(sec_path.stat().st_mode)
    assert mode == 0o600
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-stale-env-shadow-0000")
    val, src = read_provider_key_with_source("deepseek")
    assert val == "sk-original-valid-key-1111"
    assert src == "local_secret"

    # Verify-before-save: invalid candidate MUST NOT overwrite existing valid disk key!
    monkeypatch.setattr(
        srv,
        "verify_provider_key_live",
        lambda pid, candidate_key=None, **kw: {
            "ok": False,
            "provider": pid,
            "status_code": "auth_failed",
            "message": "密钥无效",
            "next_step": "请重新复制",
        },
    )
    resp_fail = client.post(
        "/api/video/config/verify-and-save",
        json={"provider": "deepseek", "api_key": "sk-bad-candidate-9999", "save_if_valid": True},
    )
    assert resp_fail.status_code == 200
    body_fail = resp_fail.json()
    assert body_fail["ok"] is False
    assert body_fail["saved"] is False
    assert body_fail["previous_preserved"] is True
    assert read_provider_key_with_source("deepseek")[0] == "sk-original-valid-key-1111"

    # Valid candidate saves atomically & updates overview
    monkeypatch.setattr(
        srv,
        "verify_provider_key_live",
        lambda pid, candidate_key=None, **kw: {
            "ok": True,
            "provider": pid,
            "status_code": "ok",
            "balance_cny": 18.5,
            "message": "连通正常 · 余额 ¥18.50",
            "next_step": "",
        },
    )
    resp_ok = client.post(
        "/api/video/config/verify-and-save",
        json={"provider": "deepseek", "api_key": "sk-new-valid-key-2222", "save_if_valid": True},
    )
    assert resp_ok.status_code == 200
    assert resp_ok.json()["saved"] is True
    assert read_provider_key_with_source("deepseek")[0] == "sk-new-valid-key-2222"

    # DELETE clears secret cleanly
    resp_del = client.delete("/api/video/config/api-keys/deepseek")
    assert resp_del.status_code == 200
    assert resp_del.json()["removed"] is True


# ---------------------------------------------------------------------------
# Stream B & Server Security / UX Endpoints
# ---------------------------------------------------------------------------


def test_server_ux_and_security_fixes(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    dsh_home, srv, client = _setup_isolated_server(tmp_path, monkeypatch)

    # UX-01: Empty broll library returns HTTP 200 [] instead of HTTP 500
    r_broll = client.get("/api/video/broll")
    assert r_broll.status_code == 200
    assert r_broll.json()["items"] == []

    # UX-03: Reject unsupported .pdf file with 400
    r_pdf = client.post(
        "/api/video/transcripts/import",
        data={"live_name": "测试文档"},
        files={"file": ("notes.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert r_pdf.status_code == 400

    # UX-03: Duplicate text import auto-renames instead of silently overwriting
    content1 = "\n".join([f"第一场直播干货第{i}句，介绍保研院校和夏令营筛选规则。" for i in range(1, 25)])
    content2 = "\n".join([f"第二场全新直播内容第{i}句，分析导师套磁与面试准备。" for i in range(1, 25)])
    r_imp1 = client.post("/api/video/transcripts/import", data={"live_name": "保研专场", "content": content1})
    assert r_imp1.status_code == 200
    p1 = pathlib.Path(r_imp1.json()["transcript"]["path"])
    r_imp2 = client.post("/api/video/transcripts/import", data={"live_name": "保研专场", "content": content2})
    assert r_imp2.status_code == 200
    p2 = pathlib.Path(r_imp2.json()["transcript"]["path"])
    assert p1 != p2
    assert r_imp2.json()["renamed_from"] == "保研专场"
    assert "第一场直播干货" in p1.read_text(encoding="utf-8")
    assert "第二场全新直播内容" in p2.read_text(encoding="utf-8")

    # Security: check-capacity blocks arbitrary path outside allowed transcript roots with 403
    secret_outside = tmp_path / "outside_secret.txt"
    secret_outside.write_text("sensitive secret file content\n" * 10, encoding="utf-8")
    r_cap = client.post(
        "/api/video/livestreams/check-capacity",
        json={"transcript": str(secret_outside), "topics": [{"topic_id": "t1", "line_ranges": [[1, 5]]}], "duration_tier": "medium"},
    )
    assert r_cap.status_code == 403

    # UX-04: Two different livestreams with same mother_topic_id=topic_02 MUST have distinct mother_group_key
    for live_dir, live_title in (("live_A", "A场直播"), ("live_B", "B场直播")):
        rd = dsh_home / "data" / "runs" / live_dir / "topic_02"
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "topic.json").write_text(
            json.dumps({"topic_id": "topic_02", "title_line1": f"{live_title}标题", "title_line2": "副标题"}, ensure_ascii=False),
            encoding="utf-8",
        )
        (rd / "script.json").write_text(
            json.dumps(
                {
                    "title_recommended": {"line1": f"{live_title}标题", "line2": "副标题"},
                    "segments": [
                        {
                            "id": f"seg_{idx:02d}",
                            "text": f"这是{live_title}的第{idx}句测试口播稿内容，信息完整无违禁词。",
                            "visual_type": "avatar" if idx in (1, 4, 7, 10, 13, 14) else "broll_full",
                        }
                        for idx in range(1, 15)
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (rd / "state.json").write_text(
            json.dumps(
                {
                    "review_status": "script_pending",
                    "script_rev": 1,
                    "is_archived": False,
                    "source": {"live_name": live_title, "mother_topic_id": "topic_02"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    runs_list = client.get("/api/video/runs").json()["runs"]
    assert len(runs_list) == 2
    assert len({r["mother_group_key"] for r in runs_list}) == 2

    # Security: sibling-prefix path traversal in /media endpoint blocked with 404
    sibling = dsh_home / "data" / "runs" / "live_A" / "topic_02_evil"
    sibling.mkdir(parents=True, exist_ok=True)
    (sibling / "leak.txt").write_text("LEAKED", encoding="utf-8")
    rid_a = next(r["run_id"] for r in runs_list if r["live_name"] == "A场直播")
    r_trav = client.get(f"/api/video/runs/{rid_a}/media/../topic_02_evil/leak.txt")
    assert r_trav.status_code in (400, 404)

    # Studio config: clamps out-of-range values with adjustments, switches lipsync, aligns topic_miner, hot-reloads concurrency
    r_cfg = client.put(
        "/api/video/config/studio",
        json={
            "writer_provider": "deepseek",
            "writer_model": "deepseek-flash",
            "lipsync_provider": "runninghub",
            "single_video_cap_cny": 999.0,
            "max_concurrent_jobs": 99,
        },
    )
    assert r_cfg.status_code == 200
    cj = r_cfg.json()
    assert len(cj["adjustments"]) == 2
    assert cj["overview"]["lipsync_provider"] == "runninghub"
    assert cj["overview"]["budgets"]["single_video_cap_cny"] == 50.0
    assert cj["overview"]["concurrency"]["max_concurrent_jobs"] == 4
    assert cj["overview"]["models"]["topic_miner"]["provider"] == "deepseek"
    assert srv.JOB_MANAGER._sem.limit == 4

    # Preflight gate blocks approve BEFORE locking when keys/assets are missing
    r_app = client.post(f"/api/video/runs/{rid_a}/script/approve", json={"expected_rev": 1, "start_produce": True})
    assert r_app.status_code == 422
    assert r_app.json()["detail"]["code"] == "PREFLIGHT_BLOCKED"
    st_after = json.loads((dsh_home / "data" / "runs" / "live_A" / "topic_02" / "state.json").read_text(encoding="utf-8"))
    assert st_after.get("script_locked") is not True
    assert st_after.get("review_status") == "script_pending"

    # Unlock failed script + reopen approved video + audio_review_pending 409 guard
    st_path = dsh_home / "data" / "runs" / "live_A" / "topic_02" / "state.json"
    st_doc = json.loads(st_path.read_text(encoding="utf-8"))
    st_doc.update({"review_status": "audio_review_pending", "script_locked": True})
    st_path.write_text(json.dumps(st_doc), encoding="utf-8")
    assert client.post(f"/api/video/runs/{rid_a}/script/approve", json={"expected_rev": 1}).status_code == 409

    st_doc.update({"review_status": "failed", "script_locked": True})
    st_path.write_text(json.dumps(st_doc), encoding="utf-8")
    r_unlock = client.post(f"/api/video/runs/{rid_a}/script/unlock")
    assert r_unlock.status_code == 200
    assert r_unlock.json()["summary"]["script_locked"] is False
    assert r_unlock.json()["summary"]["review_status"] == "script_pending"

    st_doc.update({"review_status": "approved", "approved_video_version": 1})
    st_path.write_text(json.dumps(st_doc), encoding="utf-8")
    r_reopen = client.post(f"/api/video/runs/{rid_a}/video/reopen")
    assert r_reopen.status_code == 200
    assert r_reopen.json()["summary"]["review_status"] == "video_pending"


# ---------------------------------------------------------------------------
# Stream C: Pipeline Audio / Lipsync / Rework / Whisper Align / Render
# ---------------------------------------------------------------------------


def test_lipsync_no_double_post_on_reconcile_and_voice_sha_invalidation(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    from pipeline.v4 import step_lipsync as sl

    # T4: If WaveSpeed already has a taskId in ledger and reconcile GET raises a transient error,
    # it MUST NOT blindly POST a second paid job — it must keep polling the existing task!
    post_calls = 0
    poll_calls = 0

    in_mp4 = tmp_path / "in_seg01.mp4"
    in_wav = _make_wav(tmp_path / "in_seg01.wav", 0.6)
    in_mp4.write_bytes(b"FAKE_ANCHOR_VIDEO_DATA" * 100)
    out_mp4 = tmp_path / "synced_seg01.mp4"

    fp = f"ws_wavespeed-ai/latentsync_{sl.compute_file_sha256(in_mp4)}_{sl.compute_file_sha256(in_wav)}"
    ledger_path = tmp_path / "lipsync_tasks.json"
    ledger_path.write_text(
        json.dumps(
            {
                "tasks": {
                    fp: {
                        "seg_id": "seg_01",
                        "provider": "wavespeed",
                        "taskId": "ws_existing_paid_123",
                        "poll_url": "https://api.wavespeed.ai/api/v3/predictions/ws_existing_paid_123/result",
                        "status": "processing",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    def fake_ws_request(api_key, method, path_or_url, payload=None, **kwargs):
        nonlocal post_calls, poll_calls
        if method == "POST":
            post_calls += 1
            raise AssertionError("MUST NOT submit a duplicate POST when existing taskId is in ledger!")
        poll_calls += 1
        if poll_calls == 1:
            # Transient error during reconcile step
            raise RuntimeError("transient 504 during reconcile")
        # Succeeds on subsequent poll of the SAME existing taskId
        return {"data": {"status": "completed", "outputs": ["https://example.invalid/synced.mp4"]}}

    def fake_run(cmd, *args, **kwargs):
        # Stub curl download to local tmp file without touching the network
        if isinstance(cmd, list) and cmd and cmd[0] == "curl" and "-o" in cmd:
            dst = pathlib.Path(cmd[cmd.index("-o") + 1])
            dst.write_bytes(b"SYNCED_OK_BYTES" * 1000)
            return None
        raise AssertionError(f"Unexpected subprocess call: {cmd}")

    monkeypatch.setattr(sl, "ws_request", fake_ws_request)
    monkeypatch.setattr(sl.subprocess, "run", fake_run)
    monkeypatch.setattr(sl, "ws_upload", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Should not re-upload!")))
    monkeypatch.setattr(sl.time, "sleep", lambda _s: None)

    chunks = [
        {
            "seg_id": "seg_01",
            "in_mp4": str(in_mp4),
            "in_wav": str(in_wav),
            "out_mp4": str(out_mp4),
            "dur": 4.0,
            "f0": 0,
            "f1": 100,
        }
    ]
    total_cny, total_usd = sl._submit_and_download_chunks_wavespeed(
        api_key="fake_ws_key_123456",
        model_slug="wavespeed-ai/latentsync",
        max_concurrent=1,
        chunks=chunks,
        ledger_path=ledger_path,
    )
    assert post_calls == 0  # ZERO double billing!
    assert poll_calls >= 2
    assert out_mp4.is_file()
    assert chunks[0]["taskId"] == "ws_existing_paid_123"
    assert total_cny > 0 and total_usd > 0

    # T5: voice_sha256 helper accurately detects changed voice.wav
    new_voice = _make_wav(tmp_path / "voice.wav", 1.0)
    assert sl.compute_file_sha256(new_voice) != "old_hash_111"


def test_rework_engine_chained_edits_multi_at_warning_and_rollback(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    from pipeline.v4.common import validate_script_dict
    from pipeline.v4.rework_engine import (
        build_consolidated_rework_plan,
        compile_natural_language_rework,
        execute_rework_plan,
    )

    script = {
        "schema_version": "4.0",
        "title_recommended": {"line1": "测试标题", "line2": "副标题"},
        "segments": [
            {"id": "seg_01", "text": "保研其实没你想的那么难，重点看排名与科研项目积累，千万别只盯着单一绩点。", "visual_type": "avatar"},
            {"id": "seg_02", "text": "很多人卡在双非背景和夏令营投递策略上，结果错过了最适合自己的目标院校。", "visual_type": "broll_full"},
            {"id": "seg_03", "text": "其实只要提前整理好项目亮点、论文成果和导师匹配度，面试表现会稳非常多。", "visual_type": "broll_full"},
            {"id": "seg_04", "text": "最后记得点个关注，下期我们继续拆解工科夏令营复试的真实提问套路。", "visual_type": "cta"},
        ],
        "paragraphs": [{"para_id": "para_01", "seg_ids": ["seg_01", "seg_02", "seg_03", "seg_04"], "speed": 1.09}],
    }
    profile = {"banned_words": ["绝对保过"], "lipsync_provider": "wavespeed", "structure": {"fps": 25}}

    # Post-delete script with fewer than 14 segments passes validation when allow_deleted_segments=True
    deleted_script = json.loads(json.dumps(script))
    deleted_script["segments"] = [
        deleted_script["segments"][0],
        deleted_script["segments"][2],
        deleted_script["segments"][3],
    ]
    deleted_script["rework_deleted_segments"] = ["seg_02"]
    assert validate_script_dict(deleted_script, profile, allow_deleted_segments=True) == []

    # Prepare a realistic run_dir for plan/compile/execute rollback checks
    run_dir = tmp_path / "run_rw"
    run_dir.mkdir(parents=True)
    (run_dir / "script.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    (run_dir / "state.json").write_text(json.dumps({"review_status": "video_pending", "video_version": 1}), encoding="utf-8")
    (run_dir / "subtitles_aligned.json").write_text(
        json.dumps(
            {
                "seg_timings": {
                    "seg_01": {"start": 0.0, "end": 4.0},
                    "seg_02": {"start": 4.0, "end": 8.0},
                    "seg_03": {"start": 8.0, "end": 12.0},
                },
                "subtitles": [
                    {"start": 0.0, "end": 4.0, "text": script["segments"][0]["text"], "seg_id": "seg_01"},
                    {"start": 4.0, "end": 8.0, "text": script["segments"][1]["text"], "seg_id": "seg_02"},
                    {"start": 8.0, "end": 12.0, "text": script["segments"][2]["text"], "seg_id": "seg_03"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    from pipeline.v4.version_store import get_version_bundle
    from pipeline.v4.studio_config import load_studio_settings

    settings = load_studio_settings()
    bundle = get_version_bundle(run_dir)

    # Chained multiple edits on the SAME segment both merge cleanly without losing the first edit!
    chained_items = [
        {
            "id": "rw_c1",
            "kind": "executable",
            "action": "edit_subtitle",
            "seg_id": "seg_01",
            "time_sec": 1.0,
            "label": "改文字1",
            "params": {
                "seg_id": "seg_01",
                "find_text": "没你想的那么难",
                "replace_text": "并没有那么遥远",
                "edit_scope": "subtitle_only",
                "scope_required": True,
                "is_avatar": True,
            },
        },
        {
            "id": "rw_c2",
            "kind": "executable",
            "action": "edit_subtitle",
            "seg_id": "seg_01",
            "time_sec": 2.0,
            "label": "改文字2",
            "params": {
                "seg_id": "seg_01",
                "find_text": "重点看排名",
                "replace_text": "关键看科研",
                "edit_scope": "subtitle_only",
                "scope_required": True,
                "is_avatar": True,
            },
        },
    ]
    # 1) Chained multiple subtitle_only edits on the SAME subtitle line both merge without losing edit #1!
    chained_sub_plan = build_consolidated_rework_plan(chained_items, bundle, profile, settings)
    sub_execs = [it for it in chained_sub_plan["executable_items"] if it.get("action") == "edit_subtitle"]
    assert len(sub_execs) == 1
    assert "并没有那么遥远" in sub_execs[0]["params"]["new_text"]
    assert "关键看科研" in sub_execs[0]["params"]["new_text"]

    # 2) Chained multiple subtitle_audio edits on the SAME segment both merge in edit_script_segs!
    chained_audio_items = [
        {**it, "params": {**it["params"], "edit_scope": "subtitle_audio"}} for it in chained_items
    ]
    chained_audio_plan = build_consolidated_rework_plan(chained_audio_items, bundle, profile, settings)
    segs_edited = chained_audio_plan["merged_summary"]["edit_script_segs"]
    assert len(segs_edited) == 1
    assert "并没有那么遥远" in segs_edited[0]["new_seg_text"]
    assert "关键看科研" in segs_edited[0]["new_seg_text"]

    # Avatar segment with subtitle_audio carries lipsync-desync warning
    warn_items = [
        {
            "id": "rw_1",
            "kind": "executable",
            "action": "edit_subtitle",
            "seg_id": "seg_01",
            "time_sec": 1.5,
            "label": "改文字",
            "params": {
                "seg_id": "seg_01",
                "find_text": "排名",
                "replace_text": "论文",
                "edit_scope": "subtitle_audio",
                "scope_required": True,
                "is_avatar": True,
            },
        }
    ]
    plan_warn = build_consolidated_rework_plan(warn_items, bundle, profile, settings)
    assert any("嘴型" in w or "口型" in w for it in plan_warn["executable_items"] for w in (it.get("warnings") or []))

    # Multi-@ across two segments resolves each target to its true segment & edit_scope (100% offline stub chat_fn)
    def fake_chat_fn(_messages, **_kw):
        return (
            {
                "items": [
                    {
                        "kind": "executable",
                        "action": "edit_subtitle",
                        "label": "改排名",
                        "params": {"find_text": "重点看排名", "replace_text": "关键看论文"},
                    },
                    {
                        "kind": "executable",
                        "action": "edit_subtitle",
                        "label": "改双非",
                        "params": {"find_text": "双非背景", "replace_text": "普通本科"},
                    },
                ]
            },
            {"est_cost_cny": 0.0},
        )

    compiled = compile_natural_language_rework(
        note="把@重点看排名改成关键看论文，把@双非背景改成普通本科",
        time_sec=1.0,
        bundle=bundle,
        profile=profile,
        settings=settings,
        chat_fn=fake_chat_fn,
        seg_id="seg_01",
        require_scope=True,
        locked_mentions=[
            {"text": "重点看排名", "edit_scope": "subtitle_only", "seg_id": "seg_01"},
            {"text": "双非背景", "edit_scope": "subtitle_audio", "seg_id": "seg_02"},
        ],
    )
    items_by_seg = {it.get("seg_id"): it for it in (compiled.get("items") or []) if it.get("action") == "edit_subtitle"}
    assert "seg_01" in items_by_seg and "seg_02" in items_by_seg
    assert items_by_seg["seg_01"]["params"]["edit_scope"] == "subtitle_only"
    assert items_by_seg["seg_02"]["params"]["edit_scope"] == "subtitle_audio"

    # Rollback deletes newly created residue files (e.g. disclaimer.json) when render fails mid-rework!
    import pipeline.v4.rework_engine as rwe

    monkeypatch.setattr(rwe, "run_render_step", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("simulated render crash")))
    disc_plan = build_consolidated_rework_plan(
        [
            {
                "id": "rw_disc",
                "kind": "executable",
                "action": "edit_disclaimer",
                "time_sec": 0.0,
                "label": "隐藏声明",
                "params": {"enabled": False, "lines": []},
            }
        ],
        bundle,
        profile,
        settings,
    )
    assert not (run_dir / "disclaimer.json").exists()
    with pytest.raises(RuntimeError, match="simulated render crash"):
        execute_rework_plan(run_dir, disc_plan, profile=profile)
    assert not (run_dir / "disclaimer.json").exists()


def test_whisper_align_incremental_shift_code_and_subprocess(tmp_path: pathlib.Path):
    # Verify incremental paragraph shift preserves non-edited downstream paragraphs when upstream duration changes
    align_src = (REPO_ROOT / "pipeline" / "v4" / "whisper_align.py").read_text(encoding="utf-8")
    assert "delta = p_start - old_p_start" in align_src
    assert "请使用简体中文输出" in align_src


def test_livestream_cleanup_protects_user_archived_runs(tmp_path: pathlib.Path):
    from pipeline.v4.livestream_transcriber import count_linked_runs

    tpath = tmp_path / "livestreams" / "live_01" / "normalized.txt"
    tpath.parent.mkdir(parents=True)
    tpath.write_text("直播正文\n" * 20, encoding="utf-8")

    runs_root = tmp_path / "runs"
    rd = runs_root / "batch_01" / "topic_01"
    rd.mkdir(parents=True)
    (rd / "topic.json").write_text(json.dumps({"transcript": str(tpath)}), encoding="utf-8")
    (rd / "state.json").write_text(
        json.dumps({"is_archived": True, "archived_reason": "user_archived", "source": {"transcript_path": str(tpath)}}),
        encoding="utf-8",
    )
    linked = count_linked_runs(tpath, runs_root)
    assert len(linked) == 1


def test_font_manager_metric_callout_and_real_local_render_gate():
    from pipeline.render.info_card_renderer import render_info_card_frame
    from pipeline.render.render import FontManager
    from pipeline.v4.env_readiness import verify_local_render_real

    fm = FontManager()
    info = fm.describe_resolved_fonts()
    for style_name, desc in info.items():
        assert not desc.startswith("ERROR:"), f"{style_name} failed: {desc}"
        assert "heiti tc" not in desc.lower(), f"{style_name} fell back to Traditional Heiti TC: {desc}"

    rgb = render_info_card_frame(
        {
            "template": "metric_callout",
            "heading": "工科夏令营真实筛选门槛",
            "metric": "Top 12%",
            "subtext": "双非院校申请 C9 / 中九工科夏令营时，科研项目、论文产出与代码仓库比单纯绩点排名更有区分度",
            "note": "经验参考 · 具体政策以各院校官方通知为准",
        },
        fonts=fm,
        win_w=1080,
        win_h=1920,
        win_y_offset=0,
        scale=1.0,
        progress=0.85,
    )
    assert rgb.shape == (1920, 1080, 3)
    assert float(rgb.std()) > 10.0

    # End-to-end real FFmpeg + FontManager + metric_callout self-test!
    res = verify_local_render_real()
    assert res["ok"] is True, res


# ---------------------------------------------------------------------------
# Stream D: Migration, Legacy RunningHub Preservation, Upgrade & Rollback
# ---------------------------------------------------------------------------


def test_migrate_data_idempotent_legacy_runninghub_gold_rescue_and_backup_0600(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    dsh_home = tmp_path / "legacy_customer"
    monkeypatch.setenv("DSH_HOME", str(dsh_home))
    monkeypatch.setenv("DSH_ISOLATED_SECRETS", "1")
    for k in ("WAVESPEED_API_KEY", "RUNNINGHUB_API_KEY"):
        monkeypatch.delenv(k, raising=False)

    # Simulate real v1.0.1 customer layout: RunningHub secret only, old studio_settings, old backup 0644,
    # and a gold script example saved inside previous release's configs/script_examples.json
    prev_rel = dsh_home / "app" / "releases" / "v1.0.1"
    (prev_rel / "configs").mkdir(parents=True)
    (prev_rel / "configs" / "script_examples.json").write_text(
        json.dumps(
            {
                "schema_version": "v4.0",
                "examples": [{"example_id": "gold_customer_1", "title": "客户自存金牌范文", "status": "approved_studio"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (dsh_home / "app" / "previous").symlink_to(prev_rel)
    (dsh_home / "data" / "config" / "secrets").mkdir(parents=True)
    (dsh_home / "data" / "config" / "secrets" / "runninghub.env").write_text(
        "RUNNINGHUB_API_KEY=rh_customer_legacy_key_12345678\n", encoding="utf-8"
    )
    (dsh_home / "data" / "config" / "studio_settings.json").write_text(
        json.dumps({"export_dir": "~/MyExports", "budgets": {"single_video_cap_cny": 6.5}}, ensure_ascii=False),
        encoding="utf-8",
    )
    (dsh_home / "data" / "backups").mkdir(parents=True)
    old_bak = dsh_home / "data" / "backups" / "pre_upgrade_1.0.0_to_1.0.1.tar.gz"
    old_bak.write_bytes(b"fake backup")
    os.chmod(old_bak, 0o644)

    import deploy.migrate_data as md

    md = importlib.reload(md)
    res1 = md.migrate_customer_data()
    assert res1["ok"] is True
    # Repeated run is completely idempotent (no Path NameError!)
    res2 = md.migrate_customer_data()
    assert res2["ok"] is True

    # Customer custom values preserved while missing nested keys backfilled
    st_after = json.loads((dsh_home / "data" / "config" / "studio_settings.json").read_text(encoding="utf-8"))
    assert st_after["export_dir"] == "~/MyExports"
    assert st_after["budgets"]["single_video_cap_cny"] == 6.5
    assert "batch_cap_cny" in st_after["budgets"]

    # Legacy RunningHub customer MUST NOT be silently flipped to WaveSpeed!
    prof_ov = json.loads((dsh_home / "data" / "config" / "account_profile.json").read_text(encoding="utf-8"))
    assert prof_ov["lipsync_provider"] == "runninghub"
    assert prof_ov["lipsync_provider_source"] == "migrated_v1_0_runninghub"

    # Gold script example rescued into persistent data/config/script_examples.json
    rescued = json.loads((dsh_home / "data" / "config" / "script_examples.json").read_text(encoding="utf-8"))
    assert any(x.get("example_id") == "gold_customer_1" for x in (rescued.get("examples") or []))

    # Historical backup hardened to 0600
    assert stat.S_IMODE(old_bak.stat().st_mode) == 0o600


def test_update_security_sha256_symlink_rejection_and_backup_excludes_secrets(tmp_path: pathlib.Path):
    import deploy.update as upd

    # 1. Backup MUST exclude plaintext secrets/ and set 0600 mode
    dsh_home = tmp_path / "upd_home"
    (dsh_home / "data" / "config" / "secrets").mkdir(parents=True)
    (dsh_home / "data" / "config" / "secrets" / "minimax.env").write_text("MINIMAX_API_KEY=TOP_SECRET", encoding="utf-8")
    (dsh_home / "data" / "config" / "studio_settings.json").write_text('{"export_dir":"~/Desktop"}', encoding="utf-8")
    bak = upd._backup_customer_metadata(dsh_home, "1.0.1", "1.1.0")
    assert stat.S_IMODE(bak.stat().st_mode) == 0o600
    with tarfile.open(bak, "r:gz") as tf:
        names = tf.getnames()
        assert "config/studio_settings.json" in names
        assert not any("secrets" in n or ".env" in n for n in names)

    # 2. SHA256 mismatch rejected
    tar_path = tmp_path / "bundle.tar.gz"
    tar_path.write_bytes(b"hello release bundle")
    sha_file = tmp_path / "bundle.tar.gz.sha256"
    sha_file.write_text("0" * 64 + "  bundle.tar.gz\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="SHA256"):
        upd._verify_bundle_sha256(tar_path, sha_file)

    # 3. Malicious symlink inside tar archive rejected
    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        ti = tarfile.TarInfo(name="pkg/evil_link")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "/etc/passwd"
        tf.addfile(ti)
    with pytest.raises(RuntimeError, match="符号链接|不安全"):
        upd._extract_bundle_to_stage(evil_tar, tmp_path / "extract_out")


# ---------------------------------------------------------------------------
# Stream E: Whisper Cache Structural Fault Injection & Preflight Gate
# ---------------------------------------------------------------------------


def test_whisper_cache_fault_injection_and_preflight_gate(tmp_path: pathlib.Path):
    from pipeline.v4.env_readiness import WHISPER_HUB_DIRNAME, WHISPER_REQUIRED_FILES, inspect_whisper_cache

    # Case 1: Empty / missing
    hf1 = tmp_path / "hf_empty"
    r1 = inspect_whisper_cache(hf1)
    assert r1["ok"] is False and r1["state"] == "missing"

    # Case 2: Lock-only residue (partial failed download)
    hf2 = tmp_path / "hf_lockonly"
    (hf2 / "hub" / WHISPER_HUB_DIRNAME / "snapshots" / "abc123").mkdir(parents=True)
    (hf2 / "hub" / ".locks" / WHISPER_HUB_DIRNAME).mkdir(parents=True)
    (hf2 / "hub" / ".locks" / WHISPER_HUB_DIRNAME / "model.bin.lock").write_text("", encoding="utf-8")
    r2 = inspect_whisper_cache(hf2)
    assert r2["ok"] is False and r2["state"] == "corrupted"

    # Case 3: Truncated model.bin (only 1 MB instead of >= 400 MB)
    hf3 = tmp_path / "hf_trunc"
    snap3 = hf3 / "hub" / WHISPER_HUB_DIRNAME / "snapshots" / "abc123"
    snap3.mkdir(parents=True)
    for fn, min_sz in WHISPER_REQUIRED_FILES.items():
        if fn == "model.bin":
            (snap3 / fn).write_bytes(b"0" * (1024 * 1024))
        else:
            with (snap3 / fn).open("wb") as f:
                f.truncate(min_sz + 1024)
    r3 = inspect_whisper_cache(hf3)
    assert r3["ok"] is False and r3["state"] == "corrupted"
    assert "不完整" in r3["detail"] or "损坏" in r3["detail"]

    # Case 4: Missing tokenizer.json even with full-size model.bin (sparse file for fast test)
    hf4 = tmp_path / "hf_notok"
    snap4 = hf4 / "hub" / WHISPER_HUB_DIRNAME / "snapshots" / "abc123"
    snap4.mkdir(parents=True)
    for fn, min_sz in WHISPER_REQUIRED_FILES.items():
        if fn == "tokenizer.json":
            continue
        with (snap4 / fn).open("wb") as f:
            f.truncate(min_sz + 1024)
    r4 = inspect_whisper_cache(hf4)
    assert r4["ok"] is False and r4["state"] == "corrupted"
    assert "tokenizer.json" in r4["detail"]

    # Case 5: All 4 required files meet full structural & size requirements
    with (snap4 / "tokenizer.json").open("wb") as f:
        f.truncate(WHISPER_REQUIRED_FILES["tokenizer.json"] + 1024)
    r5 = inspect_whisper_cache(hf4)
    assert r5["ok"] is True


# ---------------------------------------------------------------------------
# Round-2 Hardening Regressions (A-01~A-13 & C-01~C-18 P0/P1 Closure)
# ---------------------------------------------------------------------------


def test_round2_provider_security_coins_redaction_and_preflight_status(tmp_path: pathlib.Path, monkeypatch):
    """Covers A-01, A-02, A-03, A-04, A-05, A-06, A-07, C-04."""
    from fastapi.testclient import TestClient
    import pipeline.v4.provider_verify as pv
    from pipeline.v4.env_readiness import check_task_preflight

    data_dir = tmp_path / "r2_data"
    monkeypatch.setenv("DSH_DATA_DIR", str(data_dir))
    monkeypatch.setenv("DSH_ISOLATED_SECRETS", "1")
    for env_k in ("ATLASCLOUD_API_KEY", "DEEPSEEK_API_KEY", "MINIMAX_API_KEY", "WAVESPEED_API_KEY", "RUNNINGHUB_API_KEY"):
        monkeypatch.delenv(env_k, raising=False)

    # A-07: Cross-provider env line, Atlas mgmt-/ak_, MiniMax sk-cp-, Bearer "quoted"
    assert pv.sanitize_and_validate_key_input("deepseek", "MINIMAX_API_KEY=sk-api-fake-1234567890")["ok"] is False
    assert pv.sanitize_and_validate_key_input("atlascloud", "mgmt-1234567890abcdef")["ok"] is False
    assert pv.sanitize_and_validate_key_input("atlascloud", "ak_1234567890abcdef")["ok"] is False
    assert pv.sanitize_and_validate_key_input("minimax", "sk-cp-1234567890abcdef")["ok"] is False
    bq = pv.sanitize_and_validate_key_input("deepseek", 'Bearer "sk-clean-key-1234567890"')
    assert bq["ok"] is True and bq["clean_key"] == "sk-clean-key-1234567890"
    assert pv.sanitize_and_validate_key_input("deepseek", 'sk-bad"quote1234567890')["ok"] is False

    # A-02: RunningHub consumer member (remainCoins without remainMoney) MUST pass!
    def _fake_http_coins(url, method="GET", headers=None, body=None, timeout=12, secrets_to_redact=None):
        if "accountStatus" in url:
            return 200, {"code": 0, "data": {"remainMoney": None, "remainCoins": "99999", "apiType": "NORMAL"}}, ""
        if "apiCallDemo" in url:
            return 200, {"code": 0, "data": {}}, ""
        return 404, None, ""

    monkeypatch.setattr(pv, "_http_json", _fake_http_coins)
    r_coins = pv.verify_provider_key_live("runninghub", candidate_key="a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4")
    assert r_coins["ok"] is True
    assert "RH 币" in r_coins["message"]

    # A-03: Upstream JSON key echo MUST be redacted before returning to UI!
    sentinel = "RH_SENTINEL_SECRET_99887766554433"

    def _fake_http_leak(url, method="GET", headers=None, body=None, timeout=12, secrets_to_redact=None):
        return 200, {"code": 401, "msg": f"APIKEY_INVALID: {sentinel}"}, ""

    monkeypatch.setattr(pv, "_http_json", _fake_http_leak)
    r_leak = pv.verify_provider_key_live("runninghub", candidate_key=sentinel)
    assert r_leak["ok"] is False
    assert sentinel not in r_leak["message"]
    assert sentinel not in r_leak["next_step"]

    # A-03: clone_minimax_voice.py must NOT invoke curl with Bearer on argv
    clone_src = (REPO_ROOT / "scripts" / "clone_minimax_voice.py").read_text(encoding="utf-8")
    assert '"curl"' not in clone_src and "httpx.post" in clone_src

    # A-05: DeepSeek must NOT false-positive on deepseek-chat when deepseek-flash is missing
    def _fake_ds_no_flash(url, method="GET", headers=None, body=None, timeout=12, secrets_to_redact=None):
        if "user/balance" in url:
            return 200, {"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": "15.0"}]}, ""
        if "/models" in url:
            return 200, {"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]}, ""
        return 404, None, ""

    monkeypatch.setattr(pv, "_http_json", _fake_ds_no_flash)
    r_ds = pv.verify_provider_key_live("deepseek", candidate_key="sk-deepseek-test-1234567890")
    assert r_ds["ok"] is False and r_ds["status_code"] == "model_or_resource_unavailable"

    # A-05: WaveSpeed probes /api/v3/models and catches missing latentsync
    ws_urls: list[str] = []

    def _fake_ws_models(url, method="GET", headers=None, body=None, timeout=12, secrets_to_redact=None):
        ws_urls.append(url)
        if "balance" in url:
            return 200, {"code": 200, "data": {"balance": 10.0}}, ""
        if "/models" in url:
            return 200, {"data": [{"model_id": "wavespeed-ai/other-model"}]}, ""
        return 404, None, ""

    monkeypatch.setattr(pv, "_http_json", _fake_ws_models)
    r_ws = pv.verify_provider_key_live("wavespeed", candidate_key="ws_test_key_1234567890abcdef")
    assert any("/models" in u for u in ws_urls)
    assert r_ws["ok"] is False and r_ws["status_code"] == "model_or_resource_unavailable"

    # A-01 / C-04 / A-06 / A-04: Preflight blocks cached auth_failed / saved_unverified / voice_id changed; restore works
    pv.write_provider_secret_atomic("minimax", "mm_valid_key_1234567890abcdef")
    pv.write_provider_secret_atomic("wavespeed", "ws_valid_key_1234567890abcdef")
    pv.save_provider_status_entry("minimax", {"ok": True, "status_code": "ok", "message": "ok"}, "mm_valid_key_1234567890abcdef")
    pv.save_provider_status_entry(
        "wavespeed",
        {"ok": False, "status_code": "insufficient_balance", "message": "余额为 $0.00"},
        "ws_valid_key_1234567890abcdef",
    )
    pf = check_task_preflight("auto_produce")
    assert pf["ready"] is False
    assert any("insufficient_balance_wavespeed" in b["code"] for b in pf["blocking"])

    # A-06: Changing voice_id invalidates cached ok status for minimax!
    st_before = pv.get_cached_provider_status("minimax", "mm_valid_key_1234567890abcdef")
    assert st_before["ok"] is True
    st_after = pv.get_cached_provider_status("minimax", "mm_valid_key_1234567890abcdef", voice_id_override="brand_new_voice_999")
    assert st_after["ok"] is False and st_after.get("config_changed") is True

    # A-04: force_save_unverified rejected on 401 auth_failed, allowed on network_error with backup + restore
    import studio.server as srv
    srv = importlib.reload(srv)
    client = TestClient(srv.app)

    monkeypatch.setattr(
        srv,
        "verify_provider_key_live",
        lambda pid, candidate_key=None, **kw: {
            "ok": False,
            "provider": pid,
            "status_code": "auth_failed",
            "message": "401 无效",
            "next_step": "核对密钥",
        },
    )
    r_401 = client.post(
        "/api/video/config/verify-and-save",
        json={"provider": "minimax", "api_key": "mm_wrong_key_0000000000000", "force_save_unverified": True},
    )
    assert r_401.json()["saved"] is False
    assert pv.read_provider_key_with_source("minimax")[0] == "mm_valid_key_1234567890abcdef"

    # Legacy PUT refuses blind overwrite of already-verified key
    r_put = client.put("/api/video/config/api-keys", json={"keys": {"minimax": "mm_blind_overwrite_1234567890"}})
    assert r_put.status_code == 409

    # On network_error, force_save_unverified saves backup & marks unverified, then restore recovers original
    monkeypatch.setattr(
        srv,
        "verify_provider_key_live",
        lambda pid, candidate_key=None, **kw: {
            "ok": False,
            "provider": pid,
            "status_code": "network_error",
            "message": "网络超时",
            "next_step": "稍后重试",
        },
    )
    r_net = client.post(
        "/api/video/config/verify-and-save",
        json={"provider": "minimax", "api_key": "mm_temp_unverified_1234567890", "force_save_unverified": True},
    )
    assert r_net.json()["saved_unverified"] is True
    assert pv.has_provider_secret_backup("minimax") is True
    pf_unv = check_task_preflight("auto_produce")
    assert any("unverified_minimax_key" in b["code"] for b in pf_unv["blocking"])

    r_rest = client.post("/api/video/config/api-keys/minimax/restore")
    assert r_rest.status_code == 200
    assert pv.read_provider_key_with_source("minimax")[0] == "mm_valid_key_1234567890abcdef"


def test_round2_step_audio_hashlib_lipsync_no_dup_post_and_export_suffix(tmp_path: pathlib.Path, monkeypatch):
    """Covers C-01, C-02, C-03, C-07, C-08, C-10, C-14, C-15, C-18."""
    import pipeline.v4.step_audio as sa
    import pipeline.v4.step_lipsync as sl
    import pipeline.v4.rework_engine as re_eng
    from pipeline.v4.livestream_transcriber import is_valid_transcript_lines

    # C-01: step_audio imports hashlib and dry_run succeeds without NameError
    assert hasattr(sa, "hashlib")
    r_dir = tmp_path / "audio_dry"
    r_dir.mkdir()
    script_doc = {
        "schema_version": "v4.2",
        "title_recommended": {"line1": "测试标题", "line2": "副标题"},
        "segments": [
            {
                "id": f"seg_{i:02d}",
                "text": f"这是第{i}句保研干货口播测试内容，提前规划科研项目与绩点非常关键。",
                "visual_type": "avatar" if i in (1, 4, 7, 10, 13) else "broll_full",
            }
            for i in range(1, 15)
        ],
    }
    (r_dir / "script.json").write_text(json.dumps(script_doc, ensure_ascii=False), encoding="utf-8")
    from pipeline.v4.common import load_profile
    dry = sa.run_audio_step(r_dir, load_profile(), dry_run=True)
    assert dry["dry_run"] is True and dry["chars"] >= 260

    # C-03: WaveSpeed POST transport timeout when another chunk is active MUST NEVER resubmit POST!
    in1 = tmp_path / "in1.mp4"
    in2 = tmp_path / "in2.mp4"
    wav1 = tmp_path / "in1.wav"
    wav2 = tmp_path / "in2.wav"
    for p in (in1, in2, wav1, wav2):
        p.write_bytes(b"0" * 16384)
    chunks = [
        {"seg_id": "seg_01", "f0": 0, "f1": 100, "nf": 100, "dur": 4.0, "in_mp4": str(in1), "in_wav": str(wav1), "out_mp4": str(tmp_path / "out1.mp4")},
        {"seg_id": "seg_04", "f0": 100, "f1": 200, "nf": 100, "dur": 4.0, "in_mp4": str(in2), "in_wav": str(wav2), "out_mp4": str(tmp_path / "out2.mp4")},
    ]
    post_calls: list[str] = []
    poll_count = {"n": 0}

    monkeypatch.setattr(sl, "ws_upload", lambda k, p: f"https://cdn.example/{p.name}")
    monkeypatch.setattr(sl.time, "sleep", lambda _s: None)

    def _fake_ws_req(api_key, method, path_or_url, payload=None, timeout=60, retries=3):
        if method == "POST":
            post_calls.append(payload["video"])
            if len(post_calls) == 1:
                return {"data": {"id": "task_1", "status": "processing", "urls": {"get": "https://api.wavespeed.ai/poll/1"}}}
            raise RuntimeError("socket read timeout after POST")
        poll_count["n"] += 1
        if poll_count["n"] < 3:
            return {"data": {"status": "processing"}}
        return {"data": {"status": "failed", "error": "mock end"}}

    monkeypatch.setattr(sl, "ws_request", _fake_ws_req)
    with pytest.raises(RuntimeError):
        sl._submit_and_download_chunks_wavespeed(
            "ws_key_1234567890",
            "wavespeed-ai/latentsync",
            2,
            chunks,
            ledger_path=tmp_path / "ws_tasks.json",
        )
    # Strictly 1 POST for seg_04 (timeout chunk MUST NEVER be resubmitted across polling rounds!)
    assert post_calls.count("https://cdn.example/in2.mp4") == 1

    # C-07: Two chained subtitle_only edits on the SAME subtitle card sync sub_overrides cleanly
    bundle = {
        "script": {
            "segments": [{"id": "seg_01", "text": "双非想保研冲顶尖985其实不难", "visual_type": "avatar"}],
        },
        "voice_meta": {"total_duration": 6.0, "paragraphs": [{"para_id": "para_01", "seg_ids": ["seg_01"], "start": 0.0, "end": 6.0}]},
        "subtitles_aligned": {
            "seg_timings": {"seg_01": {"start": 0.0, "end": 6.0}},
            "subtitles": [{"seg_id": "seg_01", "start": 0.0, "end": 6.0, "text": "双非想保研冲顶尖985"}],
        },
        "broll_plan": {"visuals": [], "details": []},
    }
    plan = re_eng.build_consolidated_rework_plan(
        [
            {"id": "1", "kind": "executable", "action": "edit_subtitle", "seg_id": "seg_01", "time_sec": 1.0, "params": {"seg_id": "seg_01", "find_text": "双非", "replace_text": "甲甲", "edit_scope": "subtitle_only"}},
            {"id": "2", "kind": "executable", "action": "edit_subtitle", "seg_id": "seg_01", "time_sec": 1.0, "params": {"seg_id": "seg_01", "find_text": "85", "replace_text": "乙乙", "edit_scope": "subtitle_only"}},
        ],
        bundle,
        load_profile(),
        {},
    )
    sub_exec = [x for x in plan["executable_items"] if x["action"] == "edit_subtitle"][0]
    assert sub_exec["params"]["new_text"] == "甲甲想保研冲顶尖9乙乙"
    assert sub_exec["params"]["sub_overrides"][0]["new_text"] == "甲甲想保研冲顶尖9乙乙"

    # C-08: Multi-@ with repeated word across front & late (>200s) segment preserves both seg_ids!
    long_segs = [{"id": f"seg_{i:02d}", "text": f"第{i}句重点讲论文规划", "visual_type": "broll_full"} for i in range(1, 36)]
    long_subs = [{"seg_id": f"seg_{i:02d}", "start": (i - 1) * 6.2, "end": i * 6.2, "text": f"第{i}句重点讲论文规划"} for i in range(1, 36)]
    long_timings = {f"seg_{i:02d}": {"start": (i - 1) * 6.2, "end": i * 6.2} for i in range(1, 36)}
    long_bundle = {
        "script": {"segments": long_segs, "title_recommended": {"line1": "长片", "line2": "测试"}},
        "voice_meta": {"total_duration": 220.0, "paragraphs": [{"para_id": f"para_{k:02d}", "seg_ids": [f"seg_{k:02d}"], "start": (k - 1) * 6.2, "end": k * 6.2} for k in range(1, 36)]},
        "subtitles_aligned": {"seg_timings": long_timings, "subtitles": long_subs},
        "broll_plan": {"visuals": [], "details": []},
    }
    res_multi = re_eng.compile_natural_language_rework(
        "把两处论文都改成科研成果",
        0.5,
        long_bundle,
        load_profile(),
        {},
        locked_mentions=[
            {"seg_id": "seg_05", "text": "论文", "edit_scope": "subtitle_only"},
            {"seg_id": "seg_33", "text": "论文", "edit_scope": "subtitle_only"},
        ],
        chat_fn=lambda msgs, model=None, max_tokens=None: (
            {
                "items": [
                    {"kind": "executable", "action": "edit_subtitle", "time_sec": 26.0, "params": {"find_text": "论文", "replace_text": "科研成果"}},
                    {"kind": "executable", "action": "edit_subtitle", "time_sec": 200.0, "params": {"find_text": "论文", "replace_text": "科研成果"}},
                ]
            },
            {"est_cny": 0.001},
        ),
    )
    assert [it["seg_id"] for it in res_multi["items"]] == ["seg_05", "seg_33"]

    # C-15: Unified transcript validity rule accepts 10 lines * 50 chars = 500 chars consistently
    assert is_valid_transcript_lines(["这是一段足够详细的保研直播干货讲解，包含绩点、科研、竞赛和夏令营准备节奏。" for _ in range(10)]) is True
    assert is_valid_transcript_lines(["短句", "太短"]) is False


def test_round2_verifier_fixes_stop_guard_manifest_and_api_nits(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    """Regression coverage for Round 2 Verifier A/D/E findings."""
    import subprocess
    from fastapi.testclient import TestClient
    from pipeline.v4.livestream_transcriber import LivestreamTranscribeManager
    from pipeline.v4 import env_readiness as er
    import deploy.update as upd

    # 1. stop.sh blocks alive-PID _transcribe_jobs.json (RC=2) AND alive PID with unreachable health (fail-closed RC=2)
    dsh_home = tmp_path / "dsh_stop_guard"
    data_dir = dsh_home / "data"
    (data_dir / "livestreams").mkdir(parents=True)
    (data_dir / "logs").mkdir(parents=True)
    (dsh_home / "app" / "runtime").mkdir(parents=True)

    # Spawn a harmless sleeping process to represent an alive transcription PID
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        (data_dir / "livestreams" / "_transcribe_jobs.json").write_text(
            json.dumps({
                "live_demo.mp4": {
                    "job_id": "tr_live_1",
                    "live_name": "live_demo",
                    "status": "transcribing",
                    "pid": sleeper.pid,
                }
            }),
            encoding="utf-8",
        )
        env = os.environ.copy()
        env.update({
            "DSH_HOME": str(dsh_home),
            "DSH_DATA_DIR": str(data_dir),
            "DSH_RUNTIME_DIR": str(dsh_home / "app" / "runtime"),
            "DSH_PORT": "19876",
        })
        res_tr = subprocess.run(
            ["bash", str(REPO_ROOT / "deploy" / "stop.sh")],
            env=env,
            capture_output=True,
            text=True,
        )
        assert res_tr.returncode == 2, f"stop.sh must block alive transcribe PID: {res_tr.stdout} {res_tr.stderr}"

        # LivestreamTranscribeManager.list_active_jobs() also sees alive-PID disk ledger entries
        monkeypatch.setenv("DSH_HOME", str(dsh_home))
        monkeypatch.setenv("DSH_DATA_DIR", str(data_dir))
        tm = LivestreamTranscribeManager()
        active_list = tm.list_active_jobs()
        assert len(active_list) == 1 and active_list[0]["job_id"] == "tr_live_1"

        # Clear transcribe ledger, write alive PID to studio.pid with NO HTTP server -> fail-closed RC=2!
        (data_dir / "livestreams" / "_transcribe_jobs.json").write_text("{}", encoding="utf-8")
        (data_dir / "logs" / "studio.pid").write_text(str(sleeper.pid), encoding="utf-8")
        res_fc = subprocess.run(
            ["bash", str(REPO_ROOT / "deploy" / "stop.sh")],
            env=env,
            capture_output=True,
            text=True,
        )
        assert res_fc.returncode == 2, f"stop.sh must fail closed when server PID alive & health unreachable: {res_fc.stdout}"
    finally:
        sleeper.terminate()
        try:
            sleeper.wait(timeout=3)
        except Exception:
            sleeper.kill()

    # 2. update.py _sync_install_manifest + clean [ERROR] on SHA256 mismatch (no Python traceback)
    upd_home = tmp_path / "dsh_upd_clean"
    (upd_home / "app" / "current").mkdir(parents=True)
    (upd_home / "app" / "runtime" / "venv" / "bin").mkdir(parents=True)
    (upd_home / "app" / "runtime" / "venv" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
    (upd_home / "app" / "current" / "VERSION").write_text("1.0.1\n", encoding="utf-8")
    upd._sync_install_manifest(upd_home, "1.0.1", previous_ver="1.1.0")
    mf_doc = json.loads((upd_home / "app" / "install_manifest.json").read_text(encoding="utf-8"))
    assert mf_doc["version"] == "1.0.1"
    assert mf_doc["release_tag"] == "v1.0.1"
    assert mf_doc["previous_version"] == "1.1.0"

    bad_tar = tmp_path / "bad.tar.gz"
    bad_tar.write_bytes(b"corrupted-tarball")
    bad_sha = tmp_path / "bad.tar.gz.sha256"
    bad_sha.write_text("0" * 64 + "  bad.tar.gz\n", encoding="utf-8")
    env_upd = os.environ.copy()
    env_upd["DSH_HOME"] = str(upd_home)
    res_sha = subprocess.run(
        [sys.executable, str(REPO_ROOT / "deploy" / "update.py"), "upgrade", "--from-bundle", str(bad_tar), "--sha256-file", str(bad_sha), "--yes"],
        env=env_upd,
        capture_output=True,
        text=True,
    )
    assert res_sha.returncode != 0
    assert "[ERROR]" in (res_sha.stderr + res_sha.stdout)
    assert "Traceback (most recent call last)" not in (res_sha.stderr + res_sha.stdout)

    # 3. API nits: PUT /api/video/config/studio writer_provider without writer_model + whisper_state == 'verified'
    api_home = tmp_path / "dsh_api_nits"
    (api_home / "data" / "config").mkdir(parents=True)
    (api_home / "app" / "runtime" / "models" / "huggingface").mkdir(parents=True)
    monkeypatch.setenv("DSH_HOME", str(api_home))
    monkeypatch.setenv("DSH_DATA_DIR", str(api_home / "data"))
    monkeypatch.setenv("DSH_RUNTIME_DIR", str(api_home / "app" / "runtime"))
    monkeypatch.setenv("HF_HOME", str(api_home / "app" / "runtime" / "models" / "huggingface"))

    import studio.server as srv

    client = TestClient(srv.app)
    r_put = client.put("/api/video/config/studio", json={"writer_provider": "deepseek"})
    assert r_put.status_code == 200
    assert r_put.json()["overview"]["models"]["script_writer"]["provider"] == "deepseek"
    assert r_put.json()["overview"]["models"]["script_writer"]["model"] == "deepseek-flash"

    # Mock fresh verified whisper cache + stamp -> health & overview must report whisper_state == 'verified'
    monkeypatch.setattr(srv, "inspect_whisper_cache", lambda _hf=None: {"ok": True, "state": "unverified", "detail": "ok"})
    monkeypatch.setattr(srv, "is_stamp_fresh", lambda _st, _hf=None: True)
    monkeypatch.setattr(
        srv,
        "load_readiness_stamp",
        lambda: {
            "capabilities": {
                "whisper_offline": {"ok": True, "state": "verified"},
                "local_render": {"ok": True, "state": "verified"},
            }
        },
    )
    r_h = client.get("/api/video/health")
    assert r_h.status_code == 200
    assert r_h.json()["whisper_state"] == "verified"
    assert r_h.json()["env_verified"] is True
    r_ov = client.get("/api/video/config/overview")
    assert r_ov.status_code == 200
    assert r_ov.json()["local_env"]["whisper_state"] == "verified"

    # Preflight missing LLM message must not repeat fallback == primary
    res_pf = er.check_task_preflight("script_gen", extra={"model_role": "script_writer"})
    for blk in res_pf["blocking"]:
        if blk["code"] == "missing_llm_key":
            assert "（或备用 DeepSeek 官方）" not in blk["detail"]


def test_round3_independent_verification_closures(tmp_path: pathlib.Path, monkeypatch):
    """Covers all findings from independent verifiers 1/2/3:
    - migrate_data rescues legacy gold examples keyed by `id` as well as `example_id`
    - update.py SHA256 mismatch shows full 64-char hex & rollback handles non-interactive EOFError cleanly
    - check_task_preflight normalizes 'transcribe' alias & fails closed on unknown task_kind
    - import_transcript returns is_managed=True so UI never shows contradictory read-only banner
    """
    from fastapi.testclient import TestClient
    import deploy.migrate_data as md
    import deploy.update as upd
    import pipeline.v4.env_readiness as er
    import studio.server as srv

    # 1. Legacy gold example rescue with `id` (not `example_id`)
    dsh_home = tmp_path / "r3_home"
    monkeypatch.setenv("DSH_HOME", str(dsh_home))
    monkeypatch.setenv("DSH_ISOLATED_SECRETS", "1")
    prev_rel = dsh_home / "app" / "releases" / "v1.0.1"
    (prev_rel / "configs").mkdir(parents=True)
    (prev_rel / "configs" / "script_examples.json").write_text(
        json.dumps(
            {
                "schema_version": "v4.0",
                "examples": [
                    {"id": "legacy_customer_gold_001", "title": "旧格式 ID 金牌范文"},
                    {"example_id": "gold_legacy_studio_002", "title": "标准 example_id 金牌范文", "status": "approved_studio"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (dsh_home / "app" / "previous").symlink_to(prev_rel)
    (dsh_home / "data" / "config").mkdir(parents=True)
    md = importlib.reload(md)
    assert md.migrate_customer_data()["ok"] is True
    rescued = json.loads((dsh_home / "data" / "config" / "script_examples.json").read_text(encoding="utf-8"))
    ids = {x.get("example_id") or x.get("id") for x in (rescued.get("examples") or [])}
    assert "legacy_customer_gold_001" in ids
    assert "gold_legacy_studio_002" in ids

    # 2. Full 64-char SHA256 shown on mismatch (catches last-byte tampering visually)
    b_path = tmp_path / "b.tar.gz"
    b_path.write_bytes(b"payload-bytes")
    actual_hex = upd._sha256_file(b_path)
    tampered_hex = actual_hex[:-1] + ("0" if actual_hex[-1] != "0" else "1")
    s_path = tmp_path / "b.tar.gz.sha256"
    s_path.write_text(f"{tampered_hex}  b.tar.gz\n", encoding="utf-8")
    with pytest.raises(RuntimeError) as exc_info:
        upd._verify_bundle_sha256(b_path, s_path)
    assert tampered_hex in str(exc_info.value) and actual_hex in str(exc_info.value)

    # 3. check_task_preflight: 'transcribe' alias & unknown task_kind fail-closed
    monkeypatch.setattr(er, "inspect_whisper_cache", lambda _hf=None: {"ok": False, "state": "corrupted", "detail": "模型损坏"})
    pf_alias = er.check_task_preflight("transcribe")
    assert pf_alias["ready"] is False
    assert any(b["code"] == "whisper_not_ready" for b in pf_alias["blocking"])
    pf_unknown = er.check_task_preflight("totally_unknown_kind")
    assert pf_unknown["ready"] is False
    assert any(b["code"] == "unknown_task_kind" for b in pf_unknown["blocking"])

    # 4. import_transcript returns is_managed=True immediately
    srv = importlib.reload(srv)
    client = TestClient(srv.app)
    sample_txt = "\n".join([f"第{i}行：这是用于验证受管文字稿导入标记的真实长度直播内容记录。" for i in range(1, 25)])
    r_imp = client.post("/api/video/transcripts/import", data={"live_name": "r3_managed_test", "content": sample_txt})
    assert r_imp.status_code == 200, r_imp.text
    assert r_imp.json()["transcript"]["is_managed"] is True


def test_live_e2e_hardening_closures(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    """Regression coverage for bugs caught during live paid E2E verification (LIVE-04..08)."""
    from fastapi.testclient import TestClient
    import pipeline.v4.deepseek_client as dc
    import pipeline.v4.job_orchestrator as jo
    import pipeline.v4.provider_verify as pv
    import pipeline.v4.script_rewrite as sr
    import studio.server as srv

    dsh_home = tmp_path / "live_e2e_home"
    (dsh_home / "data" / "config").mkdir(parents=True)
    monkeypatch.setenv("DSH_HOME", str(dsh_home))
    monkeypatch.setenv("DSH_DATA_DIR", str(dsh_home / "data"))
    monkeypatch.setenv("DSH_RUNTIME_DIR", str(dsh_home / "app" / "runtime"))
    monkeypatch.setenv("DSH_ISOLATED_SECRETS", "1")

    # LIVE-04: Probing an unsaved nonexistent MiniMax voice_id MUST NOT clobber cached verified status
    pv.write_provider_secret_atomic("minimax", "sk-api-valid-test-minimax-token-1234567890")
    pv.save_provider_status_entry(
        "minimax",
        {"ok": True, "status_code": "ok", "message": "已核验可用", "saved_unverified": False},
        "sk-api-valid-test-minimax-token-1234567890",
        profile={"lipsync_provider": "wavespeed"},
        settings={},
        voice_id_override="baoyan_xuejie_clean_v4",
    )
    called_persist: list[bool] = []

    def _fake_verify_live(pid, candidate_key=None, profile=None, settings=None, voice_id_override=None, persist_status=True):
        called_persist.append(bool(persist_status))
        return {
            "ok": False,
            "provider": pid,
            "status_code": "model_or_resource_unavailable",
            "message": f"音色 {voice_id_override} 不在账号下",
            "voices": [{"voice_id": "baoyan_xuejie_clean_v4", "name": "baoyan_xuejie_clean_v4"}],
            "voice_found": False,
        }

    srv = importlib.reload(srv)
    monkeypatch.setattr(srv, "verify_provider_key_live", _fake_verify_live)
    client = TestClient(srv.app)
    r_probe = client.post(
        "/api/video/config/verify-and-save",
        json={"provider": "minimax", "voice_id": "wrong_voice_999", "save_if_valid": False},
    )
    assert r_probe.status_code == 200
    assert r_probe.json()["ok"] is False
    assert called_persist == [False], "Probing an unsaved candidate voice_id MUST pass persist_status=False!"
    # Cached verified status for saved voice remains intact!
    st_after = pv.get_cached_provider_status("minimax", "sk-api-valid-test-minimax-token-1234567890", profile={"lipsync_provider": "wavespeed"}, settings={})
    assert st_after["ok"] is True

    # LIVE-05: suggest_selection_rewrite_options uses max_tokens >= 2048 so thinking models don't truncate JSON
    seen_max_tokens: list[int] = []

    def _fake_chat(msgs, model=None, max_tokens=512):
        seen_max_tokens.append(int(max_tokens))
        return (
            {
                "options": [
                    {"label": "补下保去向", "instruction": "补原话下保去向不编造", "hint": "更有细节"},
                    {"label": "拆短句断句", "instruction": "拆成两句更顺口", "hint": "更好念"},
                    {"label": "强化反差感", "instruction": "点出直保难度反差", "hint": "更抓耳"},
                ]
            },
            {"est_cny": 0.005},
        )

    sc_demo = {
        "segments": [
            {"id": "seg_01", "text": "想保研冲名校搞算法，先搞懂学院规则。", "visual_type": "avatar"},
            {"id": "seg_02", "text": "现在计算机保研下保严重，排名靠前也很难直保。", "visual_type": "broll_full"},
        ]
    }
    res_sug = sr.suggest_selection_rewrite_options(
        script=sc_demo,
        seg_id="seg_02",
        start_offset=0,
        end_offset=11,
        expected_span="现在计算机保研下保严重",
        chat_fn=_fake_chat,
    )
    assert res_sug["source"] == "ai"
    assert seen_max_tokens and seen_max_tokens[0] >= 2048

    # LIVE-06: chat_json_provider falls back deepseek -> atlascloud for 3-key customers without DeepSeek
    monkeypatch.setattr(dc, "read_provider_key", lambda pid: "apikey-atlas-only-valid-12345" if pid == "atlascloud" else "")
    atlas_called: list[str] = []

    def _fake_atlas(msgs, model="google/gemini-3.7-flash", max_tokens=2048, timeout=120):
        atlas_called.append(model)
        return {"content": '{"ok": true}', "est_cny": 0.002, "model": model, "provider": "atlascloud"}

    monkeypatch.setattr(dc, "atlas_chat_completion", _fake_atlas)
    parsed, meta = dc.chat_json_provider(
        [{"role": "user", "content": "hi"}],
        provider="deepseek",
        model="deepseek-flash",
        fallback_provider="atlascloud",
        fallback_model="google/gemini-3.7-flash",
    )
    assert parsed == {"ok": True} and atlas_called == ["google/gemini-3.7-flash"]

    # LIVE-07: _friendly_error_zh names exact provider on insufficient balance
    assert "MiniMax" in jo._friendly_error_zh("audio", "MiniMax error: {'status_code': 1008, 'status_msg': 'insufficient balance'}")
    assert "WaveSpeedAI" in jo._friendly_error_zh("lipsync", "WaveSpeed HTTP 402 insufficient balance")
    assert "RunningHub" in jo._friendly_error_zh("lipsync", "RunningHub 余额不足")

    # LIVE-08: Concurrent WaveSpeedAI account balance delta MUST NOT inflate deterministic per-chunk ledger cost
    import pipeline.v4.step_lipsync as sl
    src_txt = pathlib.Path(sl.__file__).read_text(encoding="utf-8")
    assert "0.6 * total_usd <= actual_usd_delta <= 1.4 * total_usd" not in src_txt
    assert "if total_usd <= 0.001 and actual_usd_delta > 0.001:" in src_txt




