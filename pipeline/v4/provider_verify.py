#!/usr/bin/env python3
"""Provider Catalog, Key Sanitization, Atomic 0600 Storage, Live Free Read-Only Verification & Status Cache.

Shared by studio/server.py and deploy/doctor.py so Web UI, CLI, and Customer Agents follow
identical validation rules, never leak secrets, and never blindly overwrite valid keys.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .runtime_paths import (
    PROVIDER_ENV_KEYS,
    get_provider_secret_write_path,
    get_provider_status_cache_path,
    read_provider_key_with_source,
    sanitize_secret_text,
    strip_broken_socks_proxy_env,
)

# Verified official portal URLs (all checked HTTP 200 / official login redirect on 2026-12-15)
PROVIDER_CATALOG: dict[str, dict[str, Any]] = {
    "atlascloud": {
        "id": "atlascloud",
        "name": "Atlas Cloud",
        "role_label": "主写稿与母料分析",
        "env_key": "ATLASCLOUD_API_KEY",
        "console_url": "https://www.atlascloud.ai/console/api-keys",
        "billing_url": "https://www.atlascloud.ai/console/billing",
        "click_steps": [
            "点击右侧「前往获取密钥」登录 Atlas Cloud 控制台",
            "在左侧进入 API Keys（勿进入 Management API Keys），点击 Create API Key",
            "复制生成的完整 Model API Key 字符串并粘贴到下方",
        ],
        "copy_field": "生成的 Model API Key 完整字符串（通常以 apikey- 开头）",
        "not_this": "不是 Google Gemini 官方 Key（AIza 开头），也不是管理密钥（mgmt-）、Key ID（ak_）、登录密码、网址或 Bearer 请求头",
        "region_note": "用于主写稿（Gemini 3.7 Flash / GPT-6.2 Sol）；如暂未注册，也可一键切换 DeepSeek 先行写稿",
        "placeholder": "粘贴 Atlas Cloud API Key（验证通过后再保存）",
        "key_type_label": "API Key（接口密钥）",
    },
    "deepseek": {
        "id": "deepseek",
        "name": "DeepSeek 官方",
        "role_label": "划词精修 / 返工指令 / 备用写稿",
        "env_key": "DEEPSEEK_API_KEY",
        "console_url": "https://platform.deepseek.com/api_keys",
        "billing_url": "https://platform.deepseek.com/top_up",
        "click_steps": [
            "点击右侧「前往获取密钥」登录 DeepSeek 开放平台",
            "在左侧「API keys」点击「创建 API key」",
            "弹窗仅显示一次，立即点复制并粘贴到下方（建议先充值 ¥10）",
        ],
        "copy_field": "以 sk- 开头的 DeepSeek 官方 API Key",
        "not_this": "不是登录密码，不是第三方中转站 Key（本工作台直连官方 api.deepseek.com）",
        "region_note": "中国国内直连，单条精修费用不到 ¥0.05，建议务必配置",
        "placeholder": "粘贴 DeepSeek 官方 API Key（通常以 sk- 开头）",
        "key_type_label": "API Key（官方密钥）",
    },
    "minimax": {
        "id": "minimax",
        "name": "MiniMax 语音合成",
        "role_label": "AI 配音（必配）",
        "env_key": "MINIMAX_API_KEY",
        "console_url": "https://platform.minimax.cn/console/keys",
        "billing_url": "https://platform.minimax.cn/console/recharge-records",
        "click_steps": [
            "点击右侧「前往获取密钥」登录 MiniMax 中国国内开放平台（platform.minimax.cn / minimaxi.com 均属国内官方站）",
            "在「接口密钥 / API Keys」页点击创建「按量付费接口密钥」（勿选 Coding Plan 编程套餐密钥）",
            "复制接口密钥粘贴到下方，再核对下方的音色 ID（voice_id）",
        ],
        "copy_field": "按量付费接口密钥（API Key）完整字符串",
        "not_this": "不是 Coding Plan 编程套餐密钥（sk-cp- 开头，无法调用语音合成），不是国际站 minimax.io 的 Key，也不是 Group ID 或音色 ID（voice_id）",
        "region_note": "仅支持中国国内站（platform.minimax.cn / api.minimaxi.com）；克隆音色只能由所属账号调用；官方无免费余额接口，请在控制台确认余额",
        "placeholder": "粘贴 MiniMax 国内站按量付费接口密钥",
        "key_type_label": "按量付费接口密钥（非 sk-cp- / voice_id）",
    },
    "wavespeed": {
        "id": "wavespeed",
        "name": "WaveSpeedAI",
        "role_label": "人物对口型（推荐 · 速度快）",
        "env_key": "WAVESPEED_API_KEY",
        "console_url": "https://wavespeed.ai/accesskey",
        "billing_url": "https://wavespeed.ai/top-up",
        "click_steps": [
            "点击右侧「前往获取密钥」登录 WaveSpeedAI",
            "在 Access Keys 页面点击 Create API Key",
            "复制生成的 API Key 粘贴到下方（支持支付宝充值）",
        ],
        "copy_field": "Access Keys 页面生成的 API Key",
        "not_this": "不是模型路径（wavespeed-ai/latentsync），也不是账号密码或订单号",
        "region_note": "官方 Serverless LatentSync，几乎免排队；短片口型约 ¥2.1–2.4（全流程约 ¥2.5–2.7），中片口型约 ¥3.5（全流程约 ¥3.6–4.4）",
        "placeholder": "粘贴 WaveSpeedAI API Key",
        "key_type_label": "Access Key（API 密钥）",
    },
    "runninghub": {
        "id": "runninghub",
        "name": "RunningHub",
        "role_label": "人物对口型（低成本 / 老客户兼容）",
        "env_key": "RUNNINGHUB_API_KEY",
        "console_url": "https://www.runninghub.cn/call-api",
        "billing_url": "https://www.runninghub.cn/",
        "click_steps": [
            "点击右侧「前往获取密钥」登录 RunningHub 官网",
            "进入「API 调用」页面查看或生成 32 位 API Key（消费级会员 Key 扣 RH 币、企业级共享 Key 扣钱包现金，两者均支持）",
            "只复制 API Key 粘贴到下方（工作流 ID 已自动内置，无需填写）",
        ],
        "copy_field": "API 调用页面中的 32 位 API Key",
        "not_this": "不是工作流 / 应用 ID（1979966169551638530），也不是完整网页 URL 或账号密码",
        "region_note": "短片口型约 ¥0.8–1.1（全流程约 ¥1.1–1.5）；老客户升级后自动保留此引擎，不会静默切换",
        "placeholder": "粘贴 RunningHub 32 位 API Key",
        "key_type_label": "API Key（非工作流 ID）",
    },
}


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def key_fingerprint(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:12]


def mask_key(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 10:
        return val[:2] + "••••" + val[-2:] if len(val) >= 4 else "••••"
    return val[:4] + "••••••" + val[-4:]


def _urllib_opener_no_socks() -> urllib.request.OpenerDirector:
    """Create an opener ignoring ALL_PROXY/all_proxy SOCKS vars while respecting HTTP(S) proxy if explicitly set."""
    clean_env = strip_broken_socks_proxy_env()
    proxies: dict[str, str] = {}
    for proto in ("http", "https"):
        v = clean_env.get(f"{proto}_proxy") or clean_env.get(f"{proto.upper()}_PROXY")
        if v and not v.lower().startswith("socks"):
            proxies[proto] = v
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies))


def _http_json(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    timeout: int = 12,
    secrets_to_redact: list[str] | None = None,
) -> tuple[int, dict[str, Any] | None, str]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    opener = _urllib_opener_no_socks()
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(raw), raw
            except Exception:
                return resp.status, None, raw
    except urllib.error.HTTPError as e:
        raw = ""
        try:
            raw = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        parsed = None
        try:
            parsed = json.loads(raw)
        except Exception:
            pass
        return e.code, parsed, sanitize_secret_text(raw, secrets_to_redact)
    except Exception as e:
        raise RuntimeError(sanitize_secret_text(str(e), secrets_to_redact)) from None


def sanitize_and_validate_key_input(
    provider_id: str,
    raw_value: str,
    known_voice_id: str = "",
    known_webapp_id: str = "",
) -> dict[str, Any]:
    """Validate & safely normalize pasted API key input before verification or storage.

    Blocks dotenv injection (newlines/NUL/control chars), URLs, JSON blocks, curl commands,
    and obvious field mix-ups (voice_id, webapp_id, Gemini AIza key in Atlas).
    Never uses a prefix as sole proof of validity — live service verification still runs next.
    """
    pid = (provider_id or "").strip().lower()
    if pid not in PROVIDER_ENV_KEYS:
        return {"ok": False, "error": f"不支持的服务商：{provider_id}"}

    if raw_value is None:
        return {"ok": False, "error": "密钥内容不能为空"}

    raw = str(raw_value)
    # 1. Hard block NUL bytes and control characters (other than whitespace before strip)
    if "\x00" in raw:
        return {"ok": False, "error": "输入包含非法空字符，请重新从服务商控制台复制纯密钥。"}

    stripped = raw.strip()
    if not stripped:
        return {"ok": False, "error": "密钥内容不能为空"}

    # 2. Hard block multi-line content (prevents dotenv newline injection!)
    if "\n" in stripped or "\r" in stripped:
        return {
            "ok": False,
            "error": "检测到多行文本或换行符（可能误复制了整段代码或配置文件），请只复制单行纯 API Key。",
        }

    normalized_notes: list[str] = []
    val = stripped

    # 3. Reject curl commands / JSON / full URLs explicitly with human guidance
    if re.match(r"^curl\s+", val, flags=re.I) or " -H " in val or " --header " in val:
        return {"ok": False, "error": "你粘贴的是整段 curl 请求命令，请只复制里面的密钥字符串。"}
    if (val.startswith("{") and val.endswith("}")) or (val.startswith("[") and val.endswith("]")):
        return {"ok": False, "error": "你粘贴的是 JSON 格式文本，请只复制引号里面的纯密钥值。"}
    if re.match(r"^https?://", val, flags=re.I) or "api.minimaxi.com" in val or "api.deepseek.com" in val or "runninghub.cn/" in val:
        return {"ok": False, "error": "你粘贴的是接口或网页地址（URL），请打开控制台复制生成的 API Key 字符串。"}

    # 4. Safe auto-normalization for common harmless copy artifacts (with explicit notice)
    # Strip leading "export KEY=..." or "KEY=..." on a single clean line
    env_match = re.match(r"^(?:export\s+)?([A-Z0-9_]{3,40})\s*=\s*(.+)$", val)
    if env_match:
        lhs, rhs = env_match.group(1), env_match.group(2).strip()
        expected_env = PROVIDER_ENV_KEYS[pid]
        env_to_pid = {v: k for k, v in PROVIDER_ENV_KEYS.items()}
        if lhs in env_to_pid and lhs != expected_env:
            other_pid = env_to_pid[lhs]
            other_name = PROVIDER_CATALOG.get(other_pid, {}).get("name", other_pid)
            return {
                "ok": False,
                "error": f"你粘贴的是 {other_name} 的配置行（{lhs}=...），放错了位置。请将其粘贴到「{other_name}」卡片中。",
            }
        if lhs == expected_env or lhs.endswith("_KEY") or lhs.endswith("_TOKEN"):
            val = rhs
            normalized_notes.append(f"已自动提取 `{lhs}=` 后面的密钥内容")
        else:
            return {"ok": False, "error": f"检测到环境变量赋值（{lhs}=...），请确认这是正确的密钥并只粘贴等号后面的值。"}

    def _strip_wrapping_quotes(s: str) -> tuple[str, bool]:
        if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
            return s[1:-1].strip(), True
        return s, False

    val, q1 = _strip_wrapping_quotes(val)
    if q1:
        normalized_notes.append("已自动去掉首尾引号")

    # Strip leading "Bearer " or "Authorization: Bearer "
    bearer_m = re.match(r"^(?:Authorization\s*:\s*)?Bearer\s+(.+)$", val, flags=re.I)
    if bearer_m:
        val = bearer_m.group(1).strip()
        normalized_notes.append("已自动去掉前面的 Bearer 前缀")
        val, q2 = _strip_wrapping_quotes(val)
        if q2 and "已自动去掉首尾引号" not in normalized_notes:
            normalized_notes.append("已自动去掉首尾引号")

    # 5. Final strict character-set & length safety checks (guarantees zero dotenv/header injection)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in val):
        return {"ok": False, "error": "密钥中包含不可见控制字符，请重新复制纯密钥。"}
    if any(ch.isspace() for ch in val):
        return {"ok": False, "error": "密钥中间包含空格，请检查是否误复制了多余文字或两个密钥。"}
    if any(ch in ('"', "'", "`", ";", "#") for ch in val):
        return {"ok": False, "error": "密钥中包含非法符号（引号、分号或井号），请只复制纯 API Key 字符串。"}
    if any("\u4e00" <= ch <= "\u9fff" for ch in val):
        return {"ok": False, "error": "密钥中不应包含中文字符，请检查是否复制错了提示文字。"}
    if len(val) < 12 or len(val) > 512:
        return {"ok": False, "error": f"密钥长度异常（当前 {len(val)} 位），请检查是否完整复制了 API Key。"}

    # 6. Targeted anti-confusion guards for known non-key fields
    if known_voice_id and val == known_voice_id:
        return {"ok": False, "error": f"你填的是音色 ID（{known_voice_id}），不是接口密钥。请从控制台「接口密钥」页面复制 API Key。"}
    if pid == "minimax":
        if val.startswith("sk-cp-"):
            return {
                "ok": False,
                "error": "这是 MiniMax Coding Plan 编程套餐密钥（sk-cp- 开头），不能用于语音合成配音。请在 MiniMax 控制台创建标准「按量付费接口密钥」。",
            }
        if val.startswith("baoyan_") or (val.isdigit() and len(val) <= 22):
            return {"ok": False, "error": "这看起来像是音色 ID 或 Group ID，而不是 MiniMax 接口密钥。请前往「接口密钥」页面复制按量付费 API Key。"}
    if pid == "runninghub" and ((known_webapp_id and val == known_webapp_id) or (val.isdigit() and len(val) >= 15)):
        return {"ok": False, "error": "你填的是 RunningHub 工作流/应用 ID（纯数字），不是 API Key。请前往「API 调用」页面复制 32 位字母数字组合的 API Key。"}
    if pid == "wavespeed" and ("/" in val or "latentsync" in val.lower()):
        return {"ok": False, "error": "你填的是模型名称（如 wavespeed-ai/latentsync），不是 WaveSpeedAI API Key。请前往 Access Keys 页面复制密钥。"}
    if pid == "atlascloud":
        if val.startswith("AIza"):
            return {"ok": False, "error": "这是 Google Gemini 官方 Key（AIza 开头），不能直接用于 Atlas Cloud。请前往 atlascloud.ai 控制台申请 Atlas Cloud API Key。"}
        if val.startswith("mgmt-"):
            return {"ok": False, "error": "这是 Atlas Cloud 团队管理密钥（mgmt- 开头），不能用于模型写稿。请在左侧「API Keys」页面创建普通 Model API Key。"}
        if val.startswith("ak_"):
            return {"ok": False, "error": "你复制的是密钥编号 Key ID（ak_ 开头），不是完整密钥。请复制创建时显示的完整 API Key。"}

    return {
        "ok": True,
        "clean_key": val,
        "normalized_note": "；".join(normalized_notes),
    }


def write_provider_secret_atomic(provider_id: str, clean_key: str) -> pathlib.Path:
    """Atomically write single clean KEY=VALUE line with 0600 permissions from creation (zero TOCTOU window)."""
    pid = (provider_id or "").strip().lower()
    if pid not in PROVIDER_ENV_KEYS:
        raise ValueError(f"Unsupported provider: {provider_id}")
    if not clean_key or any(c in clean_key for c in ("\n", "\r", "\x00")):
        raise ValueError("Refusing to write unsafe key value")

    key_name = PROVIDER_ENV_KEYS[pid]
    dst = get_provider_secret_write_path(pid)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(dst.parent, 0o700)
    except Exception:
        pass

    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}")
    payload = f"{key_name}={clean_key}\n".encode("utf-8")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, dst)
    os.chmod(dst, 0o600)
    return dst


def _provider_backup_path(provider_id: str) -> pathlib.Path:
    dst = get_provider_secret_write_path(provider_id)
    return dst.with_name(f".{dst.name}.prev")


def backup_provider_secret_before_overwrite(provider_id: str) -> bool:
    """Save a 0600 backup of the previous valid secret so unverified saves can be one-click restored."""
    pid = (provider_id or "").strip().lower()
    if pid not in PROVIDER_ENV_KEYS:
        return False
    cur_key, _src = read_provider_key_with_source(pid)
    if not cur_key:
        return False
    bak = _provider_backup_path(pid)
    bak.parent.mkdir(parents=True, exist_ok=True)
    key_name = PROVIDER_ENV_KEYS[pid]
    tmp = bak.with_name(f".{bak.name}.tmp.{os.getpid()}")
    payload = f"{key_name}={cur_key}\n".encode("utf-8")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, bak)
    os.chmod(bak, 0o600)
    return True


def has_provider_secret_backup(provider_id: str) -> bool:
    pid = (provider_id or "").strip().lower()
    if pid not in PROVIDER_ENV_KEYS:
        return False
    return _provider_backup_path(pid).is_file()


def restore_provider_secret_backup(provider_id: str) -> dict[str, Any]:
    """Restore previously backed-up valid provider secret and clear unverified flag."""
    pid = (provider_id or "").strip().lower()
    if pid not in PROVIDER_ENV_KEYS:
        return {"ok": False, "message": f"不支持的服务商：{provider_id}"}
    bak = _provider_backup_path(pid)
    if not bak.is_file():
        return {"ok": False, "message": "未找到可恢复的上一有效密钥备份"}
    key_name = PROVIDER_ENV_KEYS[pid]
    restored_key = ""
    for raw in bak.read_text(encoding="utf-8", errors="ignore").splitlines():
        ln = raw.strip()
        if "=" in ln:
            k, v = ln.split("=", 1)
            if k.strip() == key_name and v.strip():
                restored_key = v.strip().strip("\"'")
                break
    if not restored_key:
        return {"ok": False, "message": "备份文件为空或已损坏"}
    write_provider_secret_atomic(pid, restored_key)
    bak.unlink(missing_ok=True)
    # Remove stale unverified status entry so cached status reflects the restored key or asks to re-verify
    p = get_provider_status_cache_path()
    if p.is_file():
        cur = load_provider_status_cache()
        if pid in cur:
            cur.pop(pid, None)
            from .common import atomic_write_json
            atomic_write_json(p, cur)
            try:
                os.chmod(p, 0o600)
            except Exception:
                pass
    return {"ok": True, "provider": pid, "restored_masked": mask_key(restored_key), "message": "已恢复上一有效密钥"}


def delete_provider_secret(provider_id: str) -> bool:
    pid = (provider_id or "").strip().lower()
    if pid not in PROVIDER_ENV_KEYS:
        return False
    dst = get_provider_secret_write_path(pid)
    _provider_backup_path(pid).unlink(missing_ok=True)
    if dst.is_file():
        dst.unlink(missing_ok=True)
        return True
    return False


def compute_provider_requirements(
    profile: dict[str, Any],
    settings: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Single source of truth for required/optional provider roles shared by server.py and doctor.py."""
    active_ls = str(profile.get("lipsync_provider") or "wavespeed").strip().lower()
    if active_ls not in ("wavespeed", "runninghub"):
        active_ls = "wavespeed"
    writer_cfg = (settings.get("models") or {}).get("script_writer") or {}
    writer_prov = str(writer_cfg.get("provider") or "atlascloud").strip().lower()
    fallback_prov = str(writer_cfg.get("fallback_provider") or "").strip().lower()
    if writer_prov not in ("atlascloud", "deepseek"):
        writer_prov = "atlascloud"

    has_writer = bool(read_provider_key_with_source(writer_prov)[0])
    has_fallback = bool(fallback_prov and read_provider_key_with_source(fallback_prov)[0])

    reqs: dict[str, dict[str, Any]] = {}
    for pid in ("atlascloud", "deepseek", "minimax", "wavespeed", "runninghub"):
        is_required = False
        can_switch_to_deepseek = False
        if pid == "minimax":
            is_required = True
            badge = "必配 · 配音"
        elif pid == active_ls:
            is_required = True
            badge = "必配 · 当前口型引擎"
        elif pid in ("wavespeed", "runninghub"):
            is_required = False
            badge = "可选 · 备用口型"
        elif pid == writer_prov:
            if not has_writer and has_fallback and fallback_prov == "deepseek" and pid == "atlascloud":
                # DeepSeek is already configured as fallback; let user either use DeepSeek or add Atlas
                is_required = False
                badge = "可选 · 已用 DeepSeek 写稿"
                can_switch_to_deepseek = True
            else:
                is_required = True
                badge = "必配 · 当前写稿"
        elif pid == "deepseek":
            is_required = False
            badge = "推荐 · 精修/备用写稿"
        else:
            is_required = False
            badge = "可选 · 高级写稿模型"
        reqs[pid] = {
            "required": is_required,
            "requirement_badge": badge,
            "active_lipsync": active_ls,
            "writer_provider": writer_prov,
            "can_switch_to_deepseek": can_switch_to_deepseek,
        }
    return reqs


