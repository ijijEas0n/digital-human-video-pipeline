#!/usr/bin/env python3
"""Batch fetch royalty-free vertical/HD B-roll from Pexels and pass through vision-ingest QC into broll library."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import tempfile
import urllib.parse
import urllib.request
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.broll_manager import ingest_asset, vision_ingest_asset
from pipeline.v4.common import clear_proxy_env, load_profile

DEFAULT_QUERIES: list[tuple[str, list[str]]] = [
    ("university campus architecture", ["校园", "教学楼", "高校", "大学"]),
    ("library books desk study", ["图书馆", "学习", "自习", "书桌"]),
    ("science laboratory microscope hands", ["科研", "实验室", "实验", "论文"]),
    ("coding laptop screen night", ["代码", "编程", "算法", "计算机"]),
    ("microchip circuit board electronics", ["芯片", "电子", "硬件", "工科"]),
    ("robotic arm manufacturing engineering", ["工科", "机械", "自动化", "工程"]),
    ("modern city subway skyline dusk", ["城市", "地铁", "通勤", "大城市"]),
    ("resume notebook desk writing", ["简历", "面试", "复试", "备考"]),
]


def _pexels_get(url: str, api_key: str) -> dict[str, Any]:
    clear_proxy_env()
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": api_key,
            "User-Agent": "DigitalHumanStudio/1.1",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _download_file(url: str, dst: pathlib.Path) -> pathlib.Path:
    clear_proxy_env()
    req = urllib.request.Request(url, headers={"User-Agent": "DigitalHumanStudio/1.1"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        dst.write_bytes(resp.read())
    return dst


def fetch_pexels_batch(
    api_key: str,
    profile: dict[str, Any],
    kind: str = "videos",
    queries: list[tuple[str, list[str]]] | None = None,
    per_query: int = 3,
    use_vision_qc: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    q_list = queries or DEFAULT_QUERIES
    ingested: list[dict[str, Any]] = []
    rejected = 0
    total_cost = 0.0

    with tempfile.TemporaryDirectory(prefix="dsh_pexels_") as td:
        tmp_dir = pathlib.Path(td)
        for q_en, fallback_tags in q_list:
            q_enc = urllib.parse.quote(q_en)
            if kind == "videos":
                url = f"https://api.pexels.com/videos/search?query={q_enc}&orientation=portrait&per_page={per_query}"
                data = _pexels_get(url, api_key)
                items = data.get("videos") or []
            else:
                url = f"https://api.pexels.com/v1/search?query={q_enc}&orientation=portrait&per_page={per_query}"
                data = _pexels_get(url, api_key)
                items = data.get("photos") or []

            print(f"[pexels:{kind}] '{q_en}' -> {len(items)} candidates", flush=True)
            for idx, item in enumerate(items, start=1):
                if kind == "videos":
                    files = sorted(
                        [f for f in (item.get("video_files") or []) if f.get("file_type") == "video/mp4" and int(f.get("height") or 0) >= 720],
                        key=lambda f: abs(int(f.get("width") or 0) - 1080),
                    )
                    if not files:
                        continue
                    dl_url = files[0]["link"]
                    dst = tmp_dir / f"pexels_vid_{item['id']}_{idx}.mp4"
                else:
                    dl_url = (item.get("src") or {}).get("large2x") or (item.get("src") or {}).get("original")
                    if not dl_url:
                        continue
                    dst = tmp_dir / f"pexels_img_{item['id']}_{idx}.jpg"

                if dry_run and not use_vision_qc:
                    print(f"  [dry-run] would download {dl_url}", flush=True)
                    continue

                _download_file(dl_url, dst)
                if use_vision_qc:
                    res = vision_ingest_asset(dst, profile, dry_run=dry_run, source_name=f"Pexels#{item['id']}")
                    total_cost += float(res.get("est_cny") or 0.0)
                    if res.get("ingested") and res.get("entry"):
                        ingested.append(res["entry"])
                    elif not res.get("approved"):
                        rejected += 1
                else:
                    entry = ingest_asset(
                        dst,
                        profile,
                        tags=fallback_tags,
                        description=f"Pexels 免版权实拍 ({q_en})",
                        approve=True,
                        source_name=f"Pexels#{item['id']}",
                    )
                    ingested.append(entry)

    return {
        "ingested_count": len(ingested),
        "rejected_count": rejected,
        "est_vision_qc_cny": round(total_cost, 4),
        "asset_ids": [e["id"] for e in ingested],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Batch expand B-roll pool from Pexels with automatic Vision QC")
    ap.add_argument("--api-key", default=None, help="Pexels API key (or set PEXELS_API_KEY env var)")
    ap.add_argument("--kind", choices=["videos", "photos"], default="videos")
    ap.add_argument("--per-query", type=int, default=3, help="Candidates per topic query")
    ap.add_argument("--query", default=None, help="Optional single custom English search query")
    ap.add_argument("--tags", default="通用,实拍", help="Fallback Chinese tags for custom query")
    ap.add_argument("--skip-vision-qc", action="store_true", help="Skip DeepSeek vision QC (not recommended)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--profile", default=None)
    args = ap.parse_args()

    api_key = (args.api_key or os.environ.get("PEXELS_API_KEY") or "").strip()
    if not api_key:
        raise SystemExit("请提供 Pexels 免费 API Key（--api-key 或环境变量 PEXELS_API_KEY）")

    profile = load_profile(args.profile)
    custom_q = [(args.query, [t.strip() for t in args.tags.replace("，", ",").split(",") if t.strip()])] if args.query else None
    summary = fetch_pexels_batch(
        api_key=api_key,
        profile=profile,
        kind=args.kind,
        queries=custom_q,
        per_query=args.per_query,
        use_vision_qc=not args.skip_vision_qc,
        dry_run=args.dry_run,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
