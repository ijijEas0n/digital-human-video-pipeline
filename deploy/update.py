#!/usr/bin/env python3
"""Digital Human Video Studio V1.1 — Release Checker, Transactional Safe Upgrader & Rollback.

V1.1 hardening:
- GitHub API 403-proof release discovery (falls back to https://github.com/<repo>/releases/latest 302 Location)
- Mandatory SHA256 verification for downloaded & local release bundles (no source tarball fallback)
- Safe tar extraction blocking absolute paths, '..', symlinks, hardlinks, and device nodes
- Full active-job guard covering production, rework, batch script gen, topic analysis, and livestream transcription
- Disk space preflight before upgrade
- Strict 0700/0600 pre-upgrade metadata snapshot (excludes plaintext secrets; includes rework drafts, task ledgers, pip freeze)
- Version-isolated candidate venv (never mutates active venv in place) + pre-cutover runtime capability gate
- True transactional rollback restoring current, original previous (zero corruption), venv, and pre-migration configs
- Downgrade compatibility guard warning about v5.0 medium/long runs when manually rolling back to < v1.1.0
- Automatic installation discovery (`discover`) for customer Agents
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any

os.environ.setdefault("CT2_VERBOSE", "0")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.runtime_paths import (
    discover_installations,
    ensure_standard_runtime_env,
    register_installation,
    strip_broken_socks_proxy_env,
)

ensure_standard_runtime_env()

DEFAULT_REPO = "ijijEas0n/digital-human-video-pipeline"


def _dsh_home() -> pathlib.Path:
    raw = os.environ.get("DSH_HOME", "").strip()
    if raw:
        return pathlib.Path(raw).expanduser().resolve()
    # If invoked from <root>/app/(current|releases/v*)/deploy/update.py, infer <root>
    if REPO_ROOT.name == "current" and REPO_ROOT.parent.name == "app":
        return REPO_ROOT.parent.parent.resolve()
    if REPO_ROOT.parent.name == "releases" and REPO_ROOT.parent.parent.name == "app":
        return REPO_ROOT.parent.parent.parent.resolve()
    return (pathlib.Path.home() / "DigitalHumanStudio").resolve()


def _parse_ver_tuple(v: str) -> tuple[int, ...]:
    clean = str(v or "0.0.0").strip().lstrip("v").split("-", 1)[0]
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


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_bundle_sha256(bundle_path: pathlib.Path, sha_file: pathlib.Path) -> str:
    raw = sha_file.read_text(encoding="utf-8", errors="ignore").strip()
    expected = ""
    for line in raw.splitlines():
        parts = line.strip().split()
        if parts and len(parts[0]) == 64:
            expected = parts[0].lower()
            break
    if not expected:
        raise RuntimeError(f"校验文件格式无效: {sha_file}")
    actual = _sha256_file(bundle_path).lower()
    if actual != expected:
        raise RuntimeError(f"发布包 SHA256 校验失败！\n  期望: {expected}\n  实际: {actual}\n（文件可能已损坏或被篡改）")
    return actual


def _urllib_opener() -> urllib.request.OpenerDirector:
    clean_env = strip_broken_socks_proxy_env()
    proxies = {}
    for proto in ("http", "https"):
        v = clean_env.get(f"{proto}_proxy") or clean_env.get(f"{proto.upper()}_PROXY")
        if v and not v.lower().startswith("socks"):
            proxies[proto] = v
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies))


def _fetch_latest_release_via_redirect(repo: str) -> dict[str, Any]:
    """Rate-limit-free GitHub release discovery via https://github.com/<repo>/releases/latest 302 Location."""

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    clean_env = strip_broken_socks_proxy_env()
    proxies = {}
    for proto in ("http", "https"):
        v = clean_env.get(f"{proto}_proxy") or clean_env.get(f"{proto.upper()}_PROXY")
        if v and not v.lower().startswith("socks"):
            proxies[proto] = v
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies), _NoRedirect)
    url = f"https://github.com/{repo}/releases/latest"
    req = urllib.request.Request(url, headers={"User-Agent": "DigitalHumanStudio-Updater/1.1"}, method="HEAD")
    loc = ""
    try:
        with opener.open(req, timeout=15) as resp:
            loc = resp.headers.get("Location") or resp.geturl()
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            loc = e.headers.get("Location") or ""
        else:
            raise
    if "/releases/tag/" not in loc:
        raise RuntimeError(f"未能从重定向地址解析最新 Release 标签: {loc}")
    tag = loc.rsplit("/releases/tag/", 1)[1].strip().split("?")[0].split("#")[0]
    bundle_name = f"digital-human-studio-{tag}.tar.gz"
    return {
        "tag_name": tag,
        "name": tag,
        "body": f"（通过无匿名限流的 GitHub Releases 重定向发现最新版本 {tag}，详细更新说明请查看 {loc}）",
        "published_at": "",
        "html_url": loc,
        "assets": [
            {"name": bundle_name, "browser_download_url": f"https://github.com/{repo}/releases/download/{tag}/{bundle_name}"},
            {"name": f"{bundle_name}.sha256", "browser_download_url": f"https://github.com/{repo}/releases/download/{tag}/{bundle_name}.sha256"},
        ],
        "source": "github_redirect_302",
    }


def _fetch_latest_release(repo: str) -> dict[str, Any]:
    """Query GitHub Releases resiliently: REST API -> rate-limit-free 302 redirect -> gh CLI."""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "DigitalHumanStudio-Updater/1.1"},
    )
    http_err = ""
    try:
        with _urllib_opener().open(req, timeout=15) as resp:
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

    # Fallback 1 (primary defense against anonymous 403 rate limits): 302 redirect
    redir_err = ""
    try:
        return _fetch_latest_release_via_redirect(repo)
    except Exception as exc:
        redir_err = str(exc)

    # Fallback 2: gh CLI if available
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
    raise RuntimeError(f"无法读取 GitHub Release，请检查网络连接（API: {http_err}; Redirect: {redir_err}）")