def compute_provider_config_fingerprint(
    provider_id: str,
    key_val: str,
    profile: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    voice_id_override: str | None = None,
) -> str:
    """Bind provider cache validity to both the key AND active dependent resource (voice_id / model / webapp_id)."""
    kfp = key_fingerprint(key_val)
    if not kfp:
        return ""
    pid = (provider_id or "").strip().lower()
    ctx = ""
    try:
        from .common import load_profile, load_voice_preset
        from .studio_config import load_studio_settings

        prof = profile if profile is not None else load_profile()
        st = settings if settings is not None else load_studio_settings()
        if pid == "minimax":
            vp = load_voice_preset(prof)
            vid = (voice_id_override if voice_id_override is not None else str(vp.get("voice_id") or "")).strip()
            ctx = f"voice={vid}"
        elif pid == "atlascloud":
            wcfg = (st.get("models") or {}).get("script_writer") or {}
            wprov = str(wcfg.get("provider") or "atlascloud").strip().lower()
            wmod = str(wcfg.get("model") or "google/gemini-3.7-flash").strip() if wprov == "atlascloud" else "google/gemini-3.7-flash"
            ctx = f"model={wmod}"
        elif pid == "deepseek":
            wcfg = (st.get("models") or {}).get("script_writer") or {}
            rcfg = (st.get("models") or {}).get("rework_compiler") or {}
            wmod = str(wcfg.get("model") or "deepseek-flash").strip() if str(wcfg.get("provider") or "").lower() == "deepseek" else ""
            rmod = str(rcfg.get("model") or "deepseek-flash").strip()
            ctx = f"models={wmod}|{rmod}"
        elif pid == "runninghub":
            wid = str((prof.get("runninghub") or {}).get("webapp_id") or "").strip()
            ctx = f"webapp={wid}"
        elif pid == "wavespeed":
            wslug = str((prof.get("wavespeed") or {}).get("model") or "wavespeed-ai/latentsync").strip()
            ctx = f"model={wslug}"
    except Exception:
        ctx = ""
    return hashlib.sha256(f"{pid}:{kfp}:{ctx}".encode("utf-8")).hexdigest()[:16]


