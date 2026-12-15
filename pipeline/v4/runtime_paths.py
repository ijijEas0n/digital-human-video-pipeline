#!/usr/bin/env python3
"""Centralized Program / Runtime / Customer-Data path resolution (zero hardcoded personal paths)."""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import shutil
import sys
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

PROVIDER_ENV_KEYS: dict[str, str] = {
    "atlascloud": "ATLASCLOUD_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "minimax": "MINIMAX_API_KEY",
    "wavespeed": "WAVESPEED_API_KEY",
    "runninghub": "RUNNINGHUB_API_KEY",
}

PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    "atlascloud": "Atlas Cloud（主写稿模型）",
    "deepseek": "DeepSeek（精修/备用写稿）",
    "minimax": "MiniMax（语音合成）",
    "wavespeed": "WaveSpeedAI（人物对口型）",
    "runninghub": "RunningHub（人物对口型）",
}


def ensure_standard_runtime_env() -> None:
    """Ensure Homebrew / local tool dirs are on PATH and quiet noisy CTranslate2 warnings."""
    cur_path = os.environ.get("PATH", "")
    parts = [p for p in cur_path.split(os.pathsep) if p]
    preferred = [
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str((pathlib.Path.home() / ".local" / "bin")),
    ]
    changed = False
    for d in reversed(preferred):
        if os.path.isdir(d) and d not in parts:
            parts.insert(0, d)
            changed = True
    if changed:
        os.environ["PATH"] = os.pathsep.join(parts)
    os.environ.setdefault("CT2_VERBOSE", "0")


