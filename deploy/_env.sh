#!/usr/bin/env bash
# Digital Human Video Studio — Unified Runtime Environment Bootstrap
# Sourced by install.sh, start.sh, stop.sh, and .command launchers to guarantee
# identical PATH, Homebrew tools, DSH_* roots, and HF offline/CT2 settings across
# Finder double-click, interactive terminals, and AI Agent subshells.

# 1. Prepend standard Homebrew & user-local tool locations (avoid missing ffmpeg/uv in minimal PATH)
_dsh_prepend_path() {
  local dir="$1"
  if [ -d "$dir" ]; then
    case ":${PATH:-}:" in
      *":${dir}:"*) ;;
      *) PATH="${dir}:${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}" ;;
    esac
  fi
}

_dsh_prepend_path "$HOME/.local/bin"
_dsh_prepend_path "/usr/local/bin"
_dsh_prepend_path "/opt/homebrew/bin"
export PATH

# 2. Pure-Bash absolute path normalization (ZERO dependency on system python3 / Xcode CLT)
dsh_abspath() {
  local p="$1"
  case "$p" in
    "~") p="$HOME" ;;
    "~/"*) p="$HOME/${p#~/}" ;;
  esac
  case "$p" in
    /*) ;;
    *) p="${PWD%/}/$p" ;;
  esac
  # Strip trailing slashes (except root)
  while [ "${#p}" -gt 1 ] && [ "${p%/}" != "$p" ]; do
    p="${p%/}"
  done
  if [ -d "$p" ]; then
    (cd -P "$p" 2>/dev/null && pwd -P) && return 0
  fi
  local parent base resolved_parent
  parent="$(dirname "$p")"
  base="$(basename "$p")"
  if [ -d "$parent" ]; then
    resolved_parent="$(cd -P "$parent" 2>/dev/null && pwd -P)"
    if [ -n "$resolved_parent" ]; then
      if [ "$resolved_parent" = "/" ]; then
        printf '/%s\n' "$base"
      else
        printf '%s/%s\n' "$resolved_parent" "$base"
      fi
      return 0
    fi
  fi
  printf '%s\n' "$p"
}

# 3. Infer DSH_HOME from script location when running inside <root>/app/(current|releases/v*)/deploy
dsh_infer_home_from_app_dir() {
  local app_dir="$1"
  local parent grand
  parent="$(dirname "$app_dir")"
  if [ "$(basename "$app_dir")" = "current" ] && [ "$(basename "$parent")" = "app" ]; then
    dirname "$parent"
    return 0
  fi
  grand="$(dirname "$parent")"
  if [ "$(basename "$parent")" = "releases" ] && [ "$(basename "$grand")" = "app" ]; then
    dirname "$grand"
    return 0
  fi
  return 1
}

# 4. Initialize standard DSH environment variables consistently
dsh_init_env() {
  local app_dir="${1:-}"
  if [ -z "${DSH_HOME:-}" ]; then
    local inferred=""
    if [ -n "$app_dir" ]; then
      inferred="$(dsh_infer_home_from_app_dir "$app_dir" || true)"
    fi
    if [ -n "$inferred" ]; then
      DSH_HOME="$inferred"
    else
      DSH_HOME="$HOME/DigitalHumanStudio"
    fi
  fi
  DSH_HOME="$(dsh_abspath "$DSH_HOME")"
  export DSH_HOME
  export DSH_DATA_DIR="${DSH_DATA_DIR:-$DSH_HOME/data}"
  export DSH_RUNTIME_DIR="${DSH_RUNTIME_DIR:-$DSH_HOME/app/runtime}"
  export DSH_PORT="${DSH_PORT:-8790}"
  export HF_HOME="${HF_HOME:-$DSH_RUNTIME_DIR/models/huggingface}"
  export HF_HUB_OFFLINE="${HF_HUB_OFFLINE:-1}"
  export CT2_VERBOSE="${CT2_VERBOSE:-0}"
}

# 5. Detect macOS platform / architecture / Rosetta
dsh_detect_platform() {
  DSH_OS_NAME="$(uname -s 2>/dev/null || echo unknown)"
  DSH_ARCH="$(uname -m 2>/dev/null || echo unknown)"
  DSH_MACOS_VER="$(sw_vers -productVersion 2>/dev/null || echo unknown)"
  DSH_ROSETTA="$(sysctl -in sysctl.proc_translated 2>/dev/null || echo 0)"
  export DSH_OS_NAME DSH_ARCH DSH_MACOS_VER DSH_ROSETTA
}