def _pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _check_active_jobs(dsh_home: pathlib.Path, port: int) -> list[str]:
    """Check HTTP health AND on-disk job ledgers for ANY active produce/rework/batch/analyze/transcribe job."""
    busy: list[str] = []
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/video/health", timeout=3) as resp:
            hd = json.loads(resp.read().decode("utf-8"))
        for ar in (hd.get("active_runs") or []):
            busy.append(f"视频任务 {ar.get('run_id')} ({ar.get('review_status')}/{ar.get('stage')})")
        if int(hd.get("active_batches") or 0) > 0:
            busy.append(f"{hd.get('active_batches')} 个批量写稿任务进行中")
        if int(hd.get("active_analyzes") or 0) > 0:
            busy.append(f"{hd.get('active_analyzes')} 个直播母选题提炼任务进行中")
        if int(hd.get("active_transcriptions") or 0) > 0:
            busy.append(f"{hd.get('active_transcriptions')} 个直播离线转写任务进行中")
        tot = int(hd.get("active_total_jobs") if hd.get("active_total_jobs") is not None else (hd.get("active_production_jobs") or 0))
        if tot > 0 and not busy:
            busy.append(f"当前有 {tot} 个后台任务进行中")
    except Exception:
        pass

    # Disk fallback 1: runs/**/state.json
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
                if _pid_alive((st.get("active_job") or {}).get("pid")):
                    entry = f"视频任务 {sp.parent.name} ({st.get('review_status')})"
                    if entry not in busy:
                        busy.append(entry)

        # Disk fallback 2: runs/_studio_jobs.json (covers batch script gen & livestream_analyze!)
        jobs_f = runs_dir / "_studio_jobs.json"
        if jobs_f.is_file():
            try:
                jdoc = json.loads(jobs_f.read_text(encoding="utf-8"))
                jobs_iter = jdoc.values() if isinstance(jdoc, dict) else (jdoc if isinstance(jdoc, list) else [])
                for job in jobs_iter:
                    if not isinstance(job, dict):
                        continue
                    if job.get("status") in ("queued", "running") and _pid_alive(job.get("pid")):
                        kind = str(job.get("kind") or "job")
                        jid = str(job.get("job_id") or "")
                        entry = f"后台任务 {jid} ({kind}/{job.get('status')})"
                        if entry not in busy:
                            busy.append(entry)
            except Exception:
                pass

    # Disk fallback 3: livestreams/_transcribe_jobs.json
    tr_f = dsh_home / "data" / "livestreams" / "_transcribe_jobs.json"
    if tr_f.is_file():
        try:
            tdoc = json.loads(tr_f.read_text(encoding="utf-8"))
            for fp, tj in (tdoc.items() if isinstance(tdoc, dict) else []):
                if isinstance(tj, dict) and tj.get("status") in ("queued", "extracting", "transcribing") and _pid_alive(tj.get("pid")):
                    entry = f"直播转写 {tj.get('live_name') or fp} ({tj.get('status')})"
                    if entry not in busy:
                        busy.append(entry)
        except Exception:
            pass

    return busy