def resolve_tool_bin(name: str) -> str | None:
    """Resolve CLI tool (e.g. ffmpeg, ffprobe, curl) reliably even under minimal macOS Finder PATH."""
    ensure_standard_runtime_env()
    found = shutil.which(name)
    if found:
        return found
    for d in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"):
        cand = os.path.join(d, name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def strip_broken_socks_proxy_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a clean env dict without ALL_PROXY/all_proxy that break Python urllib/httpx SOCKS calls."""
    target = dict(env if env is not None else os.environ)
    target.pop("ALL_PROXY", None)
    target.pop("all_proxy", None)
    return target


def sanitize_secret_text(text: str, extra_secrets: list[str] | None = None) -> str:
    """Redact any known API keys, query apiKey params, or Bearer tokens from error/log text."""
    s = str(text or "")
    if not s:
        return s
    # Redact URL query parameters carrying keys/tokens
    s = re.sub(r"([?&](?:apiKey|api_key|apikey|token|key)=)([^&\s'\"`]+)", r"\1***", s, flags=re.I)
    # Redact Authorization: Bearer xxx
    s = re.sub(r"(Bearer\s+)([A-Za-z0-9._\-]{8,})", r"\1***", s, flags=re.I)
    # Redact any explicitly supplied secret values
    for sec in (extra_secrets or []):
        sec_s = str(sec or "").strip()
        if len(sec_s) >= 6 and sec_s in s:
            s = s.replace(sec_s, "***")
    return s


def get_app_version() -> str:
    vf = REPO_ROOT / "VERSION"
    if vf.is_file():
        return vf.read_text(encoding="utf-8").strip() or "1.0.0"
    return "1.0.0"


def get_dsh_home() -> pathlib.Path | None:
    raw = os.environ.get("DSH_HOME", "").strip()
    return pathlib.Path(raw).expanduser().resolve() if raw else None


def get_data_dir() -> pathlib.Path | None:
    """Return customer data root when running in standalone/separated mode, or None in repo dev mode."""
    raw = os.environ.get("DSH_DATA_DIR", "").strip()
    if raw:
        return pathlib.Path(raw).expanduser().resolve()
    home = get_dsh_home()
    if home is not None:
        return (home / "data").resolve()
    return None


def get_runtime_dir() -> pathlib.Path | None:
    raw = os.environ.get("DSH_RUNTIME_DIR", "").strip()
    if raw:
        return pathlib.Path(raw).expanduser().resolve()
    home = get_dsh_home()
    if home is not None:
        return (home / "app" / "runtime").resolve()
    return None


def is_standalone_mode() -> bool:
    return get_data_dir() is not None


def get_runs_root() -> pathlib.Path:
    env_val = os.environ.get("STUDIO_RUNS_ROOT", "").strip()
    if env_val:
        return pathlib.Path(env_val).expanduser().resolve()
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "runs").resolve()
    return (REPO_ROOT / "runs").resolve()


def get_livestreams_root() -> pathlib.Path:
    env_val = os.environ.get("STUDIO_LIVESTREAMS_DIR", "").strip()
    if env_val:
        return pathlib.Path(env_val).expanduser().resolve()
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "livestreams").resolve()
    return (REPO_ROOT / "livestreams").resolve()


def get_pools_dir() -> pathlib.Path:
    return get_livestreams_root() / "_pools"


def get_assets_root() -> pathlib.Path:
    env_val = os.environ.get("STUDIO_ASSETS_DIR", "").strip()
    if env_val:
        return pathlib.Path(env_val).expanduser().resolve()
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "assets").resolve()
    return (REPO_ROOT / "assets").resolve()


def get_config_dir() -> pathlib.Path:
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "config").resolve()
    return (REPO_ROOT / "configs").resolve()


def get_settings_path() -> pathlib.Path:
    env_val = os.environ.get("STUDIO_SETTINGS_PATH", "").strip()
    if env_val:
        return pathlib.Path(env_val).expanduser().resolve()
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "config" / "studio_settings.json").resolve()
    return (REPO_ROOT / "configs" / "studio_settings.json").resolve()


def get_voice_override_path() -> pathlib.Path | None:
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "config" / "voice_preset.json").resolve()
    return None


def get_profile_override_path() -> pathlib.Path | None:
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "config" / "account_profile.json").resolve()
    return None


def get_repo_script_examples_path() -> pathlib.Path:
    return (REPO_ROOT / "configs" / "script_examples.json").resolve()


def get_script_examples_path() -> pathlib.Path:
    """Customer gold script examples live inside $DSH_DATA_DIR/config in standalone mode so upgrades never lose them."""
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "config" / "script_examples.json").resolve()
    return get_repo_script_examples_path()


def get_provider_status_cache_path() -> pathlib.Path:
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "config" / "provider_status.json").resolve()
    return (REPO_ROOT / "configs" / ".provider_status_local.json").resolve()


def get_env_readiness_stamp_path() -> pathlib.Path:
    rt = get_runtime_dir()
    if rt is not None:
        return (rt / "env_readiness_stamp.json").resolve()
    return (REPO_ROOT / ".dsh_env_readiness_stamp.json").resolve()


def get_default_export_dir() -> pathlib.Path:
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "exports").resolve()
    return (pathlib.Path.home() / "Desktop").resolve()


def get_thumb_cache_dir() -> pathlib.Path:
    return get_assets_root() / "broll" / ".studio_thumbs"


def get_logs_dir() -> pathlib.Path:
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "logs").resolve()
    return pathlib.Path("/tmp")


def get_backups_dir() -> pathlib.Path:
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "backups").resolve()
    return (REPO_ROOT / "backups").resolve()


def get_hf_cache_dir() -> pathlib.Path | None:
    env_hf = os.environ.get("HF_HOME", "").strip()
    if env_hf:
        return pathlib.Path(env_hf).expanduser().resolve()
    rt = get_runtime_dir()
    if rt is not None:
        return (rt / "models" / "huggingface").resolve()
    return None


def get_python_executable() -> str:
    return sys.executable


def get_install_registry_path() -> pathlib.Path:
    """Lightweight user-level registry listing installed DSH_HOME paths (paths & version only, ZERO secrets)."""
    override = os.environ.get("DSH_INSTALL_REGISTRY", "").strip()
    if override:
        return pathlib.Path(override).expanduser().resolve()
    return (pathlib.Path.home() / ".config" / "digital-human-studio" / "installs.json").resolve()


def register_installation(dsh_home: pathlib.Path, version: str, release_tag: str = "") -> None:
    """Record a standalone installation path in ~/.config/digital-human-studio/installs.json (non-fatal)."""
    try:
        reg_p = get_install_registry_path()
        reg_p.parent.mkdir(parents=True, exist_ok=True)
        doc: dict[str, Any] = {"installs": []}
        if reg_p.is_file():
            try:
                loaded = json.loads(reg_p.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("installs"), list):
                    doc = loaded
            except Exception:
                doc = {"installs": []}
        norm_home = str(dsh_home.expanduser().resolve())
        now_iso = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        items = [x for x in doc["installs"] if isinstance(x, dict) and str(x.get("dsh_home") or "") != norm_home]
        items.insert(0, {
            "dsh_home": norm_home,
            "version": version.lstrip("v"),
            "release_tag": release_tag or f"v{version.lstrip('v')}",
            "updated_at": now_iso,
        })
        doc["installs"] = items[:12]
        tmp = reg_p.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, reg_p)
    except Exception:
        pass


def discover_installations() -> list[dict[str, Any]]:
    """Discover existing standalone DSH installations across env, registry, default home, and Desktop shortcut."""
    candidates: list[pathlib.Path] = []
    env_home = get_dsh_home()
    if env_home is not None:
        candidates.append(env_home)
    reg_p = get_install_registry_path()
    if reg_p.is_file():
        try:
            doc = json.loads(reg_p.read_text(encoding="utf-8"))
            for item in (doc.get("installs") or []):
                p = str((item or {}).get("dsh_home") or "").strip()
                if p:
                    candidates.append(pathlib.Path(p).expanduser().resolve())
        except Exception:
            pass
    candidates.append((pathlib.Path.home() / "DigitalHumanStudio").resolve())
    desktop_link = pathlib.Path.home() / "Desktop" / "数字人口播工作台" / "启动数字人口播工作台.command"
    if desktop_link.is_symlink():
        try:
            candidates.append(desktop_link.resolve().parent)
        except Exception:
            pass

    seen: set[str] = set()
    found: list[dict[str, Any]] = []
    for c in candidates:
        s = str(c)
        if s in seen:
            continue
        seen.add(s)
        cur = c / "app" / "current"
        if cur.exists() and (cur / "studio" / "server.py").is_file():
            vf = cur / "VERSION"
            ver = vf.read_text(encoding="utf-8").strip() if vf.is_file() else "unknown"
            found.append({
                "dsh_home": s,
                "version": ver,
                "data_dir": str(c / "data"),
                "current_target": os.readlink(cur) if cur.is_symlink() else str(cur),
            })
    return found


def get_provider_secret_write_path(provider_id: str) -> pathlib.Path:
    """Where UI / CLI writes a provider API key (inside data/config/secrets in standalone mode)."""
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "config" / "secrets" / f"{provider_id}.env").resolve()
    return (pathlib.Path.home() / ".config" / provider_id / ".env").resolve()


def get_provider_secret_read_paths(provider_id: str) -> list[pathlib.Path]:
    """Ordered secret file lookup paths.

    In standalone mode, ONLY reads $DSH_DATA_DIR/config/secrets/<provider>.env by default so
    an isolated customer installation never silently reads host ~/.config/<provider>/.env
    unless DSH_ALLOW_LEGACY_HOME_SECRETS=1 is explicitly requested.
    """
    paths: list[pathlib.Path] = []
    data_dir = get_data_dir()
    if data_dir is not None:
        paths.append((data_dir / "config" / "secrets" / f"{provider_id}.env").resolve())
        allow_legacy = os.environ.get("DSH_ALLOW_LEGACY_HOME_SECRETS", "").strip().lower() in ("1", "true", "yes")
        isolated = os.environ.get("DSH_ISOLATED_SECRETS", "").strip().lower() in ("1", "true", "yes")
        if allow_legacy and not isolated:
            legacy = (pathlib.Path.home() / ".config" / provider_id / ".env").resolve()
            if legacy not in paths:
                paths.append(legacy)
        return paths

    isolated = os.environ.get("DSH_ISOLATED_SECRETS", "").strip().lower() in ("1", "true", "yes")
    if not isolated:
        legacy = (pathlib.Path.home() / ".config" / provider_id / ".env").resolve()
        paths.append(legacy)
    return paths


def _parse_key_from_env_file(path: pathlib.Path, key_name: str) -> str:
    if not path.is_file():
        return ""
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        ln = raw.strip()
        if not ln or ln.startswith("#"):
            continue
        if ln.startswith("export "):
            ln = ln[7:].strip()
        if "=" in ln:
            k, v = ln.split("=", 1)
            if k.strip() == key_name:
                val = v.strip().strip("\"'")
                if val:
                    return val
    return ""


def read_provider_key_with_source(provider_id: str) -> tuple[str, str]:
    """Read provider API key and return (value, source).

    In standalone mode, customer's local secret file ($DSH_DATA_DIR/config/secrets/<pid>.env)
    takes precedence over inherited shell env vars so keys saved in the Studio UI always take
    effect immediately and are never silently shadowed by stale shell exports.
    """
    key_name = PROVIDER_ENV_KEYS[provider_id]
    env_val = os.environ.get(key_name, "").strip()
    data_dir = get_data_dir()

    if data_dir is not None:
        standalone_p = (data_dir / "config" / "secrets" / f"{provider_id}.env").resolve()
        local_val = _parse_key_from_env_file(standalone_p, key_name)
        if local_val:
            return local_val, "local_secret"
        if env_val:
            return env_val, "env"
        for p in get_provider_secret_read_paths(provider_id):
            if p == standalone_p:
                continue
            val = _parse_key_from_env_file(p, key_name)
            if val:
                return val, "legacy_config"
        return "", "none"

    if env_val:
        return env_val, "env"
    for p in get_provider_secret_read_paths(provider_id):
        val = _parse_key_from_env_file(p, key_name)
        if val:
            return val, "legacy_config"
    return "", "none"


def read_provider_key(provider_id: str) -> str:
    val, _ = read_provider_key_with_source(provider_id)
    return val


def require_provider_key(provider_id: str) -> str:
    val = read_provider_key(provider_id)
    if val:
        return val
    label = PROVIDER_DISPLAY_NAMES.get(provider_id, provider_id)
    raise RuntimeError(f"尚未配置 {label} 的 API 密钥，请前往工作台左侧「设置」页面完成验证与保存。")


def ensure_data_layout() -> dict[str, str]:
    """Ensure all separated customer data directories exist (idempotent, never overwrites existing data)."""
    dirs = {
        "runs": get_runs_root(),
        "livestreams": get_livestreams_root(),
        "pools": get_pools_dir(),
        "assets": get_assets_root(),
        "broll": get_assets_root() / "broll",
        "render": get_assets_root() / "render",
        "avatar_bases": get_assets_root() / "avatar_bases",
        "config": get_config_dir(),
        "backups": get_backups_dir(),
        "exports": get_default_export_dir(),
    }
    data_dir = get_data_dir()
    if data_dir is not None:
        dirs["secrets"] = data_dir / "config" / "secrets"
        dirs["logs"] = get_logs_dir()
    for name, d in dirs.items():
        d.mkdir(parents=True, exist_ok=True)
        if name in ("secrets", "backups"):
            try:
                os.chmod(d, 0o700)
            except Exception:
                pass
    return {k: str(v) for k, v in dirs.items()}


# Automatically ensure standard tool PATH & quiet CT2 on module import
ensure_standard_runtime_env()
