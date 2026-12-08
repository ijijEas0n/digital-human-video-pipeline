#!/usr/bin/env bash
# Build a clean, self-contained GitHub Release bundle with prebuilt frontend studio/web/dist/
# Strictly excludes personal test runs, livestreams, assets, secrets, caches, and node_modules.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VER="$(tr -d '[:space:]' < "$ROOT/VERSION")"
TAG="v${VER#v}"
OUT_DIR="${1:-$ROOT/out/releases}"
mkdir -p "$OUT_DIR"

echo "[1/3] 构建前端正式产物 (studio/web/dist)..."
(cd "$ROOT/studio/web" && npm run build)

STAGE="$(mktemp -d /tmp/dsh_release_stage.XXXXXX)"
trap 'rm -rf "$STAGE"' EXIT
PKG_ROOT="$STAGE/digital-human-studio-${TAG}"
mkdir -p "$PKG_ROOT"

echo "[2/3] 打包纯净程序文件（排除个人数据、素材、缓存与密钥）..."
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
  --exclude '*.pem' \
  --exclude '*.key' \
  "$ROOT/" "$PKG_ROOT/"

if ! ls "$PKG_ROOT"/studio/web/dist/assets/*.js >/dev/null 2>&1; then
  echo "[ERROR] 前端构建产物缺失 studio/web/dist/assets/*.js！"
  exit 1
fi

OUT_TAR="$OUT_DIR/digital-human-studio-${TAG}.tar.gz"
tar -czf "$OUT_TAR" -C "$STAGE" "digital-human-studio-${TAG}"
(cd "$OUT_DIR" && shasum -a 256 "$(basename "$OUT_TAR")" > "$(basename "$OUT_TAR").sha256")

echo "[3/3] Release 归档已生成:"
ls -lh "$OUT_TAR" "${OUT_TAR}.sha256"
