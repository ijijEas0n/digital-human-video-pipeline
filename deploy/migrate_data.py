#!/usr/bin/env python3
"""Idempotent customer data directory & config migration hook (NEVER overwrites or deletes customer data).

V1.1 guarantees:
1. Deep recursive backfill of newly added nested settings keys (never overwrites customer overrides).
2. Preserves legacy RunningHub lipsync routing for existing v1.0.x customers (never silently switches to WaveSpeedAI).
3. Rescues customer-saved gold script examples from legacy read-only app releases into $DSH_DATA_DIR/config/script_examples.json.
4. Hardens data/backups/ (0700) and any pre-existing pre_upgrade_*.tar.gz archives (0600).
5. Refreshes app/install_manifest.json and ~/.config/digital-human-studio/installs.json registry.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import pathlib
import sys
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.common import atomic_write_json, utc_now_iso
from pipeline.v4.runtime_paths import (
    ensure_data_layout,
    get_app_version,
    get_assets_root,
    get_backups_dir,
    get_data_dir,
    get_default_export_dir,
    get_dsh_home,
    get_livestreams_root,
    get_profile_override_path,
    get_provider_secret_write_path,
    get_repo_script_examples_path,
    get_runs_root,
    get_script_examples_path,
    get_settings_path,
    is_standalone_mode,
    register_installation,
)


def _parse_ver(v: str) -> tuple[int, ...]:
    clean = str(v or "0.0.0").strip().lstrip("v").split("-", 1)[0]
    out = []
    for p in clean.split("."):
        try:
            out.append(int(p))
        except ValueError:
            out.append(0)
    return tuple(out or [0])


def _backfill_missing_nested(cur: dict[str, Any], defaults: dict[str, Any]) -> bool:
    """Recursively add missing keys from defaults into cur without overwriting any existing customer value."""
    changed = False
    for k, dv in defaults.items():
        if k not in cur:
            cur[k] = copy.deepcopy(dv)
            changed = True
        elif isinstance(cur[k], dict) and isinstance(dv, dict):
            if _backfill_missing_nested(cur[k], dv):
                changed = True
    return changed


def _has_local_secret(provider_id: str) -> bool:
    """Check if customer has a non-empty local standalone secret file for provider_id."""
    p = get_provider_secret_write_path(provider_id)
    if not p.is_file():
        return False
    try:
        for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            ln = raw.strip()
            if not ln or ln.startswith("#"):
                continue
            if "=" in ln and ln.split("=", 1)[1].strip().strip("\"'"):
                return True
    except Exception:
        pass
    return False


def _rescue_legacy_gold_examples(actions: list[str]) -> None:
    """Rescue customer-approved gold examples previously written to read-only app/releases/*/configs/script_examples.json."""
    if not is_standalone_mode():
        return
    dst = get_script_examples_path()
    repo_default_p = get_repo_script_examples_path()
    default_ids: set[str] = set()
    base_examples: list[dict[str, Any]] = []
    if repo_default_p.is_file():
        try:
            rd = json.loads(repo_default_p.read_text(encoding="utf-8"))
            base_examples = [x for x in (rd.get("examples") or []) if isinstance(x, dict)]
            default_ids = {
                str(x.get("example_id") or x.get("id") or "").strip()
                for x in base_examples
                if str(x.get("example_id") or x.get("id") or "").strip()
            }
        except Exception:
            pass

    existing_doc: dict[str, Any] = {}
    existing_custom: dict[str, dict[str, Any]] = {}
    if dst.is_file():
        try:
            existing_doc = json.loads(dst.read_text(encoding="utf-8"))
            for ex in (existing_doc.get("examples") or []):
                if isinstance(ex, dict):
                    eid = str(ex.get("example_id") or ex.get("id") or "").strip()
                    if eid:
                        existing_custom[eid] = ex
        except Exception:
            existing_doc = {}

    dsh_home = get_dsh_home()
    scan_files: list[pathlib.Path] = []
    if dsh_home is not None:
        for rel in (
            dsh_home / "app" / "previous" / "configs" / "script_examples.json",
            dsh_home / "app" / "current" / "configs" / "script_examples.json",
        ):
            if rel.is_file():
                scan_files.append(rel)
        rel_dir = dsh_home / "app" / "releases"
        if rel_dir.is_dir():
            for p in sorted(rel_dir.glob("*/configs/script_examples.json")):
                if p.is_file() and p not in scan_files:
                    scan_files.append(p)

    rescued = 0
    for sf in scan_files:
        try:
            doc = json.loads(sf.read_text(encoding="utf-8"))
            for ex in (doc.get("examples") or []):
                if not isinstance(ex, dict):
                    continue
                eid = str(ex.get("example_id") or ex.get("id") or "").strip()
                if not eid:
                    continue
                is_customer_gold = (ex.get("status") == "approved_studio") or (eid not in default_ids)
                if is_customer_gold and eid not in existing_custom:
                    ex_copy = dict(ex)
                    ex_copy.setdefault("example_id", eid)
                    existing_custom[eid] = ex_copy
                    rescued += 1
        except Exception:
            continue

    if rescued > 0 or (existing_custom and not dst.is_file()):
        merged_by_id: dict[str, dict[str, Any]] = {}
        for ex in base_examples:
            eid = str(ex.get("example_id") or ex.get("id") or "").strip()
            if eid:
                merged_by_id[eid] = ex
        for eid, ex in existing_custom.items():
            merged_by_id[eid] = ex
        out_doc = dict(existing_doc) if existing_doc else {"schema_version": "v4.0"}
        out_doc["examples"] = list(merged_by_id.values())
        out_doc["migrated_at"] = utc_now_iso()
        atomic_write_json(dst, out_doc)
        if rescued > 0:
            actions.append(f"rescued {rescued} customer gold script example(s) into {dst}")


