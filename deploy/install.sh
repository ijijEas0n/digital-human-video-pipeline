#!/usr/bin/env bash
# Digital Human Video Studio V1.1 — Standalone macOS Installer
# Program, runtime environment, and customer data are strictly separated under $DSH_HOME:
#   $DSH_HOME/app/releases/vX.Y.Z   (read-only program code + prebuilt studio/web/dist)
#   $DSH_HOME/app/current           (atomic symlink -> active release)
#   $DSH_HOME/app/runtime/venvs/vX  (versioned Python 3.11/3.12 venv; runtime/venv -> active venv)
#   $DSH_HOME/app/runtime/models    (offline faster-whisper small model cache)
#   $DSH_HOME/data                  (customer transcripts, scripts, runs, assets, configs, secrets, backups)
#
# Usage:
#   bash deploy/install.sh [--home ~/DigitalHumanStudio] [--asset-pack /path/to/pack.tar.gz]
#                          [--with-starter-broll] [--desktop-shortcuts] [--skip-whisper] [--python /path/to/python3.11]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SRC_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# Load unified environment & pure-Bash path helpers (zero system python3 dependency!)
# shellcheck source=_env.sh
source "$SCRIPT_DIR/_env.sh"
dsh_detect_platform

DSH_HOME_ARG="${DSH_HOME:-$HOME/DigitalHumanStudio}"
ASSET_PACK=""
WITH_STARTER_BROLL=0
DESKTOP_SHORTCUTS=0
SKIP_WHISPER=0
PYTHON_OVERRIDE=""

while [ $# -gt 0 ]; do
  case "$1" in
    --home) DSH_HOME_ARG="$2"; shift 2 ;;
    --asset-pack) ASSET_PACK="$2"; shift 2 ;;
    --with-starter-broll) WITH_STARTER_BROLL=1; shift ;;
    --desktop-shortcuts) DESKTOP_SHORTCUTS=1; shift ;;
    --skip-shortcuts) DESKTOP_SHORTCUTS=0; shift ;;
    --skip-whisper) SKIP_WHISPER=1; shift ;;
    --python) PYTHON_OVERRIDE="$2"; shift 2 ;;
    *) echo "[WARN] 忽略未知参数: $1"; shift ;;
  esac
done

DSH_HOME="$(dsh_abspath "$DSH_HOME_ARG")"
export DSH_HOME
export DSH_DATA_DIR="$DSH_HOME/data"
export DSH_RUNTIME_DIR="$DSH_HOME/app/runtime"
export HF_HOME="$DSH_RUNTIME_DIR/models/huggingface"
export CT2_VERBOSE="0"

APP_VERSION="1.1.0"
if [ -f "$SRC_DIR/VERSION" ]; then
  APP_VERSION="$(tr -d '[:space:]' < "$SRC_DIR/VERSION")"
fi
RELEASE_TAG="v${APP_VERSION#v}"
RELEASE_DIR="$DSH_HOME/app/releases/$RELEASE_TAG"

echo "============================================================"
echo "  数字人口播工作台 独立安装程序 (${RELEASE_TAG})"
echo "  系统环境   : macOS ${DSH_MACOS_VER} (${DSH_ARCH}, Rosetta=${DSH_ROSETTA})"
echo "  安装根目录 : $DSH_HOME"
echo "  程序目录   : $RELEASE_DIR"
echo "  运行环境   : $DSH_RUNTIME_DIR"
echo "  客户数据   : $DSH_DATA_DIR (更新与回滚均不覆盖)"
echo "============================================================"

if [ "$DSH_OS_NAME" = "Darwin" ] && [ "$DSH_ROSETTA" = "1" ]; then
  echo "[WARN] 检测到当前终端运行在 Rosetta 转译模式下，建议使用原生 Apple Silicon (arm64) 终端以获得最佳转写与渲染性能。"
fi

# 0. Check disk free space before installing (2.5 GB with Whisper, 1.5 GB without)
MIN_FREE_KB=2621440
if [ "$SKIP_WHISPER" = "1" ]; then
  MIN_FREE_KB=1572864
fi
CHECK_DIR="$DSH_HOME"
while [ ! -d "$CHECK_DIR" ] && [ "$CHECK_DIR" != "/" ]; do
  CHECK_DIR="$(dirname "$CHECK_DIR")"
