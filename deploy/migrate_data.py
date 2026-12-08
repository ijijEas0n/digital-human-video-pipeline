#!/usr/bin/env python3
"""Idempotent customer data directory & config migration hook (NEVER overwrites or deletes customer data)."""
from __future__ import annotations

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
    get_data_dir,
    get_default_export_dir,
    get_livestreams_root,
    get_settings_path,
    is_standalone_mode,
)


def migrate_customer_data() -> dict[str, Any]:
    """Ensure customer data directories, settings schema, and broll index paths are healthy and portable."""
    layout = ensure_data_layout()
    actions: list[str] = []

    settings_path = get_settings_path()
    repo_default_path = REPO_ROOT / "configs" / "studio_settings.json"
    repo_defaults = (
        json.loads(repo_default_path.read_text(encoding="utf-8"))
        if repo_default_path.is_file()
        else {}
    )

    if not settings_path.is_file():
        initial = dict(repo_defaults)
        initial["transcript_roots"] = [str(get_livestreams_root())]
        initial["export_dir"] = str(get_default_export_dir())
        initial["schema_version"] = "1.0"
        initial["migrated_at"] = utc_now_iso()
        initial["migrated_by_version"] = get_app_version()
        atomic_write_json(settings_path, initial)
        actions.append(f"initialized {settings_path}")
    else:
        # Non-destructive merge: only backfill missing top-level keys from repo_defaults
        cur = json.loads(settings_path.read_text(encoding="utf-8"))
        changed = False
        for k, v in repo_defaults.items():
            if k not in cur:
                cur[k] = v
                changed = True
        # Ensure current livestreams root is present in transcript_roots without deleting user custom roots
        roots = [str(p).strip() for p in (cur.get("transcript_roots") or []) if str(p).strip()]
        # Strip any non-existent path belonging to another macOS home directory (e.g. copied from another machine)
        cur_home = str(Path.home())
        cleaned_roots = [
            r for r in roots
            if not (r.startswith("/Users/") and not r.startswith(cur_home + "/") and not Path(r).exists())
        ]
        live_root = str(get_livestreams_root())
        if live_root not in cleaned_roots:
            cleaned_roots.insert(0, live_root)
        if cleaned_roots != roots:
            cur["transcript_roots"] = cleaned_roots
            changed = True
        if changed:
            cur["migrated_at"] = utc_now_iso()
            cur["migrated_by_version"] = get_app_version()
            atomic_write_json(settings_path, cur)
            actions.append(f"updated schema keys in {settings_path}")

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
                fp = pathlib.Path(str(it["file"]))
                if fp.is_file():
                    continue
                # Try matching relative path after "/broll/"
                s = str(it["file"])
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

    # Record migration state marker in data/config/
    data_dir = get_data_dir()
    if data_dir is not None:
        state_file = data_dir / "config" / "data_state.json"
        doc = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
        doc["last_app_version"] = get_app_version()
        doc["last_migrated_at"] = utc_now_iso()
        doc["standalone_mode"] = is_standalone_mode()
        atomic_write_json(state_file, doc)

    return {"ok": True, "version": get_app_version(), "layout": layout, "actions": actions}


def main() -> None:
    res = migrate_customer_data()
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
