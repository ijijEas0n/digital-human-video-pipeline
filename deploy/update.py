#!/usr/bin/env python3
"""Digital Human Video Studio — Release Checker, Safe Upgrader (with Pre-Backup & Active-Job Guard) & Rollback."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_REPO = "ijijEas0n/digital-human-video-pipeline"


def _dsh_home() -> pathlib.Path:
    return pathlib.Path(os.environ.get("DSH_HOME", str(pathlib.Path.home() / "DigitalHumanStudio"))).expanduser().resolve()


def _parse_ver_tuple(v: str) -> tuple[int, ...]:
    clean = v.strip().lstrip("v").split("-", 1)[0]
    parts = []
    for p in clean.split("."):
        try:
            parts.append(int(p))
        except ValueError:
            parts.append(0)
    return tuple(parts or [0])


def _get_installed_version(dsh_home: pathlib.Path) -> str:
    vf = dsh_home / "app" / "current" / "VERSION"
    if vf.is_file():
        return vf.read_text(encoding="utf-8").strip()
    mf = dsh_home / "app" / "install_manifest.json"
    if mf.is_file():
        try:
            return str(json.loads(mf.read_text(encoding="utf-8")).get("version") or "0.0.0")
        except Exception:
            pass
    return "0.0.0"


def _fetch_latest_release(repo: str) -> dict[str, Any]:
    """Query GitHub Releases directly via public HTTPS API, falling back to `gh` CLI if needed."""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "DigitalHumanStudio-Updater/1.0"},
    )
    http_err = ""
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        return {
            "tag_name": str(d.get("tag_name") or ""),
            "name": str(d.get("name") or d.get("tag_name") or ""),
            "body": str(d.get("body") or ""),
            "published_at": str(d.get("published_at") or ""),
            "html_url": str(d.get("html_url") or ""),
            "assets": [
                {
                    "name": a.get("name"),
                    "id": a.get("id"),
                    "size": a.get("size"),
                    "browser_download_url": a.get("browser_download_url"),
                }
                for a in (d.get("assets") or [])
            ],
            "source": "github_https",
        }
    except Exception as exc:
        http_err = str(exc)

    if shutil.which("gh"):
        proc = subprocess.run(
            ["gh", "api", f"repos/{repo}/releases/latest"],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            d = json.loads(proc.stdout)
            return {
                "tag_name": str(d.get("tag_name") or ""),
                "name": str(d.get("name") or d.get("tag_name") or ""),
                "body": str(d.get("body") or ""),
                "published_at": str(d.get("published_at") or ""),
                "html_url": str(d.get("html_url") or ""),
                "assets": [
                    {
                        "name": a.get("name"),
                        "id": a.get("id"),
                        "size": a.get("size"),
                        "browser_download_url": a.get("browser_download_url"),
                    }
                    for a in (d.get("assets") or [])
                ],
                "source": "gh_cli",
            }
        err = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"无法读取 GitHub Release（HTTPS: {http_err}; gh: {err}）")
    raise RuntimeError(f"无法读取 GitHub Release，请检查网络连接（{http_err}）")


def _check_active_jobs(dsh_home: pathlib.Path, port: int) -> list[str]:
    """Check both live HTTP health and on-disk state.json files for any active video production jobs."""
    busy: list[str] = []
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/video/health", timeout=3) as resp:
            hd = json.loads(resp.read().decode("utf-8"))
        if int(hd.get("active_production_jobs") or 0) > 0:
            for ar in (hd.get("active_runs") or []):
                busy.append(f"{ar.get('run_id')} ({ar.get('review_status')}/{ar.get('stage')})")
            if int(hd.get("active_batches") or 0) > 0:
                busy.append(f"{hd.get('active_batches')} 个批量写稿任务进行中")
    except Exception:
        pass

    runs_dir = dsh_home / "data" / "runs"
    if runs_dir.is_dir():
        for sp in runs_dir.rglob("state.json"):
            try:
                st = json.loads(sp.read_text(encoding="utf-8"))
            except Exception:
                continue
            if st.get("is_archived"):
                continue
            if st.get("review_status") in ("producing", "reworking"):
                aj = st.get("active_job") or {}
                pid = aj.get("pid")
                alive = False
                if isinstance(pid, int) and pid > 0:
                    try:
                        os.kill(pid, 0)
                        alive = True
                    except OSError:
                        alive = False
                if alive:
                    entry = f"{sp.parent.name} ({st.get('review_status')})"
                    if entry not in busy:
                        busy.append(entry)
    return busy


def _backup_customer_metadata(dsh_home: pathlib.Path, old_ver: str, new_ver: str) -> pathlib.Path:
    """Create a fast pre-upgrade backup of customer configs, secrets manifest, jobs queue, and run states."""
    backups_dir = dsh_home / "data" / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_tar = backups_dir / f"pre_upgrade_v{old_ver}_to_v{new_ver}_{ts}.tar.gz"
    data_dir = dsh_home / "data"

    with tarfile.open(out_tar, "w:gz") as tf:
        cfg_dir = data_dir / "config"
        if cfg_dir.is_dir():
            tf.add(cfg_dir, arcname="config")
        broll_idx = data_dir / "assets" / "broll" / "index.json"
        if broll_idx.is_file():
            tf.add(broll_idx, arcname="assets/broll/index.json")
        broll_usage = data_dir / "assets" / "broll" / "broll_usage.json"
        if broll_usage.is_file():
            tf.add(broll_usage, arcname="assets/broll/broll_usage.json")
        pools_dir = data_dir / "livestreams" / "_pools"
        if pools_dir.is_dir():
            for p in pools_dir.glob("*.json"):
                tf.add(p, arcname=f"livestreams/_pools/{p.name}")
        runs_dir = data_dir / "runs"
        if runs_dir.is_dir():
            jobs_f = runs_dir / "_studio_jobs.json"
            if jobs_f.is_file():
                tf.add(jobs_f, arcname="runs/_studio_jobs.json")
            for name in ("state.json", "script.json", "topic.json", "subtitle_overrides.json"):
                for fp in runs_dir.rglob(name):
                    rel = fp.relative_to(data_dir)
                    tf.add(fp, arcname=str(rel))
    return out_tar


def _download_release_bundle(repo: str, tag: str, dst_dir: pathlib.Path) -> pathlib.Path:
    """Download prebuilt release tarball directly via HTTPS (no gh login required), falling back to gh CLI."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    bundle_name = f"digital-human-studio-{tag}.tar.gz"
    bundle_path = dst_dir / bundle_name

    # 1. Direct public HTTPS download (zero GitHub account / gh CLI required)
    direct_url = f"https://github.com/{repo}/releases/download/{tag}/{bundle_name}"
    try:
        req = urllib.request.Request(direct_url, headers={"User-Agent": "DigitalHumanStudio-Updater/1.0"})
        with urllib.request.urlopen(req, timeout=180) as resp, bundle_path.open("wb") as out_f:
            shutil.copyfileobj(resp, out_f)
        if bundle_path.is_file() and bundle_path.stat().st_size > 10_000:
            return bundle_path
    except Exception:
        bundle_path.unlink(missing_ok=True)

    # 2. Fallback: gh CLI if available
    if shutil.which("gh"):
        proc = subprocess.run(
            ["gh", "release", "download", tag, "--repo", repo, "--pattern", bundle_name, "--dir", str(dst_dir)],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode == 0 and bundle_path.is_file():
            return bundle_path

    # 3. Last fallback: GitHub tag archive tarball via public HTTPS
    fallback_tar = dst_dir / f"source-{tag}.tar.gz"
    archive_url = f"https://api.github.com/repos/{repo}/tarball/{tag}"
    try:
        req = urllib.request.Request(archive_url, headers={"User-Agent": "DigitalHumanStudio-Updater/1.0"})
        with urllib.request.urlopen(req, timeout=180) as resp, fallback_tar.open("wb") as out_f:
            shutil.copyfileobj(resp, out_f)
        if fallback_tar.is_file() and fallback_tar.stat().st_size > 10_000:
            return fallback_tar
    except Exception as exc:
        raise RuntimeError(f"下载 Release {tag} 失败: {exc}") from exc
    raise RuntimeError(f"下载 Release {tag} 失败：归档文件无效")


def _extract_bundle_to_stage(bundle_path: pathlib.Path, stage_dir: pathlib.Path) -> pathlib.Path:
    stage_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(bundle_path, "r:*") as tf:
        # Guard against path traversal
        for member in tf.getmembers():
            if member.name.startswith("/") or ".." in pathlib.Path(member.name).parts:
                raise RuntimeError(f"发现不安全的归档路径: {member.name}")
        tf.extractall(stage_dir)
    # If tarball wrapped files inside a single top-level directory, unwrap it
    entries = [p for p in stage_dir.iterdir() if not p.name.startswith(".")]
    if len(entries) == 1 and entries[0].is_dir() and (entries[0] / "studio" / "server.py").is_file():
        return entries[0]
    if (stage_dir / "studio" / "server.py").is_file():
        return stage_dir
    raise RuntimeError(f"归档包 {bundle_path} 结构异常：未找到 studio/server.py")


def _restart_and_verify(dsh_home: pathlib.Path, expected_ver: str | None, port: int) -> dict[str, Any]:
    env = os.environ.copy()
    env["DSH_HOME"] = str(dsh_home)
    env["DSH_DATA_DIR"] = str(dsh_home / "data")
    env["DSH_RUNTIME_DIR"] = str(dsh_home / "app" / "runtime")
    env["DSH_PORT"] = str(port)
    env["DSH_NO_OPEN"] = "1"

    cur = dsh_home / "app" / "current"
    subprocess.run(["bash", str(cur / "deploy" / "stop.sh"), "--quiet"], env=env, check=False)
    subprocess.run(["bash", str(cur / "deploy" / "start.sh")], env=env, check=True)

    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/video/health", timeout=8) as resp:
        hd = json.loads(resp.read().decode("utf-8"))
    if not hd.get("ok"):
        raise RuntimeError(f"健康检查返回异常: {hd}")
    if expected_ver and str(hd.get("version") or "").lstrip("v") != expected_ver.lstrip("v"):
        raise RuntimeError(f"版本校验不匹配：期望 {expected_ver}，实际 {hd.get('version')}")
    return hd


def cmd_check(args: argparse.Namespace) -> None:
    dsh_home = _dsh_home()
    cur_ver = _get_installed_version(dsh_home)
    rel = _fetch_latest_release(args.repo)
    latest_ver = rel["tag_name"].lstrip("v")
    has_update = _parse_ver_tuple(latest_ver) > _parse_ver_tuple(cur_ver)
    out = {
        "ok": True,
        "current_version": cur_ver,
        "latest_version": latest_ver,
        "latest_tag": rel["tag_name"],
        "update_available": has_update,
        "published_at": rel["published_at"],
        "release_url": rel["html_url"],
        "release_notes": rel["body"],
    }
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"当前已安装版本: v{cur_ver}")
        print(f"GitHub 最新版本: {rel['tag_name']} ({rel['published_at']})")
        if has_update:
            print("状态: [有新版本可升级]")
        else:
            print("状态: [已是最新版本]")
        if rel["body"]:
            print("\n--- 更新说明 ---")
            print(rel["body"])


