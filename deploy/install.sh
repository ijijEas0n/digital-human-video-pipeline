#!/usr/bin/env bash
# Digital Human Video Studio V1.0 — Standalone macOS Installer
# Program, runtime environment, and customer data are strictly separated under $DSH_HOME:
#   $DSH_HOME/app/releases/vX.Y.Z   (read-only program code + prebuilt studio/web/dist)
#   $DSH_HOME/app/current           (atomic symlink -> active release)
#   $DSH_HOME/app/runtime           (isolated Python 3.11+ venv + offline Whisper model)
#   $DSH_HOME/data                  (customer transcripts, scripts, runs, assets, configs, secrets, backups)
#
# Usage:
#   bash deploy/install.sh [--home ~/DigitalHumanStudio] [--asset-pack /path/to/pack.tar.gz]
#                          [--with-starter-broll] [--desktop-shortcuts] [--skip-whisper]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SRC_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
ASSET_PACK=""
WITH_STARTER_BROLL=0
DESKTOP_SHORTCUTS=0
SKIP_WHISPER=0
PYTHON_OVERRIDE=""

while [ $# -gt 0 ]; do
  case "$1" in
    --home) DSH_HOME="$2"; shift 2 ;;
    --asset-pack) ASSET_PACK="$2"; shift 2 ;;
    --with-starter-broll) WITH_STARTER_BROLL=1; shift ;;
    --desktop-shortcuts) DESKTOP_SHORTCUTS=1; shift ;;
    --skip-whisper) SKIP_WHISPER=1; shift ;;
    --python) PYTHON_OVERRIDE="$2"; shift 2 ;;
    *) echo "[WARN] 忽略未知参数: $1"; shift ;;
  esac
done

DSH_HOME="$(python3 -c 'import os,sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))' "$DSH_HOME")"
export DSH_HOME
export DSH_DATA_DIR="$DSH_HOME/data"
export DSH_RUNTIME_DIR="$DSH_HOME/app/runtime"
export HF_HOME="$DSH_RUNTIME_DIR/models/huggingface"

APP_VERSION="1.0.0"
if [ -f "$SRC_DIR/VERSION" ]; then
  APP_VERSION="$(tr -d '[:space:]' < "$SRC_DIR/VERSION")"
fi
RELEASE_TAG="v${APP_VERSION#v}"
RELEASE_DIR="$DSH_HOME/app/releases/$RELEASE_TAG"

echo "============================================================"
echo "  数字人口播工作台 独立安装程序 (${RELEASE_TAG})"
echo "  安装根目录 : $DSH_HOME"
echo "  程序目录   : $RELEASE_DIR"
echo "  运行环境   : $DSH_RUNTIME_DIR"
echo "  客户数据   : $DSH_DATA_DIR (更新与回滚均不覆盖)"
echo "============================================================"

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

# 2. Pick suitable Python 3.11-3.13 (prefer uv-managed 3.11 or python3.11/3.12)
mkdir -p "$DSH_HOME/app/releases" "$DSH_RUNTIME_DIR/models/huggingface" "$DSH_DATA_DIR"
VENV_DIR="$DSH_RUNTIME_DIR/venv"

choose_python() {
  if [ -n "$PYTHON_OVERRIDE" ] && [ -x "$PYTHON_OVERRIDE" ]; then
    echo "$PYTHON_OVERRIDE"
    return 0
  fi
  for cand in python3.11 python3.12 python3.13 /opt/homebrew/bin/python3.11 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.11; do
    if command -v "$cand" >/dev/null 2>&1; then
      command -v "$cand"
      return 0
    fi
  done
  if command -v python3 >/dev/null 2>&1; then
    local py_ver
    py_ver="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
    if [ "$py_ver" = "3.11" ] || [ "$py_ver" = "3.12" ] || [ "$py_ver" = "3.13" ]; then
      command -v python3
      return 0
    fi
  fi
  return 1
}

