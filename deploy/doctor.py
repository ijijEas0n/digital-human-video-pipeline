#!/usr/bin/env python3
"""Digital Human Video Studio V1.1 — Layered Self-Check, Real Capability Gate & Safe Repair.

Modes:
  default / --fast      Fast readiness check (<1s): platform, tools, Whisper structure/stamp, assets, providers, service
  --full                Full real capability check: strict-offline Whisper inference + FFmpeg H.264/AAC/audio + Chinese fonts/card render
  --runtime-gate        Strict local runtime gate for install.sh / update.py (ignores missing customer assets/API keys; fails on any local capability defect)
  --check-network       Also run free read-only live API verification (with secret redaction)
  --repair <target>     Run safe scoped repair: whisper | broll_paths | full_verify | ffmpeg
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import urllib.request
from typing import Any

# Silence noisy CTranslate2 stderr warnings before any import
os.environ.setdefault("CT2_VERBOSE", "0")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.common import load_profile, load_voice_preset
from pipeline.v4.env_readiness import (
    inspect_assets_deep,
    inspect_platform,
    inspect_whisper_cache,
    is_stamp_fresh,
    load_readiness_stamp,
    repair_environment,
    save_readiness_stamp,
    verify_local_render_real,
    verify_whisper_offline_real,
)
from pipeline.v4.provider_verify import (
    PROVIDER_CATALOG,
    compute_provider_requirements,
    get_cached_provider_status,
    verify_provider_key_live,
)
from pipeline.v4.runtime_paths import (
    ensure_data_layout,
    ensure_standard_runtime_env,
    get_app_version,
    get_assets_root,
    get_data_dir,
    get_hf_cache_dir,
    get_runs_root,
    is_standalone_mode,
    read_provider_key_with_source,
    resolve_tool_bin,
)
from pipeline.v4.studio_config import load_studio_settings


def _check_cmd(name: str) -> tuple[bool, str]:
    import subprocess

    path = resolve_tool_bin(name)
    if not path:
        return False, f"未安装 {name}（或未在 Homebrew 标准路径中）"
    try:
        out = subprocess.check_output([path, "-version"], text=True, stderr=subprocess.STDOUT, timeout=5)
        first = (out.splitlines() or [""])[0].strip()
        return True, f"{path} ({first[:64]})"
    except Exception:
        return True, path


def _check_providers(profile: dict[str, Any], settings: dict[str, Any], check_network: bool) -> list[dict[str, Any]]:
    reqs = compute_provider_requirements(profile, settings)
    out: list[dict[str, Any]] = []
    for pid in ("atlascloud", "deepseek", "minimax", "wavespeed", "runninghub"):
        meta = PROVIDER_CATALOG[pid]
        key, src = read_provider_key_with_source(pid)
        req_info = reqs[pid]
        is_required = bool(req_info["required"])
        role_tag = req_info["requirement_badge"]
        label = f"{meta['name']}（{role_tag}）"

        if not key:
            if is_required:
                out.append({
                    "name": f"provider_{pid}",
                    "label": label,
                    "status": "warn",
                    "state": "missing",
                    "required": True,
                    "detail": f"尚未配置 {meta['name']} API 密钥（打开工作台 → 左侧「设置」按引导填入并验证）",
                    "fix": f"在「设置」页面点击「前往获取密钥」({meta['console_url']})，粘贴后点「验证并保存」",
                    "repair_action": "settings",
                })
            else:
                out.append({
                    "name": f"provider_{pid}",
                    "label": label,
                    "status": "ok",
                    "state": "optional_unconfigured",
                    "required": False,
                    "detail": f"未配置（当前为可选/备选服务，不影响已选引擎正常出片）",
                    "fix": "",
                    "repair_action": "",
                })
            continue

        if not check_network:
            cached = get_cached_provider_status(pid, key, profile=profile, settings=settings)
            c_code = str(cached.get("status_code") or "unverified")
            if cached.get("ok"):
                st_val = "ok"
                state_val = "verified"
                det = str(cached.get("message") or "已验证可用")
            elif c_code == "unverified":
                st_val = "warn" if is_required else "ok"
                state_val = "unverified"
                det = f"已保存在本机（{src}），尚未执行在线连通验证"
            else:
                st_val = "fail" if is_required else "warn"
                state_val = c_code
                det = str(cached.get("message") or "上次验证未通过")
            out.append({
                "name": f"provider_{pid}",
                "label": label,
                "status": st_val,
                "state": state_val,
                "required": is_required,
                "detail": det,
                "fix": str(cached.get("next_step") or ("在「设置」点击「验证连通」" if state_val == "unverified" else "")),
                "repair_action": "settings" if st_val != "ok" else "",
            })
            continue

        # Live free read-only check
        res = verify_provider_key_live(pid, profile=profile, settings=settings, persist_status=True)
        sc = str(res.get("status_code") or ("ok" if res.get("ok") else "auth_failed"))
        if res.get("ok"):
            out.append({
                "name": f"provider_{pid}",
                "label": label,
                "status": "ok",
                "state": "verified",
                "required": is_required,
                "detail": str(res.get("message") or "连通正常"),
                "fix": str(res.get("next_step") or ""),
                "repair_action": "",
            })
        else:
            out.append({
                "name": f"provider_{pid}",
                "label": label,
                "status": "fail" if is_required else "warn",
                "state": sc,
                "required": is_required,
                "detail": str(res.get("message") or "验证未通过"),
                "fix": str(res.get("next_step") or f"请前往「设置」重新核对 {meta['name']} 密钥"),
                "repair_action": "settings",
            })
    return out


def run_doctor(
    check_network: bool = False,
    full: bool = False,
    runtime_gate: bool = False,
    skip_whisper: bool = False,
    port: int = 8790,
) -> dict[str, Any]:
    ensure_standard_runtime_env()
    if is_standalone_mode():
        ensure_data_layout()
    profile = load_profile()
    settings = load_studio_settings()
    checks: list[dict[str, Any]] = []

    # 1. Platform / macOS / Arch / Python / pip check / Disk
    plat = inspect_platform()
    plat_ok = plat["python_supported"] and not plat["missing_modules"] and plat["pip_check_ok"] and not plat["arch_mismatch"]
    plat_issues = []
    if not plat["python_supported"]:
        plat_issues.append(f"Python {plat['python_version']} 不在支持范围（需 3.11–3.12）")
    if plat["missing_modules"]:
        plat_issues.append(f"缺少依赖: {', '.join(plat['missing_modules'])}")
    if not plat["pip_check_ok"]:
        plat_issues.append(f"依赖冲突: {plat['pip_check_detail']}")
    if plat["arch_mismatch"]:
        plat_issues.append(f"架构不匹配（主机 {plat['arch']} vs Python {plat['python_arch']}）")

    checks.append({
        "name": "platform_python",
        "label": "系统架构与 Python 独立环境",
        "status": "ok" if plat_ok else "fail",
        "state": "verified" if plat_ok else ("missing" if plat["missing_modules"] else "incompatible"),
        "detail": (
            f"macOS {plat['macos_version']} ({plat['arch']}{'/Rosetta' if plat['rosetta'] else ''}) · "
            f"Python {plat['python_version']} · {plat['ram_gb']}GB 内存 · {plat['verified_platform_note']}"
            if plat_ok
            else "；".join(plat_issues)
        ),
        "fix": "" if plat_ok else "重新运行 deploy/install.sh 建立 Python 3.11 独立运行环境",
        "repair_action": "",
    })

    disk_gb = float(plat["disk_free_gb"] or 0.0)
    disk_status = "ok" if disk_gb >= 3.0 else ("warn" if disk_gb >= 1.5 else "fail")
    checks.append({
        "name": "disk_space",
        "label": "本机可用磁盘空间",
        "status": disk_status,
        "state": "verified" if disk_status == "ok" else "incompatible",
        "detail": f"当前可用 {disk_gb:.2f} GB（推荐保留 >= 3.0 GB 以支持长直播转写与多版本渲染）",
        "fix": "" if disk_status == "ok" else "请清理磁盘空间或导出后归档旧成片，确保至少保留 1.5–3.0 GB",
        "repair_action": "",
    })

    # 2. FFmpeg & FFprobe
    ff_ok, ff_msg = _check_cmd("ffmpeg")
    checks.append({
        "name": "ffmpeg",
        "label": "FFmpeg 音视频引擎",
        "status": "ok" if ff_ok else "fail",
        "state": "verified" if ff_ok else "missing",
        "detail": ff_msg,
        "fix": "" if ff_ok else "运行 brew install ffmpeg 安装音视频引擎",
        "repair_action": "" if ff_ok else "ffmpeg",
    })

    fp_ok, fp_msg = _check_cmd("ffprobe")
    checks.append({
        "name": "ffprobe",
        "label": "FFprobe 媒体检测",
        "status": "ok" if fp_ok else "fail",
        "state": "verified" if fp_ok else "missing",
        "detail": fp_msg,
        "fix": "" if fp_ok else "运行 brew install ffmpeg 安装 FFprobe",
        "repair_action": "" if fp_ok else "ffmpeg",
    })

    # 3. Prebuilt frontend dist
    dist_idx = REPO_ROOT / "studio" / "web" / "dist" / "index.html"
    dist_js = list((REPO_ROOT / "studio" / "web" / "dist" / "assets").glob("*.js")) if (REPO_ROOT / "studio" / "web" / "dist" / "assets").is_dir() else []
    dist_ok = dist_idx.is_file() and len(dist_js) > 0
    checks.append({
        "name": "frontend_dist",
        "label": "前端正式构建产物",
        "status": "ok" if dist_ok else "fail",
        "state": "verified" if dist_ok else "missing",
        "detail": f"已就绪 ({len(dist_js)} 个正式 JS bundle)" if dist_ok else f"缺少正式构建产物 ({dist_idx})",
        "fix": "" if dist_ok else "请从 GitHub Release 正式安装包安装（无需 Node/npm）",
        "repair_action": "",
    })

    # 4. Whisper offline capability + Local render/font capability
    hf_dir = get_hf_cache_dir()
    stamp = load_readiness_stamp()
    stamp_fresh = is_stamp_fresh(stamp, hf_dir)
    do_deep = bool(full or runtime_gate)

    wh_res: dict[str, Any]
    ren_res: dict[str, Any]
    if do_deep:
        if skip_whisper:
            wh_res = {"state": "unverified", "ok": True, "detail": "已按 --skip-whisper 参数跳过离线模型实测（首次转写/制作前仍需补齐）"}
        else:
            wh_res = verify_whisper_offline_real(hf_dir)
        ren_res = verify_local_render_real()
        if not skip_whisper and wh_res.get("ok") and ren_res.get("ok"):
            save_readiness_stamp({"whisper_offline": wh_res, "local_render": ren_res}, hf_dir)
    else:
        wh_cache = inspect_whisper_cache(hf_dir)
        if not wh_cache["ok"]:
            wh_res = {"state": wh_cache["state"], "ok": False, "detail": wh_cache["detail"]}
        elif stamp_fresh and isinstance((stamp or {}).get("capabilities", {}).get("whisper_offline"), dict):
            wh_res = dict(stamp["capabilities"]["whisper_offline"])
        else:
            wh_res = {"state": "unverified", "ok": True, "detail": f"{wh_cache['detail']}（尚未运行实测转写，建议点「运行完整能力自检」）"}

        if stamp_fresh and isinstance((stamp or {}).get("capabilities", {}).get("local_render"), dict):
            ren_res = dict(stamp["capabilities"]["local_render"])
        else:
            ren_res = {"state": "unverified", "ok": bool(ff_ok), "detail": "FFmpeg 已找到（尚未运行本地渲染与中文字体实测，建议点「运行完整能力自检」）" if ff_ok else "缺少 FFmpeg，无法渲染"}

    wh_status = "ok" if (wh_res.get("ok") and wh_res.get("state") in ("verified", "unverified")) else "fail"
    if not do_deep and wh_res.get("state") == "unverified":
        wh_status = "warn"
    checks.append({
        "name": "whisper_model",
        "label": "Whisper 离线语音识别与字幕对齐",
        "status": wh_status,
        "state": str(wh_res.get("state") or ("verified" if wh_res.get("ok") else "missing")),
        "detail": str(wh_res.get("detail") or ""),
        "fix": "" if wh_status == "ok" else ("运行 deploy/doctor.py --repair whisper 自动下载/修复并离线实测" if not wh_res.get("ok") else "运行 deploy/doctor.py --full 完成一次离线实测验证"),
        "repair_action": "" if wh_status == "ok" else ("whisper" if not wh_res.get("ok") else "full_verify"),
    })

    ren_status = "ok" if (ren_res.get("ok") and ren_res.get("state") == "verified") else ("warn" if (not do_deep and ren_res.get("state") == "unverified" and ren_res.get("ok")) else "fail")
    checks.append({
        "name": "local_render",
        "label": "本地视频编码、中文字体与信息卡渲染",
        "status": ren_status,
        "state": str(ren_res.get("state") or ("verified" if ren_res.get("ok") else "incompatible")),
        "detail": str(ren_res.get("detail") or ""),
        "fix": "" if ren_status == "ok" else "运行 deploy/doctor.py --full 验证 FFmpeg H.264/AAC 与简体中文字体渲染",
        "repair_action": "" if ren_status == "ok" else "full_verify",
    })

    # In --runtime-gate mode, stop here (we only gate local runtime readiness, NOT customer assets/keys/running server)
    if not runtime_gate:
        checks.extend(inspect_assets_deep(profile, check_ffprobe=bool(fp_ok)))
        checks.extend(_check_providers(profile, settings, check_network=check_network))

        # Service status check
        svc_status = "warn"
        svc_state = "unverified"
        svc_detail = f"本地服务当前未启动 (http://127.0.0.1:{port})"
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/video/health", timeout=3) as resp:
                hd = json.loads(resp.read().decode("utf-8"))
            if hd.get("ok"):
                svc_status = "ok"
                svc_state = "verified"
                tot_jobs = int(hd.get("active_total_jobs") if hd.get("active_total_jobs") is not None else (hd.get("active_production_jobs") or 0))
                svc_detail = f"服务运行正常 · v{hd.get('version')} · 进行中任务 {tot_jobs} 个"
        except Exception:
            pass
        checks.append({
            "name": "service_health",
            "label": "工作台服务状态",
            "status": svc_status,
            "state": svc_state,
            "detail": svc_detail,
            "fix": "" if svc_status == "ok" else "双击「启动数字人口播工作台.command」或运行 deploy/start.sh",
            "repair_action": "",
        })

    fail_cnt = sum(1 for c in checks if c["status"] == "fail")
    warn_cnt = sum(1 for c in checks if c["status"] == "warn")
    runtime_names = {"platform_python", "disk_space", "ffmpeg", "ffprobe", "frontend_dist", "whisper_model", "local_render"}
    runtime_ready = all(c["status"] != "fail" for c in checks if c["name"] in runtime_names)

    return {
        "ok": fail_cnt == 0,
        "runtime_ready": runtime_ready,
        "mode": "runtime_gate" if runtime_gate else ("full" if full else "fast"),
        "version": get_app_version(),
        "standalone_mode": is_standalone_mode(),
        "platform": plat,
        "app_dir": str(REPO_ROOT),
        "data_dir": str(get_data_dir() or REPO_ROOT),
        "assets_dir": str(get_assets_root()),
        "runs_dir": str(get_runs_root()),
        "lipsync_provider": str(profile.get("lipsync_provider") or "wavespeed"),
        "summary": {"total": len(checks), "fail": fail_cnt, "warn": warn_cnt},
        "checks": checks,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Digital Human Studio self-check, capability gate & safe auto-repair")
    ap.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    ap.add_argument("--fast", action="store_true", help="Run fast readiness check (default)")
    ap.add_argument("--full", action="store_true", help="Run full real offline Whisper + FFmpeg + Chinese font/card render verification")
    ap.add_argument("--runtime-gate", action="store_true", help="Run local runtime capability gate for install/upgrade")
    ap.add_argument("--skip-whisper", action="store_true", help="Skip Whisper inference check during --runtime-gate")
    ap.add_argument("--check-network", action="store_true", help="Also run free read-only API connectivity checks")
    ap.add_argument("--repair", default=None, help="Run safe repair action: whisper | broll_paths | full_verify | ffmpeg")
    ap.add_argument("--port", type=int, default=int(os.environ.get("DSH_PORT", "8790")))
    args = ap.parse_args()

    if args.repair:
        res = repair_environment(args.repair)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            icon = "[OK]" if res.get("ok") else "[FAIL]"
            print(f"{icon} 修复 ({args.repair}): {res.get('message')}")
            if res.get("command"):
                print(f"       建议命令: {res['command']}")
        sys.exit(0 if res.get("ok") else 1)

    rep = run_doctor(
        check_network=args.check_network,
        full=args.full,
        runtime_gate=args.runtime_gate,
        skip_whisper=args.skip_whisper,
        port=args.port,
    )
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        mode_zh = {"fast": "快速自检", "full": "完整能力实测", "runtime_gate": "运行环境门禁"}.get(rep["mode"], rep["mode"])
        print(f"=== 数字人口播工作台自检报告 (v{rep['version']} · {mode_zh}) ===")
        print(f"程序目录: {rep['app_dir']}")
        print(f"数据目录: {rep['data_dir']}")
        print(f"口型引擎: {rep['lipsync_provider']}")
        print("")
        icons = {"ok": "[PASS]", "warn": "[WARN]", "fail": "[FAIL]"}
        for c in rep["checks"]:
            st_tag = c.get("state") or ""
            print(f"{icons.get(c['status'], '[INFO]')} {c['label']} ({st_tag}): {c['detail']}")
            if c["status"] != "ok" and c.get("fix"):
                print(f"       -> 建议处理: {c['fix']}")
        print("")
        s = rep["summary"]
        print(f"汇总: 共 {s['total']} 项 · 失败 {s['fail']} 项 · 提醒 {s['warn']} 项")
    sys.exit(0 if rep["ok"] else 1)


if __name__ == "__main__":
    main()
