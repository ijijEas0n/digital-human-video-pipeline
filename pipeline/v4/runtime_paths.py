#!/usr/bin/env python3
"""Centralized Program / Runtime / Customer-Data path resolution (zero hardcoded personal paths)."""
from __future__ import annotations

import os
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

PROVIDER_ENV_KEYS: dict[str, str] = {
    "atlascloud": "ATLASCLOUD_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "minimax": "MINIMAX_API_KEY",
    "wavespeed": "WAVESPEED_API_KEY",
    "runninghub": "RUNNINGHUB_API_KEY",
}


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


def get_provider_secret_write_path(provider_id: str) -> pathlib.Path:
    """Where UI / CLI writes a provider API key (inside data/config/secrets in standalone mode)."""
    data_dir = get_data_dir()
    if data_dir is not None:
        return (data_dir / "config" / "secrets" / f"{provider_id}.env").resolve()
    return (pathlib.Path.home() / ".config" / provider_id / ".env").resolve()


def get_provider_secret_read_paths(provider_id: str) -> list[pathlib.Path]:
    """Ordered secret file lookup paths; honors DSH_ISOLATED_SECRETS=1 for clean-room testing."""
    paths: list[pathlib.Path] = []
    data_dir = get_data_dir()
    if data_dir is not None:
        paths.append((data_dir / "config" / "secrets" / f"{provider_id}.env").resolve())
    isolated = os.environ.get("DSH_ISOLATED_SECRETS", "").strip().lower() in ("1", "true", "yes")
    if not isolated:
        legacy = (pathlib.Path.home() / ".config" / provider_id / ".env").resolve()
        if legacy not in paths:
            paths.append(legacy)
    return paths


def read_provider_key(provider_id: str) -> str:
    key_name = PROVIDER_ENV_KEYS[provider_id]
    env_val = os.environ.get(key_name, "").strip()
    if env_val:
        return env_val
    for p in get_provider_secret_read_paths(provider_id):
        if not p.is_file():
            continue
        for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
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


def require_provider_key(provider_id: str) -> str:
    val = read_provider_key(provider_id)
    if val:
        return val
    key_name = PROVIDER_ENV_KEYS[provider_id]
    write_path = get_provider_secret_write_path(provider_id)
    raise RuntimeError(f"未配置 {key_name}（请在工作台「设置与 API 配置」填写，或写入 {write_path}）")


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
        if name == "secrets":
            try:
                os.chmod(d, 0o700)
            except Exception:
                pass
    return {k: str(v) for k, v in dirs.items()}