echo "[2/7] 准备独立 Python 运行环境 ($VENV_DIR)..."
if [ ! -x "$VENV_DIR/bin/python" ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv --python 3.11 --seed "$VENV_DIR" || uv venv --seed "$VENV_DIR"
  else
    PY_SYS="$(choose_python || true)"
    if [ -z "$PY_SYS" ]; then
      if command -v brew >/dev/null 2>&1; then
        echo "  正在通过 Homebrew 安装 python@3.11..."
        brew install python@3.11
        PY_SYS="$(brew --prefix python@3.11)/bin/python3.11"
      else
        echo "[ERROR] 需要 Python 3.11–3.13（当前系统版本不兼容）。请运行 brew install python@3.11 或安装 uv。"
        exit 1
      fi
    fi
    "$PY_SYS" -m venv "$VENV_DIR"
  fi
fi

VENV_PY="$VENV_DIR/bin/python"
echo "  Python 解释器: $VENV_PY ($("$VENV_PY" --version))"

# 3. Copy clean program files into versioned release directory (NEVER copying personal runs/livestreams/assets/secrets)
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
  --exclude '/backups/' \
  --exclude '/out/' \
  --exclude '/work/' \
  --exclude '/batches/' \
  --exclude '/rh_chunks/' \
  --exclude '/studio/web/node_modules/' \
  --exclude '.env' \
  --exclude '.env.*' \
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

# 4. Install Python dependencies into isolated runtime venv
echo "[4/7] 安装/同步 Python 依赖..."
if command -v uv >/dev/null 2>&1; then
  uv pip install --python "$VENV_PY" -r "$RELEASE_DIR/requirements.txt"
else
  "$VENV_PY" -m pip install --upgrade pip
  "$VENV_PY" -m pip install -r "$RELEASE_DIR/requirements.txt"
fi

# 5. Pre-download offline faster-whisper small model into isolated HF_HOME
if [ "$SKIP_WHISPER" != "1" ]; then
  echo "[5/7] 检查/下载离线 Whisper small 字幕对齐模型 ($HF_HOME)..."
  HF_HOME="$HF_HOME" HF_HUB_OFFLINE=0 "$VENV_PY" -c "
import os
os.environ.pop('ALL_PROXY', None)
os.environ.pop('all_proxy', None)
from faster_whisper import WhisperModel
try:
    WhisperModel('small', device='cpu', compute_type='int8', local_files_only=True)
    print('  [OK] 本地 faster-whisper small 模型已缓存')
except Exception:
    print('  正在下载 faster-whisper small (~480MB，仅首次安装下载一次)...', flush=True)
    WhisperModel('small', device='cpu', compute_type='int8', local_files_only=False)
    print('  [OK] faster-whisper small 下载完成')
"
else
  echo "[5/7] 跳过 Whisper 模型下载 (--skip-whisper)"
fi

# 6. Atomic symlink update & idempotent customer data migration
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

"$VENV_PY" "$CURRENT_LINK/deploy/migrate_data.py" >/dev/null

# Optional: import authorized asset pack or build starter broll
if [ -n "$ASSET_PACK" ]; then
  echo "  正在导入已授权素材包: $ASSET_PACK..."
  "$VENV_PY" "$CURRENT_LINK/scripts/asset_pack.py" import --pack "$ASSET_PACK"
elif [ "$WITH_STARTER_BROLL" = "1" ] && [ ! -f "$DSH_DATA_DIR/assets/broll/index.json" ]; then
  echo "  正在下载免费启动实拍素材库并生成柔和 BGM..."
  "$VENV_PY" "$CURRENT_LINK/scripts/rebuild_broll_starter.py"
fi

# 7. Generate double-click macOS .command launchers + install manifest
echo "[7/7] 生成双击启动/停止/自检/更新入口..."

write_launcher() {
  local dst="$1"
  local body="$2"
  printf '%s\n' "$body" > "$dst"
  chmod +x "$dst"
  xattr -d com.apple.quarantine "$dst" 2>/dev/null || true
}

write_launcher "$DSH_HOME/启动数字人口播工作台.command" "#!/usr/bin/env bash
set -euo pipefail
export DSH_HOME=\"$DSH_HOME\"
bash \"\$DSH_HOME/app/current/deploy/start.sh\"
echo \"\"
echo \"工作台已就绪，你可以关闭此窗口（服务会在后台保持运行）。\"
read -r -p \"按回车键关闭窗口...\" _
"

write_launcher "$DSH_HOME/停止数字人口播工作台.command" "#!/usr/bin/env bash
set -euo pipefail
export DSH_HOME=\"$DSH_HOME\"
bash \"\$DSH_HOME/app/current/deploy/stop.sh\" || true
echo \"\"
read -r -p \"按回车键关闭窗口...\" _
"

write_launcher "$DSH_HOME/诊断与自检.command" "#!/usr/bin/env bash
export DSH_HOME=\"$DSH_HOME\"
export DSH_DATA_DIR=\"\$DSH_HOME/data\"
export DSH_RUNTIME_DIR=\"\$DSH_HOME/app/runtime\"
export HF_HOME=\"\$DSH_RUNTIME_DIR/models/huggingface\"
\"\$DSH_RUNTIME_DIR/venv/bin/python\" \"\$DSH_HOME/app/current/deploy/doctor.py\" --check-network || true
echo \"\"
read -r -p \"按回车键关闭窗口...\" _
"

write_launcher "$DSH_HOME/检查并更新版本.command" "#!/usr/bin/env bash
export DSH_HOME=\"$DSH_HOME\"
export DSH_DATA_DIR=\"\$DSH_HOME/data\"
export DSH_RUNTIME_DIR=\"\$DSH_HOME/app/runtime\"
export HF_HOME=\"\$DSH_RUNTIME_DIR/models/huggingface\"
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

"$VENV_PY" - "$DSH_HOME" "$RELEASE_TAG" <<'PY'
import datetime, json, pathlib, sys
dsh_home = pathlib.Path(sys.argv[1])
tag = sys.argv[2]
manifest = {
    "version": tag.lstrip("v"),
    "release_tag": tag,
    "repo": "ijijEas0n/digital-human-video-pipeline",
    "dsh_home": str(dsh_home),
    "data_dir": str(dsh_home / "data"),
    "runtime_dir": str(dsh_home / "app" / "runtime"),
    "installed_at": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
}
(dsh_home / "app" / "install_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
PY

echo ""
echo "============================================================"
echo "  [OK] 安装完成！(${RELEASE_TAG})"
echo "  双击启动: $DSH_HOME/启动数字人口播工作台.command"
echo "  故障自检: $DSH_HOME/诊断与自检.command"
echo "============================================================"