def load_provider_status_cache() -> dict[str, dict[str, Any]]:
    p = get_provider_status_cache_path()
    if not p.is_file():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_provider_status_entry(
    provider_id: str,
    entry: dict[str, Any],
    key_val: str,
    profile: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    voice_id_override: str | None = None,
) -> None:
    from .common import atomic_write_json

    p = get_provider_status_cache_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    cur = load_provider_status_cache()
    cfg_fp = compute_provider_config_fingerprint(
        provider_id,
        key_val,
        profile=profile,
        settings=settings,
        voice_id_override=voice_id_override,
    )
    safe_entry = {
        "status_code": entry.get("status_code") or ("ok" if entry.get("ok") else "auth_failed"),
        "ok": bool(entry.get("ok")),
        "message": sanitize_secret_text(str(entry.get("message") or ""), [key_val]),
        "next_step": sanitize_secret_text(str(entry.get("next_step") or ""), [key_val]),
        "balance_cny": entry.get("balance_cny"),
        "balance_usd": entry.get("balance_usd"),
        "balance_coins": entry.get("balance_coins"),
        "saved_unverified": bool(entry.get("saved_unverified", False)),
        "has_previous_backup": has_provider_secret_backup(provider_id),
        "verified_at": _utc_now_iso(),
        "key_fingerprint": key_fingerprint(key_val),
        "config_fingerprint": cfg_fp,
    }
    cur[provider_id] = safe_entry
    atomic_write_json(p, cur)
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass


