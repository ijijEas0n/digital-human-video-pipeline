#!/usr/bin/env bash
# Local development helper (production standalone customers should use deploy/start.sh)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

if [ -n "${DSH_RUNTIME_DIR:-}" ] && [ -x "$DSH_RUNTIME_DIR/venv/bin/python" ]; then
  PY="$DSH_RUNTIME_DIR/venv/bin/python"
elif [ -x "$HOME/dsh_cache/.venv/bin/python" ]; then
  PY="$HOME/dsh_cache/.venv/bin/python"
elif command -v python3.11 >/dev/null 2>&1; then
  PY="$(command -v python3.11)"
else
  PY="$(command -v python3)"
fi

lsof -ti :8790 | xargs kill 2>/dev/null || true
lsof -ti :5174 | xargs kill 2>/dev/null || true

cd "$ROOT"
nohup "$PY" -m uvicorn studio.server:app --host 127.0.0.1 --port 8790 </dev/null > /tmp/dsh_studio_api.log 2>&1 &

cd "$ROOT/studio/web"
nohup sh -c 'tail -f /dev/null | npm run dev' > /tmp/dsh_studio_web.log 2>&1 &

echo "Studio API: http://127.0.0.1:8790 (python: $PY)"
echo "Studio UI : http://127.0.0.1:5174"