def _preserve_legacy_lipsync_provider(
    prev_app_ver: str,
    had_existing_settings: bool,
    actions: list[str],
) -> None:
    """NEVER silently switch an existing RunningHub customer to WaveSpeedAI during upgrade."""
    prof_ov = get_profile_override_path()
    if prof_ov is None:
        return
    cur_ov: dict[str, Any] = {}
    if prof_ov.is_file():
        try:
            cur_ov = json.loads(prof_ov.read_text(encoding="utf-8"))
            if not isinstance(cur_ov, dict):
                cur_ov = {}
        except Exception:
            cur_ov = {}

    if str(cur_ov.get("lipsync_provider") or "").strip().lower() in ("runninghub", "wavespeed"):
        return  # Customer already has an explicit choice; preserve untouched

    has_rh = _has_local_secret("runninghub")
    has_ws = _has_local_secret("wavespeed")
    has_runs = False
    runs_root = get_runs_root()
    if runs_root.is_dir():
        try:
            has_runs = any(runs_root.rglob("state.json"))
        except Exception:
            has_runs = False

    is_legacy_v10 = bool(prev_app_ver and _parse_ver(prev_app_ver) < (1, 1, 0))
    # Preserve RunningHub if:
    # - Customer has RunningHub key and no WaveSpeed key; OR
    # - Customer is upgrading from v1.0.x and has RunningHub key (even if they also added WaveSpeed); OR
    # - Customer is upgrading from v1.0.x with existing settings/runs and has not configured WaveSpeed yet.
    if (has_rh and not has_ws) or (is_legacy_v10 and has_rh) or (is_legacy_v10 and (had_existing_settings or has_runs) and not has_ws):
        cur_ov["lipsync_provider"] = "runninghub"
        cur_ov["lipsync_provider_source"] = "migrated_v1_0_runninghub"
        cur_ov["lipsync_migrated_at"] = utc_now_iso()
        atomic_write_json(prof_ov, cur_ov)
        actions.append(f"preserved legacy lipsync_provider='runninghub' in {prof_ov}")


def _harden_backups_permissions(actions: list[str]) -> None:
    bdir = get_backups_dir()
    if not bdir.is_dir():
        return
    try:
        os.chmod(bdir, 0o700)
    except Exception:
        pass
    hardened = 0
    for f in bdir.glob("*.tar.gz"):
        try:
            mode = f.stat().st_mode & 0o777
            if mode != 0o600:
                os.chmod(f, 0o600)
                hardened += 1
        except Exception:
            pass
    if hardened > 0:
        actions.append(f"hardened {hardened} backup archive(s) to 0600 in {bdir}")


def _sync_install_manifest_and_registry(actions: list[str]) -> None:
    dsh_home = get_dsh_home()
    if dsh_home is None:
        return
    app_ver = get_app_version()
    tag = f"v{app_ver.lstrip('v')}"
    manifest_p = dsh_home / "app" / "install_manifest.json"
    if (dsh_home / "app").is_dir():
        doc: dict[str, Any] = {}
        if manifest_p.is_file():
            try:
                doc = json.loads(manifest_p.read_text(encoding="utf-8"))
            except Exception:
                doc = {}
        old_v = str(doc.get("version") or "")
        if old_v != app_ver or not manifest_p.is_file():
            if old_v and old_v != app_ver:
                doc["previous_version"] = old_v
            doc["version"] = app_ver
            doc["release_tag"] = tag
            doc.setdefault("repo", "ijijEas0n/digital-human-video-pipeline")
            doc["dsh_home"] = str(dsh_home)
            doc["data_dir"] = str(dsh_home / "data")
            doc["runtime_dir"] = str(dsh_home / "app" / "runtime")
            doc["updated_at"] = utc_now_iso()
            doc.setdefault("installed_at", doc["updated_at"])
            atomic_write_json(manifest_p, doc)
            actions.append(f"updated {manifest_p} -> {tag}")
    register_installation(dsh_home, app_ver, tag)


