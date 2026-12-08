#!/usr/bin/env bash
# Digital Human Video Studio — Standalone Production Start Script
# Starts the single-port FastAPI server serving both /api/* and prebuilt frontend SPA (zero Vite/Node needed).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
export DSH_DATA_DIR="${DSH_DATA_DIR:-$DSH_HOME/data}"
export DSH_RUNTIME_DIR="${DSH_RUNTIME_DIR:-$DSH_HOME/app/runtime}"
export DSH_PORT="${DSH_PORT:-8790}"
export HF_HOME="${HF_HOME:-$DSH_RUNTIME_DIR/models/huggingface}"
export HF_HUB_OFFLINE="${HF_HUB_OFFLINE:-1}"

PY_BIN="$DSH_RUNTIME_DIR/venv/bin/python"
if [ ! -x "$PY_BIN" ]; then
  echo "[ERROR] 未找到独立 Python 运行环境: $PY_BIN"
  echo "请先运行安装脚本: bash \"$APP_DIR/deploy/install.sh\""
  exit 1
fi

mkdir -p "$DSH_DATA_DIR/logs"
PID_FILE="$DSH_DATA_DIR/logs/studio.pid"
LOG_FILE="$DSH_DATA_DIR/logs/studio_api.log"
URL="http://127.0.0.1:${DSH_PORT}"

# Check if already running and healthy
if curl -fsS --max-time 2 "${URL}/api/video/health" >/dev/null 2>&1; then
  echo "[OK] 数字人口播工作台已在运行: ${URL}"
  if [ "${DSH_NO_OPEN:-0}" != "1" ] && command -v open >/dev/null 2>&1; then
    open "${URL}" >/dev/null 2>&1 || true
  fi
  exit 0
fi

# Clean stale PID file if process no longer exists
if [ -f "$PID_FILE" ]; then
  OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [ -n "$OLD_PID" ] && ! kill -0 "$OLD_PID" 2>/dev/null; then
    rm -f "$PID_FILE"
  fi
fi

# Ensure target port is not occupied by an unknown process
if lsof -ti ":${DSH_PORT}" >/dev/null 2>&1; then
  echo "[WARN] 端口 ${DSH_PORT} 已被其他进程占用，尝试停止旧工作台进程…"
  bash "$SCRIPT_DIR/stop.sh" --quiet || true
  sleep 1
  if lsof -ti ":${DSH_PORT}" >/dev/null 2>&1; then
    echo "[ERROR] 端口 ${DSH_PORT} 仍被占用（PID: $(lsof -ti ":${DSH_PORT}" | tr '\n' ' ')），请关闭占用程序或设置 DSH_PORT。"
    exit 1
  fi
fi

echo "[INFO] 正在启动数字人口播工作台 (${APP_DIR})..."
cd "$APP_DIR"
nohup "$PY_BIN" -m uvicorn studio.server:app --host 127.0.0.1 --port "$DSH_PORT" </dev/null >> "$LOG_FILE" 2>&1 &
NEW_PID=$!
echo "$NEW_PID" > "$PID_FILE"

# Wait up to 25 seconds for /api/video/health
READY=0
for _ in $(seq 1 50); do
  if ! kill -0 "$NEW_PID" 2>/dev/null; then
    echo "[ERROR] 工作台进程意外退出，最近日志如下："
    tail -n 30 "$LOG_FILE" 2>/dev/null || true
    rm -f "$PID_FILE"
    exit 1
  fi
  if curl -fsS --max-time 2 "${URL}/api/video/health" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 0.5
done

if [ "$READY" != "1" ]; then
  echo "[ERROR] 启动超时，未能通过健康检查 (${URL}/api/video/health)。最近日志："
  tail -n 30 "$LOG_FILE" 2>/dev/null || true
  exit 1
fi

echo "[OK] 数字人口播工作台已启动: ${URL} (PID: ${NEW_PID})"
echo "[OK] 客户数据目录: ${DSH_DATA_DIR}"
if [ "${DSH_NO_OPEN:-0}" != "1" ] && command -v open >/dev/null 2>&1; then
  open "${URL}" >/dev/null 2>&1 || true
fi
