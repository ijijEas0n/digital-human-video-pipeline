#!/usr/bin/env python3
"""Authorized Production Asset Pack Export & Customer Migration Tool.

Strictly packages ONLY authorized production assets:
  - avatar_bases/*.mp4 (digital human base videos)
  - avatar_cta.jpg (CTA avatar image)
  - broll/ (vetted real footage + university photos + index.json)
  - render/bgm_soft.wav (royalty-free soft ambient BGM)

NEVER packages personal test runs, historical transcripts, caches, or API secrets.
On customer import, rewrites broll/index.json absolute paths cleanly to customer's $DSH_DATA_DIR/assets/broll/
and preserves any existing custom customer B-roll entries.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import shutil
import sys
import tarfile
import tempfile
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.common import atomic_write_json, load_profile, utc_now_iso
from pipeline.v4.runtime_paths import ensure_data_layout, get_assets_root


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def export_pack(out_tar: pathlib.Path, avatar_bases_dir: pathlib.Path | None, cta_avatar: pathlib.Path | None) -> dict[str, Any]:
    profile = load_profile()
    broll_dir = pathlib.Path(profile["paths"]["broll_dir"]).resolve()
    broll_idx = pathlib.Path(profile["paths"]["broll_index"]).resolve()
    bgm_path = pathlib.Path(profile["paths"]["bgm_pool"][0]).resolve()
    ava_dir = (avatar_bases_dir or pathlib.Path(profile["paths"]["avatar_base_dir"])).expanduser().resolve()
    cta_path = (cta_avatar or pathlib.Path(profile["paths"]["cta_avatar"])).expanduser().resolve()

    if not broll_idx.is_file():
        raise SystemExit(f"[ERROR] 未找到 B-roll 索引: {broll_idx}")
    if not ava_dir.is_dir():
        raise SystemExit(f"[ERROR] 未找到数字人底片目录: {ava_dir}")

    out_tar = out_tar.expanduser().resolve()
    out_tar.parent.mkdir(parents=True, exist_ok=True)

    manifest_files: list[dict[str, Any]] = []
    portable_broll_items: list[dict[str, Any]] = []

    raw_items = json.loads(broll_idx.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="asset_export_") as td:
        tmp_dir = pathlib.Path(td)

        with tarfile.open(out_tar, "w:gz") as tf:
            # 1. Avatar base videos
            ava_mp4s = sorted(ava_dir.glob("*.mp4"))
            if not ava_mp4s:
                raise SystemExit(f"[ERROR] 底片目录中无 .mp4 文件: {ava_dir}")
            for mp4 in ava_mp4s:
                arc = f"avatar_bases/{mp4.name}"
                tf.add(mp4, arcname=arc)
                manifest_files.append({"path": arc, "size": mp4.stat().st_size, "sha256": _sha256(mp4)})

            # 2. CTA avatar
            if cta_path.is_file():
                arc = "avatar_cta.jpg"
                tf.add(cta_path, arcname=arc)
                manifest_files.append({"path": arc, "size": cta_path.stat().st_size, "sha256": _sha256(cta_path)})

            # 3. BGM
            if bgm_path.is_file():
                arc = f"render/{bgm_path.name}"
                tf.add(bgm_path, arcname=arc)
                manifest_files.append({"path": arc, "size": bgm_path.stat().st_size, "sha256": _sha256(bgm_path)})

            # 4. Vetted B-roll files (only approved & existing files; store relative paths inside portable index!)
            for it in raw_items:
                if not isinstance(it, dict) or not it.get("file"):
                    continue
                if not it.get("prefer", False):
                    continue
                fp = pathlib.Path(str(it["file"]))
                if not fp.is_file():
                    continue
                try:
                    rel_under_broll = fp.resolve().relative_to(broll_dir).as_posix()
                except Exception:
                    sub = "clips/videos_fresh" if it.get("type") == "video" else "images/photos"
                    rel_under_broll = f"{sub}/{fp.name}"
                arc = f"broll/{rel_under_broll}"
                tf.add(fp, arcname=arc)
                manifest_files.append({"path": arc, "size": fp.stat().st_size, "sha256": _sha256(fp)})
                item_copy = dict(it)
                item_copy["file"] = rel_under_broll  # Portable relative path!
                portable_broll_items.append(item_copy)

            idx_tmp = tmp_dir / "index.json"
            idx_tmp.write_text(json.dumps(portable_broll_items, ensure_ascii=False, indent=2), encoding="utf-8")
            tf.add(idx_tmp, arcname="broll/index.json")
            manifest_files.append({"path": "broll/index.json", "size": idx_tmp.stat().st_size, "sha256": _sha256(idx_tmp)})

            manifest = {
                "schema_version": "1.0",
                "created_at": utc_now_iso(),
                "avatar_base_count": len(ava_mp4s),
                "broll_count": len(portable_broll_items),
                "has_cta_avatar": cta_path.is_file(),
                "has_bgm": bgm_path.is_file(),
                "files": manifest_files,
            }
            man_tmp = tmp_dir / "manifest.json"
            man_tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            tf.add(man_tmp, arcname="manifest.json")

    pack_sha = _sha256(out_tar)
    sha_file = out_tar.with_suffix(out_tar.suffix + ".sha256")
    sha_file.write_text(f"{pack_sha}  {out_tar.name}\n", encoding="utf-8")
    summary = {
        "ok": True,
        "pack_path": str(out_tar),
        "size_mb": round(out_tar.stat().st_size / (1024 * 1024), 2),
        "sha256": pack_sha,
        "avatar_base_count": len(ava_mp4s),
        "broll_count": len(portable_broll_items),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def import_pack(pack_tar: pathlib.Path, overwrite: bool = False) -> dict[str, Any]:
    ensure_data_layout()
    assets_root = get_assets_root()
    broll_dir = assets_root / "broll"
    broll_idx = broll_dir / "index.json"

    pack_tar = pack_tar.expanduser().resolve()
    if not pack_tar.is_file():
        raise SystemExit(f"[ERROR] 找不到素材包文件: {pack_tar}")

    existing_items: list[dict[str, Any]] = []
    if broll_idx.is_file():
        try:
            existing_items = json.loads(broll_idx.read_text(encoding="utf-8"))
        except Exception:
            existing_items = []
    existing_by_id = {str(x.get("id")): x for x in existing_items if isinstance(x, dict) and x.get("id")}

    with tempfile.TemporaryDirectory(prefix="asset_import_") as td:
        tmp_dir = pathlib.Path(td)
        with tarfile.open(pack_tar, "r:*") as tf:
            for member in tf.getmembers():
                if member.name.startswith("/") or ".." in pathlib.Path(member.name).parts:
                    raise RuntimeError(f"不安全的归档路径: {member.name}")
                if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise RuntimeError(f"拒绝解压特殊链接或设备成员: {member.name}")
                if not (member.isfile() or member.isdir()):
                    raise RuntimeError(f"不支持的归档成员类型: {member.name}")
            tf.extractall(tmp_dir)

        man_path = tmp_dir / "manifest.json"
        if man_path.is_file():
            manifest = json.loads(man_path.read_text(encoding="utf-8"))
            for finfo in manifest.get("files") or []:
                fpath = tmp_dir / finfo["path"]
                if not fpath.is_file():
                    raise RuntimeError(f"素材包缺少文件: {finfo['path']}")
                if finfo.get("sha256") and _sha256(fpath) != finfo["sha256"]:
                    raise RuntimeError(f"素材包文件校验失败 (SHA256 不匹配): {finfo['path']}")

        copied_files = 0
        for rel_root in ("avatar_bases", "render", "broll"):
            src_sub = tmp_dir / rel_root
            if not src_sub.is_dir():
                continue
            for src_f in src_sub.rglob("*"):
                if not src_f.is_file():
                    continue
                if rel_root == "broll" and src_f.name == "index.json":
                    continue
                rel = src_f.relative_to(tmp_dir)
                dst_f = assets_root / rel
                dst_f.parent.mkdir(parents=True, exist_ok=True)
                if overwrite or not dst_f.is_file():
                    shutil.copy2(src_f, dst_f)
                    copied_files += 1

        cta_src = tmp_dir / "avatar_cta.jpg"
        if cta_src.is_file():
            cta_dst = assets_root / "avatar_cta.jpg"
            if overwrite or not cta_dst.is_file():
                shutil.copy2(cta_src, cta_dst)
                copied_files += 1

        # Merge portable broll/index.json into customer's broll/index.json with customer's local absolute paths
        pack_idx = tmp_dir / "broll" / "index.json"
        merged_count = 0
        if pack_idx.is_file():
            pack_items = json.loads(pack_idx.read_text(encoding="utf-8"))
            for it in pack_items:
                if not isinstance(it, dict) or not it.get("id"):
                    continue
                rel_file = str(it.get("file") or "").lstrip("/")
                abs_file = (broll_dir / rel_file).resolve()
                if not abs_file.is_file():
                    continue
                it["file"] = str(abs_file)
                it["prefer"] = True
                it["approved"] = True
                if it["id"] not in existing_by_id or overwrite:
                    existing_by_id[it["id"]] = it
                    merged_count += 1

            atomic_write_json(broll_idx, list(existing_by_id.values()))

    summary = {
        "ok": True,
        "assets_root": str(assets_root),
        "copied_files": copied_files,
        "merged_broll_entries": merged_count,
        "total_broll_entries": len(existing_by_id),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Export or import authorized Digital Human Studio asset pack")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export", help="Export authorized production assets into a portable .tar.gz pack")
    p_exp.add_argument("--out", required=True, help="Output .tar.gz path")
    p_exp.add_argument("--avatar-bases-dir", default=None, help="Override digital human base videos directory")
    p_exp.add_argument("--cta-avatar", default=None, help="Override CTA avatar image path")

    p_imp = sub.add_parser("import", help="Import an asset pack into customer's DATA_DIR/assets")
    p_imp.add_argument("--pack", required=True, help="Input asset pack .tar.gz path")
    p_imp.add_argument("--overwrite", action="store_true", help="Overwrite existing files with same names")

    args = ap.parse_args()
    if args.cmd == "export":
        export_pack(
            pathlib.Path(args.out),
            pathlib.Path(args.avatar_bases_dir) if args.avatar_bases_dir else None,
            pathlib.Path(args.cta_avatar) if args.cta_avatar else None,
        )
    elif args.cmd == "import":
        import_pack(pathlib.Path(args.pack), overwrite=args.overwrite)


if __name__ == "__main__":
    main()