done
AVAIL_KB="$(df -k "$CHECK_DIR" | awk 'NR==2 {print $4}' || echo 0)"
if [ -n "$AVAIL_KB" ] && [ "$AVAIL_KB" -gt 0 ] && [ "$AVAIL_KB" -lt "$MIN_FREE_KB" ]; then
  echo "[ERROR] 目标磁盘可用空间不足（当前约 $((AVAIL_KB / 1024)) MB，至少需要 $((MIN_FREE_KB / 1024)) MB）。请清理空间后重试。"
  exit 1
fi

# 1. Check / auto-install FFmpeg
if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
  echo "[1/7] 未检测到 FFmpeg，尝试通过 Homebrew 自动安装..."
  if command -v brew >/dev/null 2>&1; then
    brew install ffmpeg
  else
    echo "[ERROR] 未检测到 FFmpeg 和 Homebrew。请先安装 Homebrew (https://brew.sh) 或执行: brew install ffmpeg"
    exit 1
  fi
else
  echo "[1/7] FFmpeg 已就绪: $(command -v ffmpeg)"
fi

# 2. Pick strictly supported Python 3.11 or 3.12 (NEVER 3.13/3.14 — numpy<2.0 has no wheels on 3.13+)
mkdir -p "$DSH_HOME/app/releases" "$DSH_RUNTIME_DIR/venvs" "$DSH_RUNTIME_DIR/models/huggingface" "$DSH_DATA_DIR"

py_is_supported() {
  local bin="$1"
  [ -x "$bin" ] || return 1
  local ver
  ver="$("$bin" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)"
  [ "$ver" = "3.11" ] || [ "$ver" = "3.12" ]
}

choose_python() {
  if [ -n "$PYTHON_OVERRIDE" ]; then
    if py_is_supported "$PYTHON_OVERRIDE"; then
      echo "$PYTHON_OVERRIDE"
      return 0
    else
      echo "[ERROR] 指定的 --python ($PYTHON_OVERRIDE) 不是受支持的 Python 3.11 或 3.12。" >&2
      return 1
    fi
  fi
  for cand in \
    /opt/homebrew/bin/python3.11 \
    /opt/homebrew/opt/python@3.11/bin/python3.11 \
    python3.11 \
    /usr/local/bin/python3.11 \
    /opt/homebrew/bin/python3.12 \
    /opt/homebrew/opt/python@3.12/bin/python3.12 \
    python3.12 \
    /usr/local/bin/python3.12 \
    python3; do
    local resolved
    resolved="$(command -v "$cand" 2>/dev/null || true)"
    if [ -n "$resolved" ] && py_is_supported "$resolved"; then
      echo "$resolved"
      return 0
    fi
  done
  return 1
}

VENV_LINK="$DSH_RUNTIME_DIR/venv"
TARGET_VENV_DIR="$DSH_RUNTIME_DIR/venvs/$RELEASE_TAG"

# Migrate any legacy real directory $DSH_RUNTIME_DIR/venv -> venvs/legacy so upgrades stay version-isolated
if [ -d "$VENV_LINK" ] && [ ! -L "$VENV_LINK" ]; then
  LEGACY_VENV="$DSH_RUNTIME_DIR/venvs/legacy_pre_${RELEASE_TAG}"
  if [ ! -e "$LEGACY_VENV" ]; then
    mv "$VENV_LINK" "$LEGACY_VENV"
    ln -sfn "venvs/legacy_pre_${RELEASE_TAG}" "$VENV_LINK"
  fi
fi

echo "[2/7] 准备独立 Python 3.11/3.12 运行环境 ($TARGET_VENV_DIR)..."
if [ ! -x "$TARGET_VENV_DIR/bin/python" ] || ! py_is_supported "$TARGET_VENV_DIR/bin/python"; then
  rm -rf "$TARGET_VENV_DIR"
  PY_SYS="$(choose_python || true)"
  if [ -n "$PY_SYS" ]; then
    if command -v uv >/dev/null 2>&1; then
      uv venv --python "$PY_SYS" --seed "$TARGET_VENV_DIR"
    else
      "$PY_SYS" -m venv "$TARGET_VENV_DIR"
    fi
  elif command -v uv >/dev/null 2>&1; then
    echo "  本机未找到 Python 3.11/3.12，正在通过 uv 获取 Python 3.11..."
    uv venv --python 3.11 --seed "$TARGET_VENV_DIR"
  elif command -v brew >/dev/null 2>&1; then
    echo "  本机未找到 Python 3.11/3.12，正在通过 Homebrew 安装 python@3.11..."
    brew install python@3.11
    PY_SYS="$(brew --prefix python@3.11)/bin/python3.11"
    "$PY_SYS" -m venv "$TARGET_VENV_DIR"
  else
    echo "[ERROR] 需要 Python 3.11 或 3.12（当前系统缺少兼容 Python；numpy<2.0 不支持 Python 3.13/3.14）。请安装 Homebrew 后运行 brew install python@3.11，或安装 uv。"
    exit 1
  fi