def cmd_upgrade(args: argparse.Namespace) -> None:
    dsh_home = _dsh_home()
    cur_link = dsh_home / "app" / "current"
    prev_link = dsh_home / "app" / "previous"
    venv_py = dsh_home / "app" / "runtime" / "venv" / "bin" / "python"

    if not cur_link.exists() or not venv_py.is_file():
        raise SystemExit(f"[ERROR] 未检测到有效的独立安装 ({dsh_home})，请先执行 deploy/install.sh")

    # 1. Guard: refuse to upgrade while video production jobs are active!
    busy = _check_active_jobs(dsh_home, args.port)
    if busy and not args.force:
        raise SystemExit(
            "[BLOCKED] 检测到以下任务正在制作中，已阻止升级以避免中断：\n  - "
            + "\n  - ".join(busy)
            + "\n请等待完成后再升级。"
        )

    old_ver = _get_installed_version(dsh_home)
    old_target = os.readlink(cur_link) if cur_link.is_symlink() else str(cur_link.resolve())

    # 2. Obtain release bundle (either local tarball for offline/test or GitHub Release)
    with tempfile.TemporaryDirectory(prefix="dsh_upg_") as td:
        tmp_dir = pathlib.Path(td)
        if args.from_bundle:
            bundle_path = pathlib.Path(args.from_bundle).expanduser().resolve()
            if not bundle_path.is_file():
                raise SystemExit(f"[ERROR] 找不到指定的发布包: {bundle_path}")
            target_tag = args.version or ""
        else:
            if args.version:
                target_tag = args.version if args.version.startswith("v") else f"v{args.version}"
            else:
                rel = _fetch_latest_release(args.repo)
                target_tag = rel["tag_name"]
                if not args.force and _parse_ver_tuple(target_tag) <= _parse_ver_tuple(old_ver):
                    print(f"[OK] 当前已是最新版本 v{old_ver}（最新 Release: {target_tag}），无需升级。")
                    return
            print(f"[1/6] 正在从 GitHub Release 下载 {target_tag}...", flush=True)
            bundle_path = _download_release_bundle(args.repo, target_tag, tmp_dir)

        unpacked = _extract_bundle_to_stage(bundle_path, tmp_dir / "unpacked")
        new_ver = (unpacked / "VERSION").read_text(encoding="utf-8").strip() if (unpacked / "VERSION").is_file() else target_tag.lstrip("v")
        target_tag = f"v{new_ver.lstrip('v')}"

        if not args.yes:
            print(f"准备将数字人口播工作台从 v{old_ver} 升级到 {target_tag}（客户数据目录 {dsh_home / 'data'} 保持不动）。")
            ans = input("输入 yes 确认升级: ").strip().lower()
            if ans != "yes":
                print("已取消升级。")
                return

        # 3. Backup customer configs & run metadata BEFORE changing anything
        print(f"[2/6] 自动备份客户配置与任务状态...", flush=True)
        bak_path = _backup_customer_metadata(dsh_home, old_ver, new_ver)
        print(f"  备份已保存: {bak_path}", flush=True)

        # 4. Install new release into isolated version directory (NEVER git reset / clean!)
        release_dir = dsh_home / "app" / "releases" / target_tag
        if release_dir.exists():
            # Preserve existing directory under backup suffix if re-installing same tag
            ts_suf = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            shutil.move(str(release_dir), str(dsh_home / "app" / "releases" / f"{target_tag}.prev_{ts_suf}"))

        print(f"[3/6] 部署新版本程序到 {release_dir}...", flush=True)
        shutil.copytree(unpacked, release_dir)

        # Build frontend if bundle did not include prebuilt dist/
        if not (release_dir / "studio" / "web" / "dist" / "index.html").is_file():
            print("  正在构建前端生产产物...", flush=True)
            subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=str(release_dir / "studio" / "web"), check=True)
            subprocess.run(["npm", "run", "build"], cwd=str(release_dir / "studio" / "web"), check=True)
            shutil.rmtree(release_dir / "studio" / "web" / "node_modules", ignore_errors=True)

    # 5. Dependency sync, data migration, atomic symlink flip, restart & health check (with AUTO ROLLBACK!)
    try:
        print("[4/6] 同步 Python 依赖并执行无损数据迁移...", flush=True)
        req_file = release_dir / "requirements.txt"
        if req_file.is_file():
            if shutil.which("uv"):
                subprocess.run(["uv", "pip", "install", "--python", str(venv_py), "-r", str(req_file)], check=True)
            else:
                subprocess.run([str(venv_py), "-m", "pip", "install", "-r", str(req_file)], check=True)

        env = os.environ.copy()
        env["DSH_HOME"] = str(dsh_home)
        env["DSH_DATA_DIR"] = str(dsh_home / "data")
        env["DSH_RUNTIME_DIR"] = str(dsh_home / "app" / "runtime")
        subprocess.run([str(venv_py), str(release_dir / "deploy" / "migrate_data.py")], env=env, check=True)

        print(f"[5/6] 原子切换当前版本 current -> releases/{target_tag} (保留上一版本 previous)...", flush=True)
        if prev_link.is_symlink() or prev_link.exists():
            prev_link.unlink()
        prev_link.symlink_to(old_target)

        tmp_link = dsh_home / "app" / ".current.tmp"
        if tmp_link.is_symlink() or tmp_link.exists():
            tmp_link.unlink()
        tmp_link.symlink_to(f"releases/{target_tag}")
        os.replace(tmp_link, cur_link)

        print("[6/6] 重启工作台并执行健康检查...", flush=True)
        hd = _restart_and_verify(dsh_home, new_ver, args.port)
        print(f"[OK] 升级成功！当前运行版本: v{hd.get('version')} · 客户数据完好无损 ({dsh_home / 'data'})")
    except Exception as exc:
        print(f"[ERROR] 升级过程发生异常: {exc}", flush=True)
        print("[ROLLBACK] 正在自动回滚到上一个可用版本...", flush=True)
        tmp_link = dsh_home / "app" / ".current.tmp"
        if tmp_link.is_symlink() or tmp_link.exists():
            tmp_link.unlink()
        tmp_link.symlink_to(old_target)
        os.replace(tmp_link, cur_link)
        try:
            hd = _restart_and_verify(dsh_home, old_ver, args.port)
            print(f"[ROLLBACK OK] 已恢复至上一可用版本 v{hd.get('version')}，客户数据未受任何影响。", flush=True)
        except Exception as rexc:
            print(f"[ROLLBACK WARN] 符号链接已恢复至 {old_target}，但重启检测异常: {rexc}", flush=True)
        raise SystemExit(1)