def migrate_customer_data() -> dict[str, Any]:
    """Ensure customer data directories, settings schema, lipsync routing, gold examples, and broll paths are healthy."""
    layout = ensure_data_layout()
    actions: list[str] = []

    data_dir = get_data_dir()
    state_file = (data_dir / "config" / "data_state.json") if data_dir is not None else None
    prev_state: dict[str, Any] = {}
    if state_file and state_file.is_file():
        try:
            prev_state = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            prev_state = {}
    prev_app_ver = str(prev_state.get("last_app_version") or "")

    settings_path = get_settings_path()
    had_existing_settings = settings_path.is_file()
    repo_default_path = REPO_ROOT / "configs" / "studio_settings.json"
    repo_defaults = (
        json.loads(repo_default_path.read_text(encoding="utf-8"))
        if repo_default_path.is_file()
        else {}
    )

    if not had_existing_settings:
        initial = copy.deepcopy(repo_defaults)
        initial["transcript_roots"] = [str(get_livestreams_root())]
        initial["export_dir"] = str(get_default_export_dir())
        initial["schema_version"] = "1.1"
        initial["migrated_at"] = utc_now_iso()
        initial["migrated_by_version"] = get_app_version()
        atomic_write_json(settings_path, initial)
        actions.append(f"initialized {settings_path}")
    else:
        cur = json.loads(settings_path.read_text(encoding="utf-8"))
        changed = _backfill_missing_nested(cur, repo_defaults)

        # Ensure current livestreams root is present in transcript_roots without deleting user custom roots
        roots = [str(p).strip() for p in (cur.get("transcript_roots") or []) if str(p).strip()]
        cur_home = str(pathlib.Path.home())
        cleaned_roots = [
            r for r in roots
            if not (r.startswith("/Users/") and not r.startswith(cur_home + "/") and not pathlib.Path(r).exists())
        ]
        live_root = str(get_livestreams_root())
        if live_root not in cleaned_roots:
            cleaned_roots.insert(0, live_root)
        if cleaned_roots != roots:
            cur["transcript_roots"] = cleaned_roots
            changed = True
        if str(cur.get("schema_version") or "") != "1.1":
            cur["schema_version"] = "1.1"
            changed = True
        if changed:
            cur["migrated_at"] = utc_now_iso()
            cur["migrated_by_version"] = get_app_version()
            atomic_write_json(settings_path, cur)
            actions.append(f"deep-merged schema keys in {settings_path}")

    # Preserve legacy RunningHub routing for existing v1.0.x customers
    _preserve_legacy_lipsync_provider(prev_app_ver, had_existing_settings, actions)

    # Rescue customer gold examples from previous read-only release directories
    _rescue_legacy_gold_examples(actions)

    # Rewrite any stale broll/index.json absolute paths if data directory was relocated
    assets_root = get_assets_root()
    broll_dir = assets_root / "broll"
    broll_idx = broll_dir / "index.json"
    if broll_idx.is_file():
        try:
            items = json.loads(broll_idx.read_text(encoding="utf-8"))
            fixed_paths = 0
            for it in items:
                if not isinstance(it, dict) or not it.get("file"):
                    continue
                s = str(it["file"])
                fp = pathlib.Path(s)
                if not fp.is_absolute():
                    cand_rel = (broll_dir / fp).resolve()
                    if cand_rel.is_file():
                        it["file"] = str(cand_rel)
                        fixed_paths += 1
                    continue
                if fp.is_file():
                    continue
                if "/broll/" in s:
                    rel = s.split("/broll/", 1)[1].lstrip("/")
                    cand = (broll_dir / rel).resolve()
                    if cand.is_file():
                        it["file"] = str(cand)
                        fixed_paths += 1
            if fixed_paths > 0:
                atomic_write_json(broll_idx, items)
                actions.append(f"relocated {fixed_paths} broll asset paths in {broll_idx}")
        except Exception as e:
            actions.append(f"warn: skipped broll path check ({e})")

    # Harden legacy backup archive permissions to 0600 (backups/ dir to 0700)
    _harden_backups_permissions(actions)

    # Sync install_manifest.json & local install registry (even if triggered from legacy v1.0.1 updater)
    _sync_install_manifest_and_registry(actions)

    # Record migration state marker in data/config/
    if state_file is not None:
        doc = dict(prev_state)
        if prev_app_ver and prev_app_ver != get_app_version():
            doc["previous_app_version"] = prev_app_ver
        doc["last_app_version"] = get_app_version()
        doc["last_migrated_at"] = utc_now_iso()
        doc["standalone_mode"] = is_standalone_mode()
        doc["schema_version"] = "1.1"
        atomic_write_json(state_file, doc)

    return {"ok": True, "version": get_app_version(), "layout": layout, "actions": actions}


def main() -> None:
    res = migrate_customer_data()
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