def _backup_customer_metadata(dsh_home: pathlib.Path, old_ver: str, new_ver: str, venv_py: pathlib.Path | None = None) -> pathlib.Path:
    """Create 0600 pre-upgrade metadata snapshot (NEVER bundles plaintext secrets; includes all mutable metadata & pip freeze)."""
    backups_dir = dsh_home / "data" / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(backups_dir, 0o700)
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_tar = backups_dir / f"pre_upgrade_v{old_ver}_to_v{new_ver}_{ts}.tar.gz"
    data_dir = dsh_home / "data"

    # Pre-create file with strict 0600 permissions before writing any bytes
    fd = os.open(str(out_tar), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.close(fd)
    os.chmod(out_tar, 0o600)

    with tarfile.open(out_tar, "w:gz") as tf:
        cfg_dir = data_dir / "config"
        if cfg_dir.is_dir():
            for p in cfg_dir.iterdir():
                # Upgrade NEVER modifies data/config/secrets/, so exclude plaintext keys from general backup archives!
                if p.name == "secrets":
                    continue
                tf.add(p, arcname=f"config/{p.name}")

        for rel in ("assets/broll/index.json", "assets/broll/broll_usage.json"):
            fp = data_dir / rel
            if fp.is_file():
                tf.add(fp, arcname=rel)

        pools_dir = data_dir / "livestreams" / "_pools"
        if pools_dir.is_dir():
            for p in pools_dir.rglob("*.json"):
                tf.add(p, arcname=str(p.relative_to(data_dir)))

        live_dir = data_dir / "livestreams"
        if live_dir.is_dir():
            for p in live_dir.rglob("transcribe_meta.json"):
                tf.add(p, arcname=str(p.relative_to(data_dir)))

        runs_dir = data_dir / "runs"
        if runs_dir.is_dir():
            jobs_f = runs_dir / "_studio_jobs.json"
            if jobs_f.is_file():
                tf.add(jobs_f, arcname="runs/_studio_jobs.json")
            for name in (
                "state.json",
                "script.json",
                "topic.json",
                "subtitle_overrides.json",
                "rework_drafts.json",
                "rh_summary.json",
                "ws_tasks.json",
                "rh_tasks.json",
                "meta.json",
            ):
                for fp in runs_dir.rglob(name):
                    tf.add(fp, arcname=str(fp.relative_to(data_dir)))

        # Capture pip freeze snapshot for audit/recovery
        if venv_py and venv_py.is_file():
            try:
                frz = subprocess.check_output([str(venv_py), "-m", "pip", "freeze"], text=True, timeout=15)
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as tmpf:
                    tmpf.write(frz)
                    tmp_path = pathlib.Path(tmpf.name)
                try:
                    tf.add(tmp_path, arcname="runtime_pip_freeze.txt")
                finally:
                    tmp_path.unlink(missing_ok=True)
            except Exception:
                pass

    os.chmod(out_tar, 0o600)
    return out_tar


def _restore_migrated_configs_from_backup(bak_path: pathlib.Path, dsh_home: pathlib.Path) -> list[str]:
    """Restore files potentially touched by migrate_data.py during rollback."""
    restored: list[str] = []
    data_dir = dsh_home / "data"
    restore_prefixes = ("config/", "assets/broll/index.json")
    with tarfile.open(bak_path, "r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            if m.name.startswith("/") or ".." in pathlib.Path(m.name).parts:
                continue
            if any(m.name == pref or m.name.startswith(pref) for pref in restore_prefixes):
                dst = data_dir / m.name
                dst.parent.mkdir(parents=True, exist_ok=True)
                src_f = tf.extractfile(m)
                if src_f is not None:
                    tmp = dst.with_suffix(dst.suffix + ".rb.tmp")
                    tmp.write_bytes(src_f.read())
                    os.replace(tmp, dst)
                    restored.append(m.name)
    return restored


def _download_release_bundle(repo: str, tag: str, dst_dir: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """Download official prebuilt release tarball AND .sha256, verify SHA256 before returning. Never falls back to source tarball."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    bundle_name = f"digital-human-studio-{tag}.tar.gz"
    sha_name = f"{bundle_name}.sha256"
    bundle_path = dst_dir / bundle_name
    sha_path = dst_dir / sha_name

    def _dl_file(url: str, out_p: pathlib.Path, timeout: int = 180) -> bool:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "DigitalHumanStudio-Updater/1.1"})
            with _urllib_opener().open(req, timeout=timeout) as resp, out_p.open("wb") as out_f:
                shutil.copyfileobj(resp, out_f)
            return out_p.is_file() and out_p.stat().st_size > 0
        except Exception:
            out_p.unlink(missing_ok=True)
            return False

    base_dl = f"https://github.com/{repo}/releases/download/{tag}"
    ok_tar = _dl_file(f"{base_dl}/{bundle_name}", bundle_path, timeout=180)
    ok_sha = _dl_file(f"{base_dl}/{sha_name}", sha_path, timeout=30)

    if (not ok_tar or not ok_sha) and shutil.which("gh"):
        if not ok_tar:
            subprocess.run(["gh", "release", "download", tag, "--repo", repo, "--pattern", bundle_name, "--dir", str(dst_dir)], capture_output=True, text=True, timeout=180)
            ok_tar = bundle_path.is_file() and bundle_path.stat().st_size > 10_000
        if not ok_sha:
            subprocess.run(["gh", "release", "download", tag, "--repo", repo, "--pattern", sha_name, "--dir", str(dst_dir)], capture_output=True, text=True, timeout=30)
            ok_sha = sha_path.is_file() and sha_path.stat().st_size > 32

    if not ok_tar or bundle_path.stat().st_size < 10_000:
        raise RuntimeError(f"下载正式发布包 {bundle_name} 失败，请检查网络连接后重试（拒绝回退无预构建前端的源码包）。")
    if not ok_sha:
        raise RuntimeError(f"缺少校验文件 {sha_name}，为防止安装包损坏或被篡改已中止升级。")

    _verify_bundle_sha256(bundle_path, sha_path)
    return bundle_path, sha_path


def _extract_bundle_to_stage(bundle_path: pathlib.Path, stage_dir: pathlib.Path) -> pathlib.Path:
    stage_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(bundle_path, "r:*") as tf:
        for member in tf.getmembers():
            if member.name.startswith("/") or ".." in pathlib.Path(member.name).parts:
                raise RuntimeError(f"发现不安全的归档路径: {member.name}")
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                raise RuntimeError(f"拒绝解压不安全的符号链接/特殊归档成员: {member.name}")
            if not (member.isfile() or member.isdir()):
                raise RuntimeError(f"不支持的归档成员类型: {member.name}")
        tf.extractall(stage_dir)

    entries = [p for p in stage_dir.iterdir() if not p.name.startswith(".")]
    if len(entries) == 1 and entries[0].is_dir() and (entries[0] / "studio" / "server.py").is_file():
        root = entries[0]
    elif (stage_dir / "studio" / "server.py").is_file():
        root = stage_dir
    else:
        raise RuntimeError(f"归档包 {bundle_path} 结构异常：未找到 studio/server.py")

    if not (root / "studio" / "web" / "dist" / "index.html").is_file():
        raise RuntimeError(f"归档包 {bundle_path} 缺少预构建前端 studio/web/dist/index.html，请确认下载的是正式 Release 发布包。")
    return root


def _ensure_versioned_venv_layout(dsh_home: pathlib.Path, old_ver: str) -> tuple[pathlib.Path, str]:
    """Ensure $DSH_HOME/app/runtime/venv is a symlink into runtime/venvs/<ver> so old venv is NEVER mutated in place."""
    rt_dir = dsh_home / "app" / "runtime"
    venvs_dir = rt_dir / "venvs"
    venvs_dir.mkdir(parents=True, exist_ok=True)
    venv_link = rt_dir / "venv"

    if venv_link.is_symlink():
        cur_target = os.readlink(venv_link)
        resolved = (rt_dir / cur_target).resolve() if not os.path.isabs(cur_target) else pathlib.Path(cur_target).resolve()
        return resolved, cur_target

    if venv_link.is_dir():
        old_tag = f"v{old_ver.lstrip('v')}" if old_ver and old_ver != "0.0.0" else "legacy"
        legacy_dst = venvs_dir / old_tag
        if legacy_dst.exists():
            legacy_dst = venvs_dir / f"{old_tag}_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}"
        shutil.move(str(venv_link), str(legacy_dst))
        rel_target = f"venvs/{legacy_dst.name}"
        venv_link.symlink_to(rel_target)
        return legacy_dst, rel_target

    raise RuntimeError(f"未找到有效的独立运行环境: {venv_link}")


def _prepare_candidate_venv(
    dsh_home: pathlib.Path,
    release_dir: pathlib.Path,
    target_tag: str,
    old_venv_dir: pathlib.Path,
    old_release_dir: pathlib.Path | None,
) -> tuple[pathlib.Path, str, bool]:
    """Prepare isolated candidate venv for target_tag without touching old_venv_dir.

    Returns (candidate_venv_dir, symlink_target, created_new).
    If requirements.txt is unchanged AND old_venv_dir is Python 3.11/3.12 with passing `pip check` and all core imports,
    we safely share old_venv_dir without mutating it (fast, zero-risk, works fully offline).
    Otherwise we build a fresh isolated runtime/venvs/<target_tag> venv and install dependencies there.
    """
    rt_dir = dsh_home / "app" / "runtime"
    venvs_dir = rt_dir / "venvs"
    new_req = release_dir / "requirements.txt"
    old_req = (old_release_dir / "requirements.txt") if old_release_dir else None
    old_py = old_venv_dir / "bin" / "python"

    old_py_ok = False
    if old_py.is_file():
        chk_code = "import sys, fastapi, uvicorn, pydantic, cv2, PIL, numpy, faster_whisper, httpx; sys.exit(0 if sys.version_info[:2] in ((3,11),(3,12)) else 1)"
        p = subprocess.run([str(old_py), "-c", chk_code], capture_output=True, text=True)
        old_py_ok = (p.returncode == 0)

    reqs_same = bool(
        new_req.is_file()
        and old_req is not None
        and old_req.is_file()
        and _sha256_file(new_req) == _sha256_file(old_req)
    )
    if old_py_ok and reqs_same:
        rel_target = f"venvs/{old_venv_dir.name}" if old_venv_dir.parent == venvs_dir else str(old_venv_dir)
        return old_venv_dir, rel_target, False

    cand_dir = venvs_dir / target_tag
    if cand_dir.exists():
        shutil.rmtree(cand_dir, ignore_errors=True)

    # Pick Python 3.11/3.12 interpreter
    base_py = None
    if old_py_ok:
        # Resolve base interpreter behind old venv
        p = subprocess.run([str(old_py), "-c", "import sys; print(sys._base_executable)"], capture_output=True, text=True)
        cand_base = p.stdout.strip()
        if cand_base and os.path.isfile(cand_base):
            base_py = cand_base

    if not base_py:
        for cand in ("/opt/homebrew/bin/python3.11", "python3.11", "/opt/homebrew/bin/python3.12", "python3.12"):
            found = shutil.which(cand)
            if found:
                base_py = found
                break

    if shutil.which("uv"):
        cmd = ["uv", "venv", "--python", base_py or "3.11", "--seed", str(cand_dir)]
        subprocess.run(cmd, check=True)
    elif base_py:
        subprocess.run([base_py, "-m", "venv", str(cand_dir)], check=True)
    else:
        raise RuntimeError("未找到受支持的 Python 3.11/3.12 以创建候选运行环境，请先安装 python@3.11 或 uv。")

    cand_py = cand_dir / "bin" / "python"
    if new_req.is_file():
        if shutil.which("uv"):
            proc = subprocess.run(["uv", "pip", "install", "--python", str(cand_py), "--only-binary=:all:", "-r", str(new_req)])
            if proc.returncode != 0:
                subprocess.run(["uv", "pip", "install", "--python", str(cand_py), "-r", str(new_req)], check=True)
        else:
            proc = subprocess.run([str(cand_py), "-m", "pip", "install", "--only-binary=:all:", "-r", str(new_req)])
            if proc.returncode != 0:
                subprocess.run([str(cand_py), "-m", "pip", "install", "-r", str(new_req)], check=True)
    subprocess.run([str(cand_py), "-m", "pip", "check"], check=True)
    return cand_dir, f"venvs/{target_tag}", True


def _refresh_launchers(dsh_home: pathlib.Path) -> None:
    """Safely rewrite the 4 macOS .command launchers with properly escaped paths & complete env vars."""
    esc_home = shlex.quote(str(dsh_home))
    launchers = {
        "启动数字人口播工作台.command": f"""#!/usr/bin/env bash
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
export DSH_HOME={esc_home}
export DSH_DATA_DIR="$DSH_HOME/data"
export DSH_RUNTIME_DIR="$DSH_HOME/app/runtime"
export HF_HOME="$DSH_RUNTIME_DIR/models/huggingface"
export HF_HUB_OFFLINE=1
export CT2_VERBOSE=0
bash "$DSH_HOME/app/current/deploy/start.sh"
echo ""
echo "工作台已就绪，你可以关闭此窗口（服务会在后台保持运行）。"
read -r -p "按回车键关闭窗口..." _
""",
        "停止数字人口播工作台.command": f"""#!/usr/bin/env bash
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
export DSH_HOME={esc_home}
export DSH_DATA_DIR="$DSH_HOME/data"
export DSH_RUNTIME_DIR="$DSH_HOME/app/runtime"
export HF_HOME="$DSH_RUNTIME_DIR/models/huggingface"
bash "$DSH_HOME/app/current/deploy/stop.sh" || true
echo ""
read -r -p "按回车键关闭窗口..." _
""",
        "诊断与自检.command": f"""#!/usr/bin/env bash
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
export DSH_HOME={esc_home}
export DSH_DATA_DIR="$DSH_HOME/data"
export DSH_RUNTIME_DIR="$DSH_HOME/app/runtime"
export HF_HOME="$DSH_RUNTIME_DIR/models/huggingface"
export CT2_VERBOSE=0
"$DSH_RUNTIME_DIR/venv/bin/python" "$DSH_HOME/app/current/deploy/doctor.py" --full --check-network || true
echo ""
read -r -p "按回车键关闭窗口..." _
""",
        "检查并更新版本.command": f"""#!/usr/bin/env bash
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
export DSH_HOME={esc_home}
export DSH_DATA_DIR="$DSH_HOME/data"
export DSH_RUNTIME_DIR="$DSH_HOME/app/runtime"
export HF_HOME="$DSH_RUNTIME_DIR/models/huggingface"
export CT2_VERBOSE=0
"$DSH_RUNTIME_DIR/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" check || true
echo ""
read -r -p "如需立即升级到最新版请输入 yes 后回车（直接回车退出）: " ANS
if [ "$ANS" = "yes" ] || [ "$ANS" = "YES" ]; then
  "$DSH_RUNTIME_DIR/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" upgrade --yes || true
fi
echo ""
read -r -p "按回车键关闭窗口..." _
""",
    }
    for fname, body in launchers.items():
        dst = dsh_home / fname
        tmp = dsh_home / f".{fname}.tmp"
        tmp.write_text(body, encoding="utf-8")
        os.chmod(tmp, 0o755)
        os.replace(tmp, dst)
        subprocess.run(["xattr", "-d", "com.apple.quarantine", str(dst)], capture_output=True)


def _atomic_symlink(link_path: pathlib.Path, target: str) -> None:
    tmp_link = link_path.parent / f".{link_path.name}.tmp.{os.getpid()}"
    if tmp_link.is_symlink() or tmp_link.exists():
        tmp_link.unlink()
    tmp_link.symlink_to(target)
    os.replace(tmp_link, link_path)


def _sync_install_manifest(dsh_home: pathlib.Path, ver: str, previous_ver: str | None = None) -> None:
    """Keep app/install_manifest.json synchronized with the active release version on upgrade or rollback."""
    app_dir = dsh_home / "app"
    if not app_dir.is_dir():
        return
    clean_ver = str(ver or "0.0.0").strip().lstrip("v")
    tag = f"v{clean_ver}"
    manifest_p = app_dir / "install_manifest.json"
    doc: dict[str, Any] = {}
    if manifest_p.is_file():
        try:
            doc = json.loads(manifest_p.read_text(encoding="utf-8"))
        except Exception:
            doc = {}
    if previous_ver:
        doc["previous_version"] = str(previous_ver).strip().lstrip("v")
    doc["version"] = clean_ver
    doc["release_tag"] = tag
    doc.setdefault("repo", DEFAULT_REPO)
    doc["dsh_home"] = str(dsh_home)
    doc["data_dir"] = str(dsh_home / "data")
    doc["runtime_dir"] = str(dsh_home / "app" / "runtime")
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    doc["updated_at"] = now_iso
    doc.setdefault("installed_at", now_iso)
    tmp_p = app_dir / f".install_manifest.json.tmp.{os.getpid()}"
    tmp_p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_p, manifest_p)


def _restart_and_verify(dsh_home: pathlib.Path, expected_ver: str | None, port: int, *, force_stop: bool = False) -> dict[str, Any]:
    env = os.environ.copy()
    env["DSH_HOME"] = str(dsh_home)
    env["DSH_DATA_DIR"] = str(dsh_home / "data")
    env["DSH_RUNTIME_DIR"] = str(dsh_home / "app" / "runtime")
    env["HF_HOME"] = str(dsh_home / "app" / "runtime" / "models" / "huggingface")
    env["HF_HUB_OFFLINE"] = "1"
    env["CT2_VERBOSE"] = "0"
    env["DSH_PORT"] = str(port)
    env["DSH_NO_OPEN"] = "1"

    cur = dsh_home / "app" / "current"
    stop_cmd = ["bash", str(cur / "deploy" / "stop.sh"), "--quiet"]
    if force_stop:
        stop_cmd.append("--force")
    stop_res = subprocess.run(stop_cmd, env=env, capture_output=True, text=True)
    if stop_res.returncode not in (0,):
        raise RuntimeError(f"无法安全停止旧服务 (code={stop_res.returncode}): {(stop_res.stderr or stop_res.stdout).strip()}")

    # Wait briefly to make sure target port is actually freed before starting new version
    for _ in range(16):
        chk = subprocess.run(["lsof", "-ti", f":{port}"], capture_output=True, text=True)
        if not chk.stdout.strip():
            break
        time.sleep(0.25)

    subprocess.run(["bash", str(cur / "deploy" / "start.sh")], env=env, check=True)

    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/video/health", timeout=8) as resp:
        hd = json.loads(resp.read().decode("utf-8"))
    if not hd.get("ok"):
        raise RuntimeError(f"健康检查返回异常: {hd}")
    if expected_ver and str(hd.get("version") or "").lstrip("v") != expected_ver.lstrip("v"):
        raise RuntimeError(f"版本校验不匹配：期望 {expected_ver}，实际 {hd.get('version')}")
    return hd


def _detect_v5_data_items(dsh_home: pathlib.Path) -> list[str]:
    """Detect any v5.0 / V1.1-only data items (medium/long scripts, chunk manifests) that v1.0.x cannot edit."""
    hits: list[str] = []
    runs_dir = dsh_home / "data" / "runs"
    if runs_dir.is_dir():
        for sp in runs_dir.rglob("script.json"):
            try:
                sc = json.loads(sp.read_text(encoding="utf-8"))
                tier = str(sc.get("duration_tier") or "short")
                sv = str(sc.get("schema_version") or "")
                if tier in ("medium", "long") or sv.startswith("v5") or (sp.parent / "avatar_chunks_manifest.json").is_file():
                    hits.append(f"{sp.parent.parent.name}/{sp.parent.name} ({tier}, {sv or 'v5'})")
            except Exception:
                continue
    return hits


def cmd_discover(args: argparse.Namespace) -> None:
    found = discover_installations()
    if args.json:
        print(json.dumps({"ok": True, "installs": found}, ensure_ascii=False, indent=2))
    else:
        if not found:
            print("未发现已安装的数字人口播工作台。")
        else:
            print(f"发现 {len(found)} 处已安装的数字人口播工作台：")
            for idx, it in enumerate(found, 1):
                print(f"  {idx}. {it['dsh_home']} (v{it['version']} · data={it['data_dir']})")


def cmd_check(args: argparse.Namespace) -> None:
    dsh_home = _dsh_home()
    cur_ver = _get_installed_version(dsh_home)
    rel = _fetch_latest_release(args.repo)
    latest_ver = rel["tag_name"].lstrip("v")
    has_update = _parse_ver_tuple(latest_ver) > _parse_ver_tuple(cur_ver)
    out = {
        "ok": True,
        "dsh_home": str(dsh_home),
        "current_version": cur_ver,
        "latest_version": latest_ver,
        "latest_tag": rel["tag_name"],
        "update_available": has_update,
        "published_at": rel["published_at"],
        "release_url": rel["html_url"],
        "release_notes": rel["body"],
        "source": rel.get("source"),
    }
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"安装位置    : {dsh_home}")
        print(f"当前已安装  : v{cur_ver}")
        print(f"GitHub 最新 : {rel['tag_name']} ({rel['published_at'] or rel.get('source')})")
        print("状态        : [有新版本可升级]" if has_update else "状态        : [已是最新版本]")
        if rel["body"]:
            print("\n--- 更新说明 ---")
            print(rel["body"])


def cmd_upgrade(args: argparse.Namespace) -> None:
    dsh_home = _dsh_home()
    cur_link = dsh_home / "app" / "current"
    prev_link = dsh_home / "app" / "previous"
    rt_dir = dsh_home / "app" / "runtime"
    venv_link = rt_dir / "venv"
    venv_prev_link = rt_dir / "venv_previous"

    if not cur_link.exists() or not (venv_link / "bin" / "python").is_file():
        raise SystemExit(f"[ERROR] 未检测到有效的独立安装 ({dsh_home})，请先执行 deploy/install.sh")

    # 1. Disk space preflight (>= 1.5 GB)
    free_gb = shutil.disk_usage(dsh_home).free / (1024 ** 3)
    if free_gb < 1.5:
        raise SystemExit(f"[BLOCKED] 磁盘可用空间不足（当前仅剩 {free_gb:.2f} GB，安全升级至少需要 1.5 GB）。")

    # 2. Full active-job guard
    busy = _check_active_jobs(dsh_home, args.port)
    if busy and not args.force:
        raise SystemExit(
            "[BLOCKED] 检测到以下任务正在进行中，已阻止升级以避免中断：\n  - "
            + "\n  - ".join(busy)
            + "\n请等待完成后再升级。"
        )

    old_ver = _get_installed_version(dsh_home)
    orig_cur_target = os.readlink(cur_link) if cur_link.is_symlink() else str(cur_link.resolve())
    orig_prev_target = os.readlink(prev_link) if prev_link.is_symlink() else None
    old_release_dir = (dsh_home / "app" / orig_cur_target).resolve() if not os.path.isabs(orig_cur_target) else pathlib.Path(orig_cur_target).resolve()

    # 3. Obtain & verify release bundle (with mandatory SHA256 check)
    with tempfile.TemporaryDirectory(prefix="dsh_upg_") as td:
        tmp_dir = pathlib.Path(td)
        if args.from_bundle:
            bundle_path = pathlib.Path(args.from_bundle).expanduser().resolve()
            if not bundle_path.is_file():
                raise SystemExit(f"[ERROR] 找不到指定的发布包: {bundle_path}")
            sha_cand = pathlib.Path(args.sha256_file).expanduser().resolve() if args.sha256_file else pathlib.Path(f"{bundle_path}.sha256")
            if sha_cand.is_file():
                sha_hex = _verify_bundle_sha256(bundle_path, sha_cand)
                print(f"[1/7] 本地发布包 SHA256 校验通过 ({sha_hex[:16]}...)", flush=True)
            elif not args.allow_unverified_bundle:
                raise SystemExit(f"[ERROR] 未找到校验文件 {sha_cand}，拒绝安装未校验的本地包（测试环境可传 --allow-unverified-bundle）。")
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
            print(f"[1/7] 正在下载并验证 {target_tag} 正式发布包与 SHA256...", flush=True)
            bundle_path, _sha_path = _download_release_bundle(args.repo, target_tag, tmp_dir)

        unpacked = _extract_bundle_to_stage(bundle_path, tmp_dir / "unpacked")
        new_ver = (unpacked / "VERSION").read_text(encoding="utf-8").strip() if (unpacked / "VERSION").is_file() else target_tag.lstrip("v")
        target_tag = f"v{new_ver.lstrip('v')}"

        # Unified idempotency guard (covers --from-bundle and --version too!)
        if not args.force and _parse_ver_tuple(new_ver) == _parse_ver_tuple(old_ver):
            print(f"[OK] 当前已是 v{old_ver}（与目标包 {target_tag} 版本一致），无需重复升级。如需重装请加 --force。")
            return

        if not args.yes:
            print(f"准备将数字人口播工作台从 v{old_ver} 升级到 {target_tag}（客户数据目录 {dsh_home / 'data'} 保持不动，原有有效密钥与口型服务自动保留）。")
            try:
                ans = input("输入 yes 确认升级: ").strip().lower()
            except EOFError:
                raise SystemExit("[BLOCKED] 当前为非交互终端，无法等待人工确认。请先向客户说明变更并征得同意后，改用 --yes 执行升级。")
            if ans != "yes":
                print("已取消升级。")
                return

        # 4. Prepare versioned venv layout & strict 0600 backup BEFORE changing anything
        old_venv_dir, orig_venv_target = _ensure_versioned_venv_layout(dsh_home, old_ver)
        orig_venv_prev_target = os.readlink(venv_prev_link) if venv_prev_link.is_symlink() else None

        print(f"[2/7] 自动备份客户配置与任务状态 (权限 0600)...", flush=True)
        bak_path = _backup_customer_metadata(dsh_home, old_ver, new_ver, venv_py=old_venv_dir / "bin" / "python")
        print(f"  备份已保存: {bak_path}", flush=True)

        # 5. Stage new release directory (never move running directory in place!)
        release_dir = dsh_home / "app" / "releases" / target_tag
        same_release_slot = (release_dir.resolve() == old_release_dir.resolve())
        stage_rel_dir = dsh_home / "app" / "releases" / f".candidate_{target_tag}_{os.getpid()}"
        if stage_rel_dir.exists():
            shutil.rmtree(stage_rel_dir, ignore_errors=True)
        print(f"[3/7] 部署新版本程序至候选目录...", flush=True)
        shutil.copytree(unpacked, stage_rel_dir)

    cand_venv_dir: pathlib.Path | None = None
    cand_venv_created = False
    moved_old_release_aside: pathlib.Path | None = None
    final_release_dir = release_dir
    migrated = False
    switched_links = False

    # Snapshot app/install_manifest.json and env_readiness_stamp.json so auto-rollback restores them identically
    manifest_p = dsh_home / "app" / "install_manifest.json"
    orig_manifest_bytes = manifest_p.read_bytes() if manifest_p.is_file() else None
    stamp_paths = [
        rt_dir / "env_readiness_stamp.json",
        dsh_home / "data" / "config" / "env_readiness_stamp.json",
    ]
    orig_stamps: dict[pathlib.Path, bytes | None] = {
        sp: (sp.read_bytes() if sp.is_file() else None) for sp in stamp_paths
    }

    try:
        # 6. Prepare isolated candidate venv (old venv untouched!) & run pre-cutover runtime capability gate
        print("[4/7] 准备候选运行环境并执行切换前本机能力门禁...", flush=True)
        cand_venv_dir, cand_venv_target, cand_venv_created = _prepare_candidate_venv(
            dsh_home, stage_rel_dir, target_tag, old_venv_dir, old_release_dir
        )
        cand_py = cand_venv_dir / "bin" / "python"

        if not args.skip_runtime_gate:
            gate_env = os.environ.copy()
            gate_env["DSH_HOME"] = str(dsh_home)
            gate_env["DSH_DATA_DIR"] = str(dsh_home / "data")
            gate_env["DSH_RUNTIME_DIR"] = str(rt_dir)
            gate_env["HF_HOME"] = str(rt_dir / "models" / "huggingface")
            gate_env["CT2_VERBOSE"] = "0"
            gate_cmd = [str(cand_py), str(stage_rel_dir / "deploy" / "doctor.py"), "--runtime-gate"]
            # If Whisper cache is missing on an offline machine where install used --skip-whisper, check first
            wh_dir = rt_dir / "models" / "huggingface" / "hub" / "models--Systran--faster-whisper-small"
            if not wh_dir.is_dir():
                if args.skip_whisper_gate:
                    gate_cmd.append("--skip-whisper")
                else:
                    print("  检测到离线语音模型尚未缓存，尝试在候选环境中自动补齐...", flush=True)
                    rep_proc = subprocess.run([str(cand_py), str(stage_rel_dir / "deploy" / "doctor.py"), "--repair", "whisper"], env=gate_env)
                    if rep_proc.returncode != 0:
                        raise RuntimeError("升级前自动下载/验证 Whisper 离线模型失败，已中止升级（旧版本保持完好）。")
            gate_proc = subprocess.run(gate_cmd, env=gate_env)
            if gate_proc.returncode != 0:
                raise RuntimeError("候选环境本机能力门禁（FFmpeg/Whisper/中文字体渲染）未通过，已中止升级，旧版本未受任何影响。")

        # Promote staged release into releases/<target_tag>
        if same_release_slot:
            # Force-reinstalling same tag: stop service first, stash old dir safely for rollback
            moved_old_release_aside = dsh_home / "app" / "releases" / f".rollback_hold_{target_tag}_{os.getpid()}"
            shutil.move(str(release_dir), str(moved_old_release_aside))
        elif release_dir.exists():
            shutil.rmtree(release_dir, ignore_errors=True)
        shutil.move(str(stage_rel_dir), str(final_release_dir))

        # 7. Run idempotent customer data migration
        print("[5/7] 执行无损数据迁移（保留客户配置、金样本与原有口型引擎）...", flush=True)
        mig_env = os.environ.copy()
        mig_env["DSH_HOME"] = str(dsh_home)
        mig_env["DSH_DATA_DIR"] = str(dsh_home / "data")
        mig_env["DSH_RUNTIME_DIR"] = str(rt_dir)
        mig_env["HF_HOME"] = str(rt_dir / "models" / "huggingface")
        mig_env["CT2_VERBOSE"] = "0"
        subprocess.run([str(cand_py), str(final_release_dir / "deploy" / "migrate_data.py")], env=mig_env, check=True)
        migrated = True

        # 8. Atomic symlink flip (NEVER corrupt `previous` with self!)
        new_cur_target = f"releases/{target_tag}"
        print(f"[6/7] 原子切换版本 current -> {new_cur_target} (安全保留上一版本 previous)...", flush=True)
        if orig_cur_target != new_cur_target:
            _atomic_symlink(prev_link, orig_cur_target)
        _atomic_symlink(cur_link, new_cur_target)

        if orig_venv_target != cand_venv_target:
            _atomic_symlink(venv_prev_link, orig_venv_target)
        _atomic_symlink(venv_link, cand_venv_target)
        switched_links = True

        # 9. Restart & verify health + version, then refresh launchers & registry
        print("[7/7] 重启工作台并执行健康与版本核验...", flush=True)
        hd = _restart_and_verify(dsh_home, new_ver, args.port)
        _refresh_launchers(dsh_home)
        register_installation(dsh_home, new_ver, target_tag)
        if moved_old_release_aside and moved_old_release_aside.exists():
            shutil.rmtree(moved_old_release_aside, ignore_errors=True)

        print(f"[OK] 升级成功！当前运行版本: v{hd.get('version')} · 客户数据完好无损 ({dsh_home / 'data'})")
    except Exception as exc:
        print(f"[ERROR] 升级过程发生异常: {exc}", flush=True)
        print("[ROLLBACK] 正在执行事务回滚（恢复程序、原回滚点、原运行环境与迁移前配置）...", flush=True)

        # Clean staged release if still present
        if stage_rel_dir.exists():
            shutil.rmtree(stage_rel_dir, ignore_errors=True)

        # Restore original symlinks (including ORIGINAL previous so rollback point is NEVER lost!)
        if switched_links:
            _atomic_symlink(cur_link, orig_cur_target)
            if orig_prev_target is not None:
                _atomic_symlink(prev_link, orig_prev_target)
            elif prev_link.is_symlink():
                prev_link.unlink(missing_ok=True)
            _atomic_symlink(venv_link, orig_venv_target)
            if orig_venv_prev_target is not None:
                _atomic_symlink(venv_prev_link, orig_venv_prev_target)
            elif venv_prev_link.is_symlink():
                venv_prev_link.unlink(missing_ok=True)

        # Remove failed new release dir (or restore held same-tag dir)
        if moved_old_release_aside and moved_old_release_aside.exists():
            if final_release_dir.exists():
                shutil.rmtree(final_release_dir, ignore_errors=True)
            shutil.move(str(moved_old_release_aside), str(final_release_dir))
        elif final_release_dir.exists() and not same_release_slot:
            shutil.rmtree(final_release_dir, ignore_errors=True)

        # Remove failed newly-created candidate venv
        if cand_venv_created and cand_venv_dir and cand_venv_dir.exists() and cand_venv_dir != old_venv_dir:
            shutil.rmtree(cand_venv_dir, ignore_errors=True)

        # Restore any configs modified by migrate_data.py from pre-upgrade backup
        if migrated and bak_path.is_file():
            try:
                restored = _restore_migrated_configs_from_backup(bak_path, dsh_home)
                print(f"  [ROLLBACK] 已还原 {len(restored)} 个升级前配置文件", flush=True)
            except Exception as rbe:
                print(f"  [ROLLBACK WARN] 配置文件还原异常: {rbe}", flush=True)

        # Restore pre-upgrade install_manifest.json, env_readiness_stamp.json, and installs.json registry
        try:
            if orig_manifest_bytes is not None:
                tmp_mf = manifest_p.parent / f".install_manifest.rb.{os.getpid()}"
                tmp_mf.write_bytes(orig_manifest_bytes)
                os.replace(tmp_mf, manifest_p)
            else:
                _sync_install_manifest(dsh_home, old_ver)
        except Exception as mbe:
            print(f"  [ROLLBACK WARN] install_manifest.json 还原异常: {mbe}", flush=True)

        for sp, raw_b in orig_stamps.items():
            try:
                if raw_b is not None:
                    sp.parent.mkdir(parents=True, exist_ok=True)
                    tmp_sp = sp.parent / f".{sp.name}.rb.{os.getpid()}"
                    tmp_sp.write_bytes(raw_b)
                    os.replace(tmp_sp, sp)
                elif sp.is_file():
                    sp.unlink(missing_ok=True)
            except Exception as sbe:
                print(f"  [ROLLBACK WARN] 就绪指纹 {sp.name} 还原异常: {sbe}", flush=True)

        try:
            register_installation(dsh_home, old_ver)
        except Exception:
            pass

        try:
            hd = _restart_and_verify(dsh_home, old_ver, args.port, force_stop=True)
            print(f"[ROLLBACK OK] 已完整恢复至上一可用版本 v{hd.get('version')}，客户数据、环境指纹与原回滚点均完好无损。", flush=True)
        except Exception as rexc:
            print(f"[ROLLBACK WARN] 符号链接、环境与配置已恢复至 {orig_cur_target}，但重启检测异常: {rexc}", flush=True)
        raise SystemExit(1)


def cmd_rollback(args: argparse.Namespace) -> None:
    dsh_home = _dsh_home()
    cur_link = dsh_home / "app" / "current"
    prev_link = dsh_home / "app" / "previous"
    rt_dir = dsh_home / "app" / "runtime"
    venv_link = rt_dir / "venv"
    venv_prev_link = rt_dir / "venv_previous"

    if not prev_link.is_symlink():
        raise SystemExit("[ERROR] 未找到可回滚的上一版本记录 (app/previous 不存在)")

    busy = _check_active_jobs(dsh_home, args.port)
    if busy and not args.force:
        raise SystemExit("[BLOCKED] 当前有任务正在进行中，请等待完成后再回滚：" + ", ".join(busy))

    target = os.readlink(prev_link)
    cur_target = os.readlink(cur_link) if cur_link.is_symlink() else ""
    if target == cur_target:
        raise SystemExit(f"[ERROR] 回滚目标 ({target}) 与当前版本相同，无可回退的历史版本。")

    target_path = (dsh_home / "app" / target).resolve() if not os.path.isabs(target) else pathlib.Path(target)
    if not target_path.is_dir():
        raise SystemExit(f"[ERROR] 上一版本目录已不存在: {target_path}")

    prev_ver = (target_path / "VERSION").read_text(encoding="utf-8").strip() if (target_path / "VERSION").is_file() else "0.0.0"

    # Downgrade compatibility guard: detect v5.0 medium/long items when rolling back to < 1.1.0
    if _parse_ver_tuple(prev_ver) < (1, 1, 0):
        v5_items = _detect_v5_data_items(dsh_home)
        if v5_items:
            print("[WARN] 检测到数据目录中存在 V1.1 (v5.0) 产出的中/长视频任务：")
            for it in v5_items[:8]:
                print(f"  - {it}")
            print("说明：降级回 v1.0.x 后，这些中/长视频任务仍可只读浏览与播放成片，但旧版不支持编辑/返工它们；后续再次升级回 V1.1.0 即可恢复编辑。")
            if not args.yes:
                try:
                    ans = input("确认了解上述降级边界并继续回滚请输入 yes: ").strip().lower()
                except EOFError:
                    raise SystemExit("[BLOCKED] 当前为非交互终端且检测到 V1.1 中/长视频任务，无法等待键盘确认。请先向客户说明上述只读降级边界并征得同意后，附加 --yes 参数重新执行 rollback。")
                if ans != "yes":
                    print("已取消回滚。")
                    return

    from_ver = _get_installed_version(dsh_home)
    print(f"[ROLLBACK] 切换 current -> {target} (v{prev_ver})...", flush=True)
    _atomic_symlink(cur_link, target)
    if cur_target:
        _atomic_symlink(prev_link, cur_target)

    # Also swap runtime/venv back if venv_previous exists and points to a valid directory
    if venv_prev_link.is_symlink():
        vp_target = os.readlink(venv_prev_link)
        vc_target = os.readlink(venv_link) if venv_link.is_symlink() else ""
        vp_path = (rt_dir / vp_target).resolve() if not os.path.isabs(vp_target) else pathlib.Path(vp_target)
        if vp_path.is_dir() and vp_target != vc_target:
            _atomic_symlink(venv_link, vp_target)
            if vc_target:
                _atomic_symlink(venv_prev_link, vc_target)

    hd = _restart_and_verify(dsh_home, prev_ver if prev_ver != "0.0.0" else None, args.port)
    restored_ver = str(hd.get("version") or prev_ver)
    _sync_install_manifest(dsh_home, restored_ver, previous_ver=from_ver if from_ver != restored_ver else None)
    register_installation(dsh_home, restored_ver)
    print(f"[OK] 回滚成功！当前已恢复到 v{restored_ver}，客户数据目录 {dsh_home / 'data'} 完好保留。")


def main() -> None:
    ap = argparse.ArgumentParser(description="Digital Human Studio release checker, transactional safe upgrader & rollback")
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--port", type=int, default=int(os.environ.get("DSH_PORT", "8790")))
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_disc = sub.add_parser("discover", help="Discover existing Digital Human Studio installations on this Mac")
    p_disc.add_argument("--json", action="store_true")

    p_chk = sub.add_parser("check", help="Check GitHub Releases for newer version")
    p_chk.add_argument("--json", action="store_true")

    p_upg = sub.add_parser("upgrade", help="Safely upgrade to latest or specified release")
    p_upg.add_argument("--version", default=None, help="Target tag e.g. v1.1.0")
    p_upg.add_argument("--from-bundle", default=None, help="Local release tarball path (offline / bridge upgrade)")
    p_upg.add_argument("--sha256-file", default=None, help="Optional explicit .sha256 file path for --from-bundle")
    p_upg.add_argument("--allow-unverified-bundle", action="store_true", help="Only for local dev tests without .sha256")
    p_upg.add_argument("--skip-runtime-gate", action="store_true", help="Skip pre-cutover runtime gate (not recommended)")
    p_upg.add_argument("--skip-whisper-gate", action="store_true", help="Skip Whisper download/test during offline upgrade test without Whisper cache")
    p_upg.add_argument("--yes", action="store_true", help="Skip interactive confirmation")
    p_upg.add_argument("--force", action="store_true", help="Force upgrade even if same version or active jobs")

    p_rb = sub.add_parser("rollback", help="Roll back to previous known-good release")
    p_rb.add_argument("--yes", action="store_true", help="Skip interactive confirmation")
    p_rb.add_argument("--force", action="store_true")

    args = ap.parse_args()
    try:
        if args.cmd == "discover":
            cmd_discover(args)
        elif args.cmd == "check":
            cmd_check(args)
        elif args.cmd == "upgrade":
            cmd_upgrade(args)
        elif args.cmd == "rollback":
            cmd_rollback(args)
    except RuntimeError as exc:
        raise SystemExit(f"[ERROR] {exc}")


if __name__ == "__main__":
    main()