fi

VENV_PY="$TARGET_VENV_DIR/bin/python"
if ! py_is_supported "$VENV_PY"; then
  echo "[ERROR] 创建的虚拟环境 Python 版本不兼容: $("$VENV_PY" --version 2>&1 || true)（仅支持 Python 3.11–3.12）。"
  exit 1
fi
echo "  Python 解释器: $VENV_PY ($("$VENV_PY" --version))"

# 3. Copy clean program files into versioned release directory (NEVER copying personal runs/livestreams/assets/exports/secrets)
echo "[3/7] 部署程序文件到 $RELEASE_DIR..."
STAGE_DIR="$DSH_HOME/app/releases/.staging_${RELEASE_TAG}_$$"
rm -rf "$STAGE_DIR"
mkdir -p "$STAGE_DIR"

rsync -a \
  --exclude '/.git/' \
  --exclude '/.pytest_cache/' \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  --exclude '.DS_Store' \
  --exclude '/runs/' \
  --exclude '/livestreams/' \
  --exclude '/assets/' \
  --exclude '/exports/' \
  --exclude '/音色试听/' \
  --exclude '/backups/' \
  --exclude '/out/' \
  --exclude '/work/' \
  --exclude '/batches/' \
  --exclude '/rh_chunks/' \
  --exclude '/pipeline/v3/' \
  --exclude '/examples/' \
  --exclude '/studio/web/node_modules/' \
  --exclude '/studio/web/tsconfig.tsbuildinfo' \
  --exclude '.env' \
  --exclude '.env.*' \
  --exclude '*.pem' \
  --exclude '*.key' \
  "$SRC_DIR/" "$STAGE_DIR/"

