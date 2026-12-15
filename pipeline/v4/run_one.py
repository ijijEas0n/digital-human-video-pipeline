#!/usr/bin/env python3
"""Unified single-video v4 CLI runner (supports step-by-step workbench calls, Phase A/B, and single-para patch)."""
from __future__ import annotations

import argparse
import json
import pathlib

from .broll_manager import run_broll_step
from .common import init_or_load_state, load_profile
from .script_structure import resolve_script_structure
from .step_audio import run_audio_step
from .step_lipsync import build_preview_avatar_manifest, run_lipsync_step
from .step_render import run_render_step


def main() -> None:
    ap = argparse.ArgumentParser(description="Run v4 single-video pipeline")
    ap.add_argument("--run-dir", required=True, help="Run directory containing script.json")
    ap.add_argument(
        "--step",
        default="all",
        choices=["audio", "broll", "lipsync", "render", "phase-a", "phase-b", "preview", "all"],
        help="Which stage to execute",
    )
    ap.add_argument("--profile", default=None)
    ap.add_argument("--rotation-idx", type=int, default=None, help="Force avatar base rotation index")
    ap.add_argument("--patch-para", type=int, default=None, help="Re-roll paragraph 1..5 & patch only its anchor lipsync (~¥0.22)")
    ap.add_argument("--export-dir", default=None, help="Optional folder to copy final MP4 into")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    run_dir = pathlib.Path(args.run_dir).resolve()
    profile = load_profile(args.profile)
    init_or_load_state(run_dir, topic_id=run_dir.name, profile_id=profile["account_id"])
    export_dir = pathlib.Path(args.export_dir).expanduser().resolve() if args.export_dir else None

    # Special fast patch mode: re-roll 1 paragraph, keep downstream frame-locked, re-sync only its anchor(s), re-render!
    if args.patch_para is not None:
        para_idx = args.patch_para
        script = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
        st = resolve_script_structure(script, profile)
        n_paras = len(st["paragraphs"])
        if not (1 <= para_idx <= n_paras):
            raise ValueError(f"--patch-para must be 1..{n_paras}")
        target_segs = list(st["para_to_anchors"].get(para_idx) or [])
        print(f"[patch-para] Re-rolling para_{para_idx:02d} & patching anchors {target_segs}...", flush=True)
        run_audio_step(run_dir, profile, reroll_para=para_idx, lock_downstream=True, dry_run=args.dry_run)
        if target_segs:
            run_lipsync_step(run_dir, profile, patch_segs=target_segs, dry_run=args.dry_run)
        if not args.dry_run:
            run_render_step(run_dir, profile, export_dir=export_dir, force=True)
        return

    step = args.step
    if step in ("audio", "phase-a", "preview", "all"):
        run_audio_step(run_dir, profile, force=args.force, dry_run=args.dry_run)
    if step in ("broll", "phase-a", "phase-b", "preview", "all"):
        run_broll_step(run_dir, profile, commit_usage=not args.dry_run, force=args.force)
    if step == "preview":
        if not args.dry_run:
            build_preview_avatar_manifest(run_dir, profile, rotation_idx=args.rotation_idx, force=args.force)
            run_render_step(run_dir, profile, preview_no_lipsync=True, export_dir=export_dir, force=True)
        return
    if step in ("lipsync", "phase-b", "all"):
        run_lipsync_step(run_dir, profile, rotation_idx=args.rotation_idx, force=args.force, dry_run=args.dry_run)
    if step in ("render", "phase-b", "all"):
        if not args.dry_run:
            run_render_step(run_dir, profile, export_dir=export_dir, force=args.force)


if __name__ == "__main__":
    main()