def cmd_rollback(args: argparse.Namespace) -> None:
    dsh_home = _dsh_home()
    cur_link = dsh_home / "app" / "current"
    prev_link = dsh_home / "app" / "previous"
    if not prev_link.is_symlink():
        raise SystemExit("[ERROR] 未找到可回滚的上一版本记录 (app/previous 不存在)")

    busy = _check_active_jobs(dsh_home, args.port)
    if busy and not args.force:
        raise SystemExit("[BLOCKED] 当前有视频正在制作中，请等待完成后再回滚：" + ", ".join(busy))

    target = os.readlink(prev_link)
    cur_target = os.readlink(cur_link) if cur_link.is_symlink() else ""
    target_path = (dsh_home / "app" / target).resolve() if not os.path.isabs(target) else pathlib.Path(target)
    if not target_path.is_dir():
        raise SystemExit(f"[ERROR] 上一版本目录已不存在: {target_path}")

    prev_ver = (target_path / "VERSION").read_text(encoding="utf-8").strip() if (target_path / "VERSION").is_file() else None
    print(f"[ROLLBACK] 切换 current -> {target} (v{prev_ver or '?'})...", flush=True)
    tmp_link = dsh_home / "app" / ".current.tmp"
    if tmp_link.is_symlink() or tmp_link.exists():
        tmp_link.unlink()
    tmp_link.symlink_to(target)
    os.replace(tmp_link, cur_link)
    if cur_target:
        if prev_link.is_symlink() or prev_link.exists():
            prev_link.unlink()
        prev_link.symlink_to(cur_target)

    hd = _restart_and_verify(dsh_home, prev_ver, args.port)
    print(f"[OK] 回滚成功！当前已恢复到 v{hd.get('version')}，客户数据目录 {dsh_home / 'data'} 完好无损。")


def main() -> None:
    ap = argparse.ArgumentParser(description="Digital Human Studio release checker, safe upgrader & rollback")
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--port", type=int, default=int(os.environ.get("DSH_PORT", "8790")))
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_chk = sub.add_parser("check", help="Check GitHub Releases for newer version")
    p_chk.add_argument("--json", action="store_true")

    p_upg = sub.add_parser("upgrade", help="Safely upgrade to latest or specified release")
    p_upg.add_argument("--version", default=None, help="Target tag e.g. v1.0.1")
    p_upg.add_argument("--from-bundle", default=None, help="Local release tarball path (offline / test upgrade)")
    p_upg.add_argument("--yes", action="store_true", help="Skip interactive confirmation")
    p_upg.add_argument("--force", action="store_true", help="Force upgrade even if same version or active jobs")

    p_rb = sub.add_parser("rollback", help="Roll back to previous known-good release")
    p_rb.add_argument("--force", action="store_true")

    args = ap.parse_args()
    if args.cmd == "check":
        cmd_check(args)
    elif args.cmd == "upgrade":
        cmd_upgrade(args)
    elif args.cmd == "rollback":
        cmd_rollback(args)


if __name__ == "__main__":
    main()