def get_cached_provider_status(
    provider_id: str,
    current_key: str,
    profile: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    voice_id_override: str | None = None,
) -> dict[str, Any]:
    if not current_key:
        return {
            "status_code": "unconfigured",
            "ok": False,
            "message": "尚未配置密钥",
            "next_step": "点击「前往获取密钥」申请并验证保存",
            "has_previous_backup": has_provider_secret_backup(provider_id),
        }
    cache = load_provider_status_cache()
    rec = cache.get(provider_id)
    kfp = key_fingerprint(current_key)
    cfg_fp = compute_provider_config_fingerprint(
        provider_id,
        current_key,
        profile=profile,
        settings=settings,
        voice_id_override=voice_id_override,
    )
    if not isinstance(rec, dict) or rec.get("key_fingerprint") != kfp:
        return {
            "status_code": "unverified",
            "ok": False,
            "message": "已配置密钥（尚未验证连通性）",
            "next_step": "点击卡片右侧验证按钮确认密钥、模型与余额可用",
            "has_previous_backup": has_provider_secret_backup(provider_id),
            "never_tested": True,
        }
    # If dependent config (e.g. voice_id or writer model) changed since last verification, invalidate cached ok!
    rec_cfg_fp = rec.get("config_fingerprint")
    if rec_cfg_fp and cfg_fp and rec_cfg_fp != cfg_fp:
        changed_hint = "音色 ID 已更换" if provider_id == "minimax" else "所选模型/配置已变更"
        return {
            "status_code": "unverified",
            "ok": False,
            "message": f"{changed_hint}，需重新验证生效",
            "next_step": "点击卡片右侧验证按钮核验新配置在本账号下是否可用",
            "config_changed": True,
            "has_previous_backup": has_provider_secret_backup(provider_id),
        }
    out = dict(rec)
    out["has_previous_backup"] = has_provider_secret_backup(provider_id)
    return out


