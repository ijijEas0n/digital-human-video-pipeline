#!/usr/bin/env python3
"""Batch v4 orchestrator with Two-Phase Audio Gate, idempotent resume, budget cap, and batch_review.html."""
from __future__ import annotations

import argparse
import json
import pathlib

from .broll_manager import merge_vetted_fresh_into_index, run_broll_step
from .common import init_or_load_state, load_profile
from .review_builder import build_batch_review
from .step_audio import run_audio_step
from .step_lipsync import build_rotated_avatar_base, run_lipsync_step
from .step_render import run_render_step


def _batch_spent_cny(run_dirs: list[pathlib.Path]) -> float:
    total = 0.0
    for rd in run_dirs:
        sp = rd / "state.json"
        if sp.is_file():
            st = json.loads(sp.read_text(encoding="utf-8"))
            total += float((st.get("cost_cny") or {}).get("total", 0.0))
    return round(total, 4)


def main() -> None:
    ap = argparse.ArgumentParser(description="Run v4 batch production pipeline")
    ap.add_argument("--batch-dir", required=True, help="Directory containing topic_*/script.json subfolders")
    ap.add_argument(
        "--phase",
        default="phase-a",
        choices=["phase-a", "phase-b", "preview", "full"],
        help="phase-a: audio+broll+review; phase-b: lipsync+render+review; preview: local no-lipsync; full: end-to-end",
    )
    ap.add_argument("--profile", default=None)
    ap.add_argument("--max-budget-cny", type=float, default=20.0, help="Stop before exceeding this cumulative batch budget")
    ap.add_argument("--export-dir", default=None, help="Optional folder to collect finished MP4s")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    batch_dir = pathlib.Path(args.batch_dir).resolve()
    profile = load_profile(args.profile)
    export_dir = pathlib.Path(args.export_dir).expanduser().resolve() if args.export_dir else None

    # Ensure vetted fresh clips are merged into broll/index.json
    merge_vetted_fresh_into_index(profile)

    run_dirs = sorted(d for d in batch_dir.iterdir() if d.is_dir() and (d / "script.json").is_file())
    if not run_dirs:
        raise FileNotFoundError(f"No topic folders with script.json found in {batch_dir}")

    print(f"[batch] {batch_dir.name}: {len(run_dirs)} videos | phase={args.phase} | budget_cap=¥{args.max_budget_cny}", flush=True)

    for idx, rd in enumerate(run_dirs):
        init_or_load_state(rd, topic_id=rd.name, profile_id=profile["account_id"])
        spent = _batch_spent_cny(run_dirs)
        if not args.dry_run and spent >= args.max_budget_cny:
            print(f"[batch STOP] Budget cap reached: ¥{spent:.2f} >= ¥{args.max_budget_cny:.2f}", flush=True)
            break

        print(f"\n========== [{idx+1}/{len(run_dirs)}] {rd.name} (spent ¥{spent:.2f}) ==========", flush=True)
        if args.phase in ("phase-a", "preview", "full"):
            run_audio_step(rd, profile, force=args.force, dry_run=args.dry_run)
            run_broll_step(rd, profile, commit_usage=not args.dry_run, force=args.force)

        if args.phase == "preview" and not args.dry_run:
            build_rotated_avatar_base(rd, profile, rotation_idx=idx, force=args.force)
            run_render_step(rd, profile, preview_no_lipsync=True, export_dir=export_dir, force=args.force)

        if args.phase in ("phase-b", "full"):
            if not (rd / "broll_plan.json").is_file():
                run_broll_step(rd, profile, commit_usage=not args.dry_run, force=args.force)
            run_lipsync_step(rd, profile, rotation_idx=idx, force=args.force, dry_run=args.dry_run)
            if not args.dry_run:
                run_render_step(rd, profile, export_dir=export_dir, force=args.force)

    if not args.dry_run:
        review_html = build_batch_review(batch_dir)
        print(f"\n[batch COMPLETE] Spent ¥{_batch_spent_cny(run_dirs):.2f} | Review: {review_html}", flush=True)


if __name__ == "__main__":
    main()