# Ensure production frontend build exists (skip Node completely if prebuilt dist/ + assets/*.js are present!)
if [ ! -f "$STAGE_DIR/studio/web/dist/index.html" ] || ! ls "$STAGE_DIR"/studio/web/dist/assets/*.js >/dev/null 2>&1; then
  echo "  未检测到预构建前端产物，正在执行前端正式构建 (npm ci && npm run build)..."
  if ! command -v npm >/dev/null 2>&1; then
    echo "[ERROR] 缺少预构建前端 studio/web/dist 且未安装 Node.js/npm。请从官方 GitHub Release 包安装，或先 brew install node。"
    rm -rf "$STAGE_DIR"
    exit 1
  fi
  (
    cd "$STAGE_DIR/studio/web"
    if [ -f package-lock.json ]; then
      npm ci --no-audit --no-fund
    else
      npm install --no-audit --no-fund
    fi
    npm run build
    rm -rf node_modules
  )
else
  echo "  已检测到预构建前端正式产物 studio/web/dist/index.html（无需 Node/Vite）"
fi

rm -rf "$RELEASE_DIR"
mv "$STAGE_DIR" "$RELEASE_DIR"

# 4. Install Python dependencies into versioned isolated venv (prefer prebuilt wheels; verify with pip check)
echo "[4/7] 安装/同步 Python 依赖..."
if command -v uv >/dev/null 2>&1; then
  uv pip install --python "$VENV_PY" --only-binary=:all: -r "$RELEASE_DIR/requirements.txt" \
    || uv pip install --python "$VENV_PY" -r "$RELEASE_DIR/requirements.txt"
else
  "$VENV_PY" -m pip install --upgrade pip >/dev/null 2>&1 || true
  "$VENV_PY" -m pip install --only-binary=:all: -r "$RELEASE_DIR/requirements.txt" \
    || "$VENV_PY" -m pip install -r "$RELEASE_DIR/requirements.txt"
fi
"$VENV_PY" -m pip check

# 5. Pre-download & verify offline faster-whisper small model into isolated HF_HOME
if [ "$SKIP_WHISPER" != "1" ]; then
  echo "[5/7] 检查/下载离线 Whisper small 字幕对齐模型 ($HF_HOME)..."
  HF_HOME="$HF_HOME" "$VENV_PY" - "$RELEASE_DIR" <<'PY'
import pathlib, sys
repo = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(repo))
from pipeline.v4.env_readiness import inspect_whisper_cache, repair_environment
chk = inspect_whisper_cache()
if chk["ok"]:
    print(f"  [OK] 本地 faster-whisper small 模型已缓存 ({chk['detail']})")
else:
    print(f"  模型状态: {chk['state']}，正在下载/修复 faster-whisper small (~480MB，仅首次安装下载一次)...", flush=True)
    res = repair_environment("whisper")
    if not res.get("ok"):
        print(f"  [ERROR] {res.get('message')}", file=sys.stderr)
        sys.exit(1)
    print(f"  [OK] {res.get('message')}")
PY
else
  echo "[5/7] 跳过 Whisper 模型下载 (--skip-whisper)"
fi

# 6. Atomic symlink update (app/current + runtime/venv) & idempotent customer data migration
echo "[6/7] 激活版本并初始化分离式客户数据目录..."
CURRENT_LINK="$DSH_HOME/app/current"
PREV_LINK="$DSH_HOME/app/previous"
if [ -L "$CURRENT_LINK" ]; then
  OLD_TARGET="$(readlink "$CURRENT_LINK" || true)"
  if [ -n "$OLD_TARGET" ] && [ "$OLD_TARGET" != "$RELEASE_DIR" ] && [ "$OLD_TARGET" != "releases/$RELEASE_TAG" ]; then
    ln -sfn "$OLD_TARGET" "$PREV_LINK"
  fi
fi
ln -sfn "releases/$RELEASE_TAG" "$CURRENT_LINK"

if [ -L "$VENV_LINK" ]; then
  OLD_VENV_TARGET="$(readlink "$VENV_LINK" || true)"
  if [ -n "$OLD_VENV_TARGET" ] && [ "$OLD_VENV_TARGET" != "venvs/$RELEASE_TAG" ]; then
    ln -sfn "$OLD_VENV_TARGET" "$DSH_RUNTIME_DIR/venv_previous"
  fi
fi
ln -sfn "venvs/$RELEASE_TAG" "$VENV_LINK"

"$VENV_PY" "$CURRENT_LINK/deploy/migrate_data.py" >/dev/null

# Optional: import authorized asset pack or build starter broll
if [ -n "$ASSET_PACK" ]; then
  echo "  正在导入已授权素材包: $ASSET_PACK..."
  "$VENV_PY" "$CURRENT_LINK/scripts/asset_pack.py" import --pack "$ASSET_PACK"
elif [ "$WITH_STARTER_BROLL" = "1" ] && [ ! -f "$DSH_DATA_DIR/assets/broll/index.json" ]; then
  echo "  正在下载免费启动实拍素材库并生成柔和 BGM..."
  "$VENV_PY" "$CURRENT_LINK/scripts/rebuild_broll_starter.py"
fi

# 7. Generate double-click macOS .command launchers (properly escaped + full env!) & run runtime capability gate
echo "[7/7] 生成双击启动/停止/自检/更新入口并验证本机能力..."

ESCAPED_HOME="$(printf '%q' "$DSH_HOME")"

write_launcher() {
  local dst="$1"
  local body="$2"
  printf '%s\n' "$body" > "$dst"
  chmod +x "$dst"
  xattr -d com.apple.quarantine "$dst" 2>/dev/null || true
}

write_launcher "$DSH_HOME/启动数字人口播工作台.command" "#!/usr/bin/env bash
set -euo pipefail
export PATH=\"/opt/homebrew/bin:/usr/local/bin:\$HOME/.local/bin:\$PATH\"
export DSH_HOME=${ESCAPED_HOME}
export DSH_DATA_DIR=\"\$DSH_HOME/data\"
export DSH_RUNTIME_DIR=\"\$DSH_HOME/app/runtime\"
export HF_HOME=\"\$DSH_RUNTIME_DIR/models/huggingface\"
export HF_HUB_OFFLINE=1
export CT2_VERBOSE=0
bash \"\$DSH_HOME/app/current/deploy/start.sh\"
echo \"\"
echo \"工作台已就绪，你可以关闭此窗口（服务会在后台保持运行）。\"
read -r -p \"按回车键关闭窗口...\" _
"

write_launcher "$DSH_HOME/停止数字人口播工作台.command" "#!/usr/bin/env bash
set -euo pipefail
export PATH=\"/opt/homebrew/bin:/usr/local/bin:\$HOME/.local/bin:\$PATH\"
export DSH_HOME=${ESCAPED_HOME}
export DSH_DATA_DIR=\"\$DSH_HOME/data\"
export DSH_RUNTIME_DIR=\"\$DSH_HOME/app/runtime\"
export HF_HOME=\"\$DSH_RUNTIME_DIR/models/huggingface\"
bash \"\$DSH_HOME/app/current/deploy/stop.sh\" || true
echo \"\"
read -r -p \"按回车键关闭窗口...\" _
"

write_launcher "$DSH_HOME/诊断与自检.command" "#!/usr/bin/env bash
export PATH=\"/opt/homebrew/bin:/usr/local/bin:\$HOME/.local/bin:\$PATH\"
export DSH_HOME=${ESCAPED_HOME}
export DSH_DATA_DIR=\"\$DSH_HOME/data\"
export DSH_RUNTIME_DIR=\"\$DSH_HOME/app/runtime\"
export HF_HOME=\"\$DSH_RUNTIME_DIR/models/huggingface\"
export CT2_VERBOSE=0
\"\$DSH_RUNTIME_DIR/venv/bin/python\" \"\$DSH_HOME/app/current/deploy/doctor.py\" --full --check-network || true
echo \"\"
read -r -p \"按回车键关闭窗口...\" _
"

write_launcher "$DSH_HOME/检查并更新版本.command" "#!/usr/bin/env bash
export PATH=\"/opt/homebrew/bin:/usr/local/bin:\$HOME/.local/bin:\$PATH\"
export DSH_HOME=${ESCAPED_HOME}
export DSH_DATA_DIR=\"\$DSH_HOME/data\"
export DSH_RUNTIME_DIR=\"\$DSH_HOME/app/runtime\"
export HF_HOME=\"\$DSH_RUNTIME_DIR/models/huggingface\"
export CT2_VERBOSE=0
\"\$DSH_RUNTIME_DIR/venv/bin/python\" \"\$DSH_HOME/app/current/deploy/update.py\" check || true
echo \"\"
read -r -p \"如需立即升级到最新版请输入 yes 后回车（直接回车退出）: \" ANS
if [ \"\$ANS\" = \"yes\" ] || [ \"\$ANS\" = \"YES\" ]; then
  \"\$DSH_RUNTIME_DIR/venv/bin/python\" \"\$DSH_HOME/app/current/deploy/update.py\" upgrade --yes || true
fi
echo \"\"
read -r -p \"按回车键关闭窗口...\" _
"

if [ "$DESKTOP_SHORTCUTS" = "1" ] && [ -d "$HOME/Desktop" ]; then
  SHORTCUT_DIR="$HOME/Desktop/数字人口播工作台"
  mkdir -p "$SHORTCUT_DIR"
  for f in "启动数字人口播工作台.command" "停止数字人口播工作台.command" "诊断与自检.command" "检查并更新版本.command"; do
    ln -sfn "$DSH_HOME/$f" "$SHORTCUT_DIR/$f"
  done
  echo "  已在桌面创建快捷方式目录: $SHORTCUT_DIR"
fi

# Run real local runtime capability gate (FFmpeg + Chinese Fonts/Render + Whisper offline if not skipped)
GATE_ARGS="--runtime-gate"
if [ "$SKIP_WHISPER" = "1" ]; then
  GATE_ARGS="--runtime-gate --skip-whisper"
fi
if ! "$VENV_PY" "$CURRENT_LINK/deploy/doctor.py" $GATE_ARGS; then
  echo ""
  echo "[ERROR] 本机运行环境实测门禁未通过！请按上方提示修复后再开始使用。"
  exit 1
fi

echo ""
echo "============================================================"
echo "  [OK] 本机运行环境已安装并验证通过！(${RELEASE_TAG})"
echo "  双击启动: $DSH_HOME/启动数字人口播工作台.command"
echo "  故障自检: $DSH_HOME/诊断与自检.command"
echo "  下一步  : 启动工作台后打开「设置」完成 API 密钥验证与素材导入"
echo "============================================================"
