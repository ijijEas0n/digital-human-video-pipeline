#!/usr/bin/env python3
"""Automated tests for V1.0 standalone deployment: program/data separation, asset pack portability, health & upgrade guards."""
from __future__ import annotations

import importlib
import json
import pathlib
import sys
import tarfile

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_runtime_paths_program_data_separation(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    dsh_home = tmp_path / "DigitalHumanStudio"
    monkeypatch.setenv("DSH_HOME", str(dsh_home))
    monkeypatch.delenv("DSH_DATA_DIR", raising=False)
    monkeypatch.delenv("STUDIO_RUNS_ROOT", raising=False)
    monkeypatch.delenv("STUDIO_SETTINGS_PATH", raising=False)
    monkeypatch.setenv("DSH_ISOLATED_SECRETS", "1")
    for k in ("ATLASCLOUD_API_KEY", "DEEPSEEK_API_KEY", "MINIMAX_API_KEY", "RUNNINGHUB_API_KEY"):
        monkeypatch.delenv(k, raising=False)

    import pipeline.v4.runtime_paths as rp
    import pipeline.v4.common as cm
    import pipeline.v4.studio_config as sc

    rp = importlib.reload(rp)
    cm = importlib.reload(cm)
    sc = importlib.reload(sc)

    layout = rp.ensure_data_layout()
    assert rp.is_standalone_mode() is True
    assert pathlib.Path(layout["runs"]) == (dsh_home / "data" / "runs").resolve()
    assert pathlib.Path(layout["livestreams"]) == (dsh_home / "data" / "livestreams").resolve()
    assert pathlib.Path(layout["assets"]) == (dsh_home / "data" / "assets").resolve()
    assert pathlib.Path(layout["secrets"]) == (dsh_home / "data" / "config" / "secrets").resolve()

    # Isolated secrets MUST NOT leak host ~/.config keys
    assert rp.read_provider_key("minimax") == ""
    assert rp.read_provider_key("runninghub") == ""

    # Profile paths resolve strictly inside DATA_DIR/assets and active python executable (zero personal paths)
    prof = cm.load_profile()
    assert str((dsh_home / "data" / "assets" / "broll").resolve()) == prof["paths"]["broll_dir"]
    assert str((dsh_home / "data" / "assets" / "avatar_bases").resolve()) == prof["paths"]["avatar_base_dir"]
    assert prof["paths"]["venv_main_python"] == sys.executable
    assert prof["paths"]["venv_audio_python"] == sys.executable
    for asset_k in ("broll_dir", "broll_index", "broll_usage", "avatar_base_dir", "cta_avatar"):
        assert str(dsh_home.resolve()) in prof["paths"][asset_k]
    assert all(str(dsh_home.resolve()) in p for p in prof["paths"]["bgm_pool"])

    # Voice override preserves red-line voice_modify=None while allowing custom voice_id
    v_ov = rp.get_voice_override_path()
    assert v_ov is not None
    v_ov.write_text(json.dumps({"voice_id": "client_custom_v1", "voice_modify": {"pitch": 5}}), encoding="utf-8")
    vp = cm.load_voice_preset(prof)
    assert vp["voice_id"] == "client_custom_v1"
    assert vp["voice_modify"] is None

    # Studio settings default export & transcript roots point strictly to separated data dir
    settings = sc.load_studio_settings()
    assert str((dsh_home / "data" / "livestreams").resolve()) in settings["transcript_roots"]
    assert not any("/Users/eason" in r for r in settings["transcript_roots"])


def test_asset_pack_export_import_rewrites_paths(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    # Create fake source assets
    src_home = tmp_path / "src_studio"
    src_assets = src_home / "data" / "assets"
    (src_assets / "avatar_bases").mkdir(parents=True)
    (src_assets / "broll" / "clips" / "videos_fresh").mkdir(parents=True)
    (src_assets / "render").mkdir(parents=True)

    (src_assets / "avatar_bases" / "base01_1028_clean.mp4").write_bytes(b"FAKE_AVATAR_MP4")
    (src_assets / "avatar_cta.jpg").write_bytes(b"FAKE_CTA_JPG")
    (src_assets / "render" / "bgm_soft.wav").write_bytes(b"FAKE_BGM_WAV")
    clip_src = src_assets / "broll" / "clips" / "videos_fresh" / "clip01.mp4"
    clip_src.write_bytes(b"FAKE_CLIP_MP4")
    (src_assets / "broll" / "index.json").write_text(
        json.dumps([{"id": "clip01", "file": str(clip_src), "type": "video", "prefer": True, "approved": True, "tags": ["校园"]}]),
        encoding="utf-8",
    )

    monkeypatch.setenv("DSH_HOME", str(src_home))
    import scripts.asset_pack as ap

    ap = importlib.reload(ap)
    pack_path = tmp_path / "pack.tar.gz"
    exp = ap.export_pack(pack_path, None, None)
    assert exp["ok"] is True
    assert exp["avatar_base_count"] == 1
    assert exp["broll_count"] == 1

    # Import into a brand-new customer DSH_HOME and verify paths rewrite cleanly to customer directory!
    dst_home = tmp_path / "customer_studio"
    monkeypatch.setenv("DSH_HOME", str(dst_home))
    imp = ap.import_pack(pack_path)
    assert imp["ok"] is True
    assert imp["merged_broll_entries"] == 1
    dst_idx = json.loads((dst_home / "data" / "assets" / "broll" / "index.json").read_text(encoding="utf-8"))
    assert len(dst_idx) == 1
    assert str(dst_home.resolve()) in dst_idx[0]["file"]
    assert pathlib.Path(dst_idx[0]["file"]).is_file()
    assert (dst_home / "data" / "assets" / "avatar_bases" / "base01_1028_clean.mp4").is_file()
    assert (dst_home / "data" / "assets" / "render" / "bgm_soft.wav").is_file()


def test_health_endpoint_and_upgrade_active_job_guard(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    dsh_home = tmp_path / "guard_studio"
    monkeypatch.setenv("DSH_HOME", str(dsh_home))
    monkeypatch.delenv("STUDIO_RUNS_ROOT", raising=False)
    monkeypatch.setenv("DSH_ISOLATED_SECRETS", "1")

    import studio.server as srv
    import deploy.update as upd

    srv = importlib.reload(srv)
    client = TestClient(srv.app)

    r_h = client.get("/api/video/health")
    assert r_h.status_code == 200
    hd = r_h.json()
    assert hd["ok"] is True
    assert hd["version"] == (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert hd["standalone_mode"] is True
    assert hd["active_production_jobs"] == 0

    # Verify update.py pre-upgrade backup archives config & run states cleanly
    (dsh_home / "data" / "config").mkdir(parents=True, exist_ok=True)
    (dsh_home / "data" / "config" / "studio_settings.json").write_text('{"export_dir":"~/Desktop"}', encoding="utf-8")
    bak = upd._backup_customer_metadata(dsh_home, "1.0.0", "1.0.1")
    assert bak.is_file()
    with tarfile.open(bak, "r:gz") as tf:
        names = tf.getnames()
        assert "config/studio_settings.json" in names


def test_resolve_run_dir_rescues_double_underscore_and_blocks_traversal(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    dsh_home = tmp_path / "rescue_studio"
    monkeypatch.setenv("DSH_HOME", str(dsh_home))
    monkeypatch.delenv("STUDIO_RUNS_ROOT", raising=False)
    monkeypatch.setenv("DSH_ISOLATED_SECRETS", "1")

    import studio.server as srv

    srv = importlib.reload(srv)
    # Simulate a legacy batch folder whose name contained '__' (e.g. from a livestream title ending in punctuation)
    bad_batch = dsh_home / "data" / "runs" / "live_保研直播_12月8日__1209_0015" / "topic_01"
    bad_batch.mkdir(parents=True, exist_ok=True)
    (bad_batch / "topic.json").write_text(
        json.dumps({"topic_id": "topic_01", "title_line1": "标题1", "title_line2": "标题2"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (bad_batch / "script.json").write_text(
        json.dumps(
            {
                "title_recommended": {"line1": "标题1", "line2": "标题2"},
                "tts_text_full": "这是一段已经写好的第一版测试口播稿。",
                "segments": [{"seg_id": "seg_01", "text": "这是一段已经写好的第一版测试口播稿。"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (bad_batch / "state.json").write_text(
        json.dumps({"review_status": "script_pending", "script_rev": 1, "is_archived": False}),
        encoding="utf-8",
    )

    client = TestClient(srv.app)
    r_list = client.get("/api/video/runs")
    assert r_list.status_code == 200
    runs = r_list.json()["runs"]
    assert len(runs) == 1
    rid = runs[0]["run_id"]
    assert "__" in rid

    # Must resolve and return full script detail instead of 404!
    r_det = client.get(f"/api/video/runs/{rid}")
    assert r_det.status_code == 200
    det = r_det.json()
    assert det["run_id"] == rid
    assert det["script"]["tts_text_full"] == "这是一段已经写好的第一版测试口播稿。"

    # Path traversal must still be blocked
    r_bad = client.get("/api/video/runs/..__etc")
    assert r_bad.status_code == 400

