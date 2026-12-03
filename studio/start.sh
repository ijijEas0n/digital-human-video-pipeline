#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="/Users/eason/dsh_cache/.venv/bin/python"

# Kill old instances if any
lsof -ti :8790 | xargs kill 2>/dev/null || true
lsof -ti :5174 | xargs kill 2>/dev/null || true

cd "$ROOT"
nohup "$PY" -m uvicorn studio.server:app --host 127.0.0.1 --port 8790 </dev/null > /tmp/dsh_studio_api.log 2>&1 &

# Keep Vite stdin open via FIFO/sleep loop so it does not exit on EOF under nohup
cd "$ROOT/studio/web"
nohup sh -c 'tail -f /dev/null | npm run dev' > /tmp/dsh_studio_web.log 2>&1 &

echo "Studio API: http://127.0.0.1:8790"
echo "Studio UI : http://127.0.0.1:5174"