def verify_provider_key_live(
    provider_id: str,
    candidate_key: str | None = None,
    profile: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    voice_id_override: str | None = None,
    persist_status: bool = False,
) -> dict[str, Any]:
    """Run free read-only live verification of an API provider key (candidate in memory OR saved key).

    Verifies authentication, active model/voice/workflow availability, and account balance where
    officially supported. Never leaks raw keys in any response or error string.
    """
    from .common import load_profile, load_voice_preset
    from .studio_config import load_studio_settings

    pid = (provider_id or "").strip().lower()
    if pid not in PROVIDER_ENV_KEYS:
        return {"ok": False, "provider": pid, "status_code": "auth_failed", "message": f"未知服务商：{provider_id}", "next_step": ""}

    prof = profile or load_profile()
    st = settings or load_studio_settings()
    vp = load_voice_preset(prof)
    voice_id = (voice_id_override or str(vp.get("voice_id") or "")).strip()
    webapp_id = str((prof.get("runninghub") or {}).get("webapp_id") or "").strip()

    if candidate_key is not None:
        val_res = sanitize_and_validate_key_input(pid, candidate_key, known_voice_id=voice_id, known_webapp_id=webapp_id)
        if not val_res["ok"]:
            return {
                "ok": False,
                "provider": pid,
                "status_code": "format_error",
                "message": val_res["error"],
                "next_step": PROVIDER_CATALOG[pid]["not_this"],
            }
        key = val_res["clean_key"]
        norm_note = val_res.get("normalized_note") or ""
    else:
        key, _src = read_provider_key_with_source(pid)
        norm_note = ""
        if not key:
            return {
                "ok": False,
                "provider": pid,
                "status_code": "unconfigured",
                "message": f"尚未配置 {PROVIDER_CATALOG[pid]['name']} 密钥",
                "next_step": f"请先打开 {PROVIDER_CATALOG[pid]['console_url']} 获取密钥并粘贴验证",
            }
        val_res = sanitize_and_validate_key_input(pid, key, known_voice_id=voice_id, known_webapp_id=webapp_id)
        if not val_res["ok"]:
            return {
                "ok": False,
                "provider": pid,
                "status_code": "format_error",
                "message": val_res["error"],
                "next_step": "请重新复制正确的 API Key 并点击「验证并保存」",
            }
        key = val_res["clean_key"]

    result: dict[str, Any]
    try:
        if pid == "atlascloud":
            code, data, raw = _http_json(
                "https://api.atlascloud.ai/v1/models",
                method="GET",
                headers={"Authorization": f"Bearer {key}", "User-Agent": "DigitalHumanStudio/1.1"},
                timeout=12,
                secrets_to_redact=[key],
            )
            if code in (401, 403):
                result = {
                    "ok": False,
                    "provider": pid,
                    "status_code": "auth_failed" if code == 401 else "permission_denied",
                    "message": "Atlas Cloud 密钥无效或已被禁用" if code == 401 else "Atlas Cloud 密钥权限不足",
                    "next_step": "请前往 atlascloud.ai 控制台重新创建并复制 API Key（注意不要填成 Google Gemini 官方 Key）",
                }
            elif code != 200 or not isinstance(data, dict):
                result = {
                    "ok": False,
                    "provider": pid,
                    "status_code": "network_error",
                    "message": f"Atlas Cloud 服务返回异常（HTTP {code}）",
                    "next_step": "请稍后重试，或检查网络连接是否可访问 atlascloud.ai",
                }
            else:
                models = [str(m.get("id") or "") for m in (data.get("data") or []) if isinstance(m, dict)]
                writer_cfg = (st.get("models") or {}).get("script_writer") or {}
                writer_prov = str(writer_cfg.get("provider") or "atlascloud").strip().lower()
                # Always verify an actual Atlas Cloud model (never check or display a DeepSeek model slug here!)
                target_model = (
                    str(writer_cfg.get("model") or "google/gemini-3.7-flash").strip()
                    if writer_prov == "atlascloud"
                    else "google/gemini-3.7-flash"
                )
                model_found = (not models) or (target_model in models)
                # Best-effort read-only balance probe
                bal_usd = None
                try:
                    bcode, bdata, _ = _http_json(
                        "https://api.atlascloud.ai/public/v1/balance",
                        method="GET",
                        headers={"Authorization": f"Bearer {key}", "User-Agent": "DigitalHumanStudio/1.1"},
                        timeout=8,
                        secrets_to_redact=[key],
                    )
                    if bcode == 200 and isinstance(bdata, dict):
                        bd = bdata.get("data") if isinstance(bdata.get("data"), dict) else bdata
                        for bk in ("balance", "credit", "credits", "remaining_balance"):
                            if bd.get(bk) is not None:
                                bal_usd = float(bd[bk])
                                break
                except Exception:
                    bal_usd = None

                if not model_found:
                    result = {
                        "ok": False,
                        "provider": pid,
                        "status_code": "model_or_resource_unavailable",
                        "message": f"密钥鉴权通过，但当前写稿模型「{target_model}」不在可用列表中",
                        "next_step": "请在下方「写稿模型」切换为其他可用模型，或确认 Atlas Cloud 账号权限",
                    }
                elif bal_usd is not None and bal_usd <= 0.0:
                    result = {
                        "ok": False,
                        "provider": pid,
                        "status_code": "insufficient_balance",
                        "balance_usd": round(bal_usd, 4),
                        "balance_cny": round(bal_usd * 7.25, 2),
                        "message": f"密钥有效，但 Atlas Cloud 余额为 ${bal_usd:.2f}（余额不足，无法写稿）",
                        "next_step": "请先前往 Atlas Cloud 账单页面充值后再验证",
                    }
                else:
                    bal_txt = f" · 余额 ${bal_usd:.2f}（约 ¥{bal_usd * 7.25:.2f}）" if bal_usd is not None else " · 余额以控制台为准"
                    result = {
                        "ok": True,
                        "provider": pid,
                        "status_code": "ok",
                        "balance_usd": round(bal_usd, 4) if bal_usd is not None else None,
                        "balance_cny": round(bal_usd * 7.25, 2) if bal_usd is not None else None,
                        "message": f"连通正常 · 已核验写稿模型 {target_model} 可用（共 {len(models)} 个模型）{bal_txt}",
                        "next_step": "",
                    }

        elif pid == "deepseek":
            bcode, bdata, braw = _http_json(
                "https://api.deepseek.com/user/balance",
                method="GET",
                headers={"Authorization": f"Bearer {key}"},
                timeout=12,
                secrets_to_redact=[key],
            )
            if bcode in (401, 403):
                result = {
                    "ok": False,
                    "provider": pid,
                    "status_code": "auth_failed" if bcode == 401 else "permission_denied",
                    "message": "DeepSeek 官方密钥无效或已失效",
                    "next_step": "请前往 platform.deepseek.com/api_keys 重新创建并复制官方 sk- 密钥（不支持第三方中转 Key）",
                }
            elif bcode != 200 or not isinstance(bdata, dict):
                result = {
                    "ok": False,
                    "provider": pid,
                    "status_code": "network_error",
                    "message": f"DeepSeek 服务返回异常（HTTP {bcode}）",
                    "next_step": "请检查网络后重试",
                }
            else:
                is_avail = bool(bdata.get("is_available", False))
                infos = bdata.get("balance_infos") or []
                total_cny = 0.0
                bal_parts: list[str] = []
                for b in infos:
                    if not isinstance(b, dict):
                        continue
                    cur = str(b.get("currency") or "CNY").upper()
                    amt = float(b.get("total_balance") or 0.0)
                    bal_parts.append(f"{amt:.2f} {cur}")
                    if cur == "CNY":
                        total_cny += amt
                    elif cur == "USD":
                        total_cny += amt * 7.25
                bal_str = " / ".join(bal_parts) or "0.00 CNY"

                # Also verify all actually configured DeepSeek models exist in /models (no false-positive chat fallback)
                mcode, mdata, _ = _http_json(
                    "https://api.deepseek.com/models",
                    method="GET",
                    headers={"Authorization": f"Bearer {key}"},
                    timeout=10,
                    secrets_to_redact=[key],
                )
                model_ids = [str(m.get("id") or "") for m in ((mdata or {}).get("data") or []) if isinstance(m, dict)] if mcode == 200 else []
                models_cfg = st.get("models") or {}
                need_models: list[str] = []
                for r_key in ("rework_compiler", "script_selection_rewrite", "script_writer", "topic_miner"):
                    rc = models_cfg.get(r_key) or {}
                    if str(rc.get("provider") or "").lower() == "deepseek" and rc.get("model"):
                        mm = str(rc["model"]).strip()
                        if mm not in need_models:
                            need_models.append(mm)
                if not need_models:
                    need_models = ["deepseek-flash"]
                missing_models = [m for m in need_models if model_ids and m not in model_ids]
                if not is_avail or total_cny <= 0.0:
                    result = {
                        "ok": False,
                        "provider": pid,
                        "status_code": "insufficient_balance",
                        "balance_cny": round(total_cny, 2),
                        "message": f"密钥有效，但 DeepSeek 账户当前不可用或余额为 0（{bal_str}）",
                        "next_step": "请前往 platform.deepseek.com/top_up 充值（建议 ¥10 起）后再验证",
                    }
                elif missing_models:
                    result = {
                        "ok": False,
                        "provider": pid,
                        "status_code": "model_or_resource_unavailable",
                        "balance_cny": round(total_cny, 2),
                        "message": f"账号余额 {bal_str}，但当前账号未开通所需模型：{', '.join(missing_models)}",
                        "next_step": "请检查 DeepSeek 控制台模型权限，或在设置中核对模型配置",
                    }
                else:
                    result = {
                        "ok": True,
                        "provider": pid,
                        "status_code": "ok",
                        "balance_cny": round(total_cny, 2),
                        "message": f"连通正常 · 余额 {bal_str} · 已核验模型 {', '.join(need_models)} 可用",
                        "next_step": "",
                    }

        elif pid == "minimax":
            code, data, raw = _http_json(
                "https://api.minimaxi.com/v1/get_voice",
                method="POST",
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
                body={"voice_type": "all"},
                timeout=12,
                secrets_to_redact=[key],
            )
            br = (data or {}).get("base_resp") if isinstance(data, dict) else {}
            sc = br.get("status_code") if isinstance(br, dict) else None
            if code in (401, 403) or (sc not in (None, 0)):
                smsg = str((br or {}).get("status_msg") or f"HTTP {code}")
                if "balance" in smsg.lower() or "insufficient" in smsg.lower() or sc == 1008:
                    result = {
                        "ok": False,
                        "provider": pid,
                        "status_code": "insufficient_balance",
                        "message": f"MiniMax 账户余额不足（{smsg}）",
                        "next_step": "请前往 MiniMax 国内站账单中心充值后再验证",
                    }
                else:
                    result = {
                        "ok": False,
                        "provider": pid,
                        "status_code": "auth_failed",
                        "message": f"MiniMax 鉴权失败（{smsg}）",
                        "next_step": "请确认你复制的是 MiniMax 中国国内站（platform.minimaxi.com）的「接口密钥」，而非国际站 Key 或 Group ID",
                    }
            elif code != 200 or not isinstance(data, dict):
                result = {
                    "ok": False,
                    "provider": pid,
                    "status_code": "network_error",
                    "message": f"MiniMax 服务返回异常（HTTP {code}）",
                    "next_step": "请稍后重试",
                }
            else:
                voices: list[dict[str, str]] = []
                all_ids: set[str] = set()
                for bucket, btype in (("voice_cloning", "克隆音色"), ("voice_generation", "生成音色"), ("system_voice", "系统音色")):
                    for it in (data.get(bucket) or []):
                        if isinstance(it, dict) and it.get("voice_id"):
                            vid = str(it["voice_id"])
                            all_ids.add(vid)
                            if bucket != "system_voice" or len(voices) < 40:
                                voices.append({
                                    "voice_id": vid,
                                    "name": str(it.get("voice_name") or vid),
                                    "category": btype,
                                })
                if voice_id and voice_id in all_ids:
                    result = {
                        "ok": True,
                        "provider": pid,
                        "status_code": "ok",
                        "voices": voices,
                        "voice_found": True,
                        "paid_generation_pending": True,
                        "message": f"鉴权与音色「{voice_id}」已核验可用 · MiniMax 无免费查余额接口，请确认控制台有余额（首次配音确认合成）",
                        "next_step": "",
                    }
                else:
                    result = {
                        "ok": False,
                        "provider": pid,
                        "status_code": "model_or_resource_unavailable",
                        "voices": voices,
                        "voice_found": False,
                        "message": f"密钥有效，但当前音色「{voice_id or '(未填写)'}」不在你的 MiniMax 账号下",
                        "next_step": "MiniMax 克隆音色仅归属原克隆账号。你可以在下方选择本账号已有音色，或联系交付方提供同空间子 Key / 用授权音频重新克隆",
                    }

        elif pid == "wavespeed":
            code, data, raw = _http_json(
                "https://api.wavespeed.ai/api/v3/balance",
                method="GET",
                headers={"Authorization": f"Bearer {key}", "User-Agent": "DigitalHumanStudio/1.1"},
                timeout=12,
                secrets_to_redact=[key],
            )
            if code in (401, 403) or (isinstance(data, dict) and data.get("code") in (401, 403)):
                result = {
                    "ok": False,
                    "provider": pid,
                    "status_code": "auth_failed",
                    "message": "WaveSpeedAI 密钥无效或已失效",
                    "next_step": "请前往 wavespeed.ai/accesskey 重新创建并复制 API Key",
                }
            elif code != 200 or not isinstance(data, dict) or data.get("code") not in (200, None):
                err_m = (data or {}).get("message") if isinstance(data, dict) else f"HTTP {code}"
                result = {
                    "ok": False,
                    "provider": pid,
                    "status_code": "auth_failed" if code == 400 else "network_error",
                    "message": f"WaveSpeedAI 检测失败（{err_m}）",
                    "next_step": "请检查密钥是否正确，或网络能否访问 api.wavespeed.ai",
                }
            else:
                bal_usd = float((data.get("data") or {}).get("balance") or 0.0)
                bal_cny = round(bal_usd * 7.25, 2)
                ws_model_slug = str((prof.get("wavespeed") or {}).get("model") or "wavespeed-ai/latentsync").strip()
                # Free read-only probe of /api/v3/models to verify LatentSync model reachability
                ws_model_checked = False
                ws_model_missing = False
                try:
                    mcode, mdata, _ = _http_json(
                        "https://api.wavespeed.ai/api/v3/models",
                        method="GET",
                        headers={"Authorization": f"Bearer {key}", "User-Agent": "DigitalHumanStudio/1.1"},
                        timeout=10,
                        secrets_to_redact=[key],
                    )
                    if mcode == 200 and isinstance(mdata, dict):
                        items = mdata.get("data") if isinstance(mdata.get("data"), list) else (mdata.get("models") if isinstance(mdata.get("models"), list) else [])
                        if items:
                            ws_model_checked = True
                            slugs = {
                                str(it.get("model_id") or it.get("id") or it.get("name") or "").strip().lower()
                                for it in items
                                if isinstance(it, dict)
                            }
                            want_l = ws_model_slug.lower()
                            if not any(want_l in sl or "latentsync" in sl for sl in slugs):
                                ws_model_missing = True
                except Exception:
                    ws_model_checked = False

                if ws_model_missing:
                    result = {
                        "ok": False,
                        "provider": pid,
                        "status_code": "model_or_resource_unavailable",
                        "balance_usd": round(bal_usd, 3),
                        "balance_cny": bal_cny,
                        "message": f"密钥有效（余额 ${bal_usd:.2f}），但模型目录中未找到对口型模型「{ws_model_slug}」",
                        "next_step": "请检查 WaveSpeedAI 模型权限，或在设置中暂时切换为 RunningHub",
                    }
                elif bal_usd < 0.08:
                    result = {
                        "ok": False,
                        "provider": pid,
                        "status_code": "insufficient_balance",
                        "balance_usd": round(bal_usd, 3),
                        "balance_cny": bal_cny,
                        "message": f"密钥有效，但 WaveSpeedAI 余额不足（当前 ${bal_usd:.2f} / 约 ¥{bal_cny:.2f}，短片口型约需 ¥2.1–2.4）",
                        "next_step": "请前往 wavespeed.ai/top-up 充值（支持支付宝）后再验证",
                    }
                else:
                    low_note = "（余额偏低，建议充值后再批量出片）" if bal_usd < 0.5 else ""
                    model_note = f"已核验模型目录含 {ws_model_slug}" if ws_model_checked else f"已鉴权与核验余额（模型 {ws_model_slug} 待首次出片实测）"
                    result = {
                        "ok": True,
                        "provider": pid,
                        "status_code": "ok",
                        "balance_usd": round(bal_usd, 3),
                        "balance_cny": bal_cny,
                        "message": f"连通正常 · 余额 ${bal_usd:.2f}（约 ¥{bal_cny:.2f}）· {model_note}{low_note}",
                        "next_step": "" if bal_usd >= 0.5 else "可前往 wavespeed.ai/top-up 补充余额",
                    }

        elif pid == "runninghub":
            code, data, raw = _http_json(
                "https://www.runninghub.cn/uc/openapi/accountStatus",
                method="POST",
                headers={"Content-Type": "application/json", "Host": "www.runninghub.cn"},
                body={"apikey": key},
                timeout=12,
                secrets_to_redact=[key],
            )
            if code in (401, 403) or (isinstance(data, dict) and data.get("code") != 0):
                msg = str((data or {}).get("msg") or f"HTTP {code}")
                result = {
                    "ok": False,
                    "provider": pid,
                    "status_code": "auth_failed",
                    "message": f"RunningHub 密钥鉴权失败（{msg}）",
                    "next_step": "请前往 runninghub.cn/call-api 复制 32 位 API Key（注意不是工作流 ID）",
                }
            elif code != 200 or not isinstance(data, dict):
                result = {
                    "ok": False,
                    "provider": pid,
                    "status_code": "network_error",
                    "message": f"RunningHub 服务返回异常（HTTP {code}）",
                    "next_step": "请稍后重试",
                }
            else:
                acc_data = data.get("data") or {}
                raw_money = acc_data.get("remainMoney")
                raw_coins = acc_data.get("remainCoins") if acc_data.get("remainCoins") is not None else acc_data.get("remainPoint")
                try:
                    bal = float(raw_money) if raw_money not in (None, "") else 0.0
                except (TypeError, ValueError):
                    bal = 0.0
                try:
                    coins = float(raw_coins) if raw_coins not in (None, "") else 0.0
                except (TypeError, ValueError):
                    coins = 0.0
                has_money = bal >= 0.5
                has_coins = coins >= 50.0
                bal_parts: list[str] = []
                if bal > 0 or raw_money not in (None, ""):
                    bal_parts.append(f"现金 ¥{bal:.2f}")
                if coins > 0 or raw_coins not in (None, ""):
                    bal_parts.append(f"RH 币 {int(coins) if coins.is_integer() else round(coins, 1)}")
                bal_desc = " / ".join(bal_parts) or "¥0.00"

                wf_ok = True
                if webapp_id:
                    wf_url = (
                        f"https://www.runninghub.cn/api/webapp/apiCallDemo"
                        f"?apiKey={urllib.parse.quote(key)}&webappId={urllib.parse.quote(webapp_id)}"
                    )
                    wcode, wdata, _ = _http_json(
                        wf_url,
                        method="GET",
                        headers={"Host": "www.runninghub.cn"},
                        timeout=12,
                        secrets_to_redact=[key],
                    )
                    wf_ok = (wcode == 200 and isinstance(wdata, dict) and wdata.get("code") == 0)

                if not wf_ok:
                    result = {
                        "ok": False,
                        "provider": pid,
                        "status_code": "model_or_resource_unavailable",
                        "balance_cny": round(bal, 2),
                        "balance_coins": round(coins, 1) if raw_coins not in (None, "") else None,
                        "message": f"密钥有效（{bal_desc}），但对口型工作流（{webapp_id}）当前不可用",
                        "next_step": "请确认 RunningHub 账号是否开通 API 权限，或在设置中切换为 WaveSpeedAI",
                    }
                elif not has_money and not has_coins:
                    result = {
                        "ok": False,
                        "provider": pid,
                        "status_code": "insufficient_balance",
                        "balance_cny": round(bal, 2),
                        "balance_coins": round(coins, 1) if raw_coins not in (None, "") else None,
                        "message": f"密钥有效，但 RunningHub 余额不足（当前 {bal_desc}，企业级需现金 ≥¥0.50 或会员 RH 币 ≥50）",
                        "next_step": "请前往 runninghub.cn 充值钱包现金或补充会员 RH 币后再验证",
                    }
                else:
                    low_bal = (has_money and bal < 1.5 and not has_coins) or (has_coins and coins < 200 and not has_money)
                    low_note = "（余额偏低，建议充值）" if low_bal else ""
                    result = {
                        "ok": True,
                        "provider": pid,
                        "status_code": "ok",
                        "balance_cny": round(bal, 2),
                        "balance_coins": round(coins, 1) if raw_coins not in (None, "") else None,
                        "message": f"连通正常 · {bal_desc} · 口型工作流可用{low_note}",
                        "next_step": "" if not low_bal else "建议前往 runninghub.cn 补充余额或 RH 币",
                    }
        else:
            result = {"ok": False, "provider": pid, "status_code": "auth_failed", "message": "未知服务商", "next_step": ""}
    except Exception as exc:
        clean_err = sanitize_secret_text(str(exc), [key])
        result = {
            "ok": False,
            "provider": pid,
            "status_code": "network_error",
            "message": f"网络连接失败，未能连上 {PROVIDER_CATALOG[pid]['name']}（{clean_err[:120]}）",
            "next_step": "请检查网络或代理设置后重试（你的原有有效配置未被修改）",
        }

    # Global secret redaction gate on all outward text fields (blocks upstream JSON key echo leaks!)
    result["message"] = sanitize_secret_text(str(result.get("message") or ""), [key])
    result["next_step"] = sanitize_secret_text(str(result.get("next_step") or ""), [key])
    if norm_note:
        result["normalized_note"] = norm_note
    if persist_status:
        save_provider_status_entry(
            pid,
            result,
            key,
            profile=prof,
            settings=st,
            voice_id_override=(voice_id_override if voice_id_override is not None else voice_id),
        )
    return result
