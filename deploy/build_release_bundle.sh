#!/usr/bin/env bash
# Build a clean, self-contained GitHub Release bundle with prebuilt frontend studio/web/dist/
# Uses STRICT WHITELIST packaging + automated leak & size audit gate so personal videos,
# cloned voice samples, secrets, dev plans, and legacy v3 scripts can NEVER enter a public release.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VER="$(tr -d '[:space:]' < "$ROOT/VERSION")"
TAG="v${VER#v}"
OUT_DIR="${1:-$ROOT/out/releases}"
mkdir -p "$OUT_DIR"

echo "[1/4] 构建前端正式产物 (studio/web/dist)..."
(cd "$ROOT/studio/web" && npm run build)

STAGE="$(mktemp -d /tmp/dsh_release_stage.XXXXXX)"
trap 'rm -rf "$STAGE"' EXIT
PKG_ROOT="$STAGE/digital-human-studio-${TAG}"
mkdir -p "$PKG_ROOT"

echo "[2/4] 按白名单组装纯净发布包..."

copy_rel() {
  local rel="$1"
  if [ -e "$ROOT/$rel" ]; then
    mkdir -p "$PKG_ROOT/$(dirname "$rel")"
    rsync -a \
      --exclude '__pycache__/' \
      --exclude '*.pyc' \
      --exclude '.DS_Store' \
      --exclude '.env' \
      --exclude '.env.*' \
      --exclude '*.pem' \
      --exclude '*.key' \
      --exclude '.provider_status_local.json' \
      "$ROOT/$rel" "$PKG_ROOT/$rel"
  fi
}

# Top-level files
for f in VERSION README.md AGENTS.md requirements.txt; do
  copy_rel "$f"
done

# Config templates
mkdir -p "$PKG_ROOT/configs"
for f in account_baoyan.json script_examples.json studio_settings.json voice_preset.json; do
  copy_rel "configs/$f"
done

# Deploy & ops scripts + tiny offline selftest fixture (~191KB synthetic WAV)
copy_rel "deploy/"

# Active v4/v5 pipeline & renderer (strictly excluding legacy pipeline/v3)
copy_rel "pipeline/__init__.py"
copy_rel "pipeline/v4/"
copy_rel "pipeline/render/"

# Customer scripts
copy_rel "scripts/"

# Studio backend + prebuilt frontend dist ONLY (zero node_modules, zero tsbuildinfo)
copy_rel "studio/__init__.py"
copy_rel "studio/server.py"
copy_rel "studio/web/dist/"

# Customer-facing documentation whitelist (excludes internal dev plans & phase reports)
mkdir -p "$PKG_ROOT/docs"
for doc in DEPLOYMENT.md CUSTOMER_AGENT_PROMPT.md CUSTOMER_GUIDE.pdf customer_guide.html audio_standard.md; do
  copy_rel "docs/$doc"
done

if ! ls "$PKG_ROOT"/studio/web/dist/assets/*.js >/dev/null 2>&1; then
  echo "[ERROR] 前端构建产物缺失 studio/web/dist/assets/*.js！"
  exit 1
fi

echo "[3/4] 执行发布包安全与体积审计门禁..."
python3 - "$PKG_ROOT" <<'PY'
import pathlib, sys

pkg = pathlib.Path(sys.argv[1])
forbidden_exts = {".mp4", ".mov", ".m4v", ".mkv", ".mp3", ".m4a", ".aac", ".pem", ".key", ".p12", ".tsbuildinfo"}
allowed_wavs = {"deploy/fixtures/selftest_zh.wav"}
forbidden_dirs = {"exports", "音色试听", "runs", "livestreams", "assets", "backups", "node_modules", "v3"}

violations = []
sizes = []
total_bytes = 0

for p in pkg.rglob("*"):
    if not p.is_file():
        continue
    rel = p.relative_to(pkg).as_posix()
    sz = p.stat().st_size
    total_bytes += sz
    sizes.append((sz, rel))
    parts = set(p.relative_to(pkg).parts[:-1])
    if rel.startswith("studio/web/dist/assets/"):
        parts.discard("assets")
    hit_dirs = parts & forbidden_dirs
    if hit_dirs:
        violations.append(f"禁止目录 {hit_dirs}: {rel}")
    suf = p.suffix.lower()
    if suf in forbidden_exts:
        violations.append(f"禁止文件类型 {suf}: {rel}")
    if suf == ".wav" and rel not in allowed_wavs:
        violations.append(f"禁止非白名单音频文件: {rel}")
    if p.name == ".env" or p.name.startswith(".env.") or rel.endswith(".env"):
        violations.append(f"禁止密钥/环境文件: {rel}")

max_bytes = 15 * 1024 * 1024
if total_bytes > max_bytes:
    violations.append(f"未压缩包体过大: {total_bytes / (1024*1024):.2f} MB > 15.0 MB")

sizes.sort(reverse=True)
print(f"  文件总数: {len(sizes)} | 未压缩总大小: {total_bytes / (1024*1024):.2f} MB")
print("  Top 10 最大文件:")
for sz, rel in sizes[:10]:
    print(f"    {sz/1024:8.1f} KB  {rel}")

if violations:
    print("\n[BLOCKED] 发布包安全审计未通过：", file=sys.stderr)
    for v in violations:
        print(f"  - {v}", file=sys.stderr)
    sys.exit(1)
print("  [PASS] 安全与体积门禁全部通过（零成品视频、零克隆原声、零密钥泄露）")
PY

OUT_TAR="$OUT_DIR/digital-human-studio-${TAG}.tar.gz"
find "$PKG_ROOT" -name '._*' -delete 2>/dev/null || true
COPYFILE_DISABLE=1 tar --exclude='._*' --exclude='.DS_Store' -czf "$OUT_TAR" -C "$STAGE" "digital-human-studio-${TAG}"
(cd "$OUT_DIR" && shasum -a 256 "$(basename "$OUT_TAR")" > "$(basename "$OUT_TAR").sha256")

echo "[4/4] Release 归档已生成:"
ls -lh "$OUT_TAR" "${OUT_TAR}.sha256"
