#!/usr/bin/env bash
# Digital Human Video Studio — Safe Stop Script (guards active video production jobs unless --force)
set -euo pipefail

export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
export DSH_DATA_DIR="${DSH_DATA_DIR:-$DSH_HOME/data}"
export DSH_PORT="${DSH_PORT:-8790}"

FORCE=0
QUIET=0
for arg in "$@"; do
  case "$arg" in
    --force|-f) FORCE=1 ;;
    --quiet|-q) QUIET=1 ;;
  esac
done

PID_FILE="$DSH_DATA_DIR/logs/studio.pid"
URL="http://127.0.0.1:${DSH_PORT}"

# Check for active production jobs before stopping unless --force
if [ "$FORCE" != "1" ]; then
  HEALTH_JSON="$(curl -fsS --max-time 2 "${URL}/api/video/health" 2>/dev/null || true)"
  if [ -n "$HEALTH_JSON" ]; then
    ACTIVE_CNT="$(python3 -c 'import sys,json; d=json.loads(sys.argv[1]); print(int(d.get("active_production_jobs") or 0))' "$HEALTH_JSON" 2>/dev/null || echo 0)"
    if [ "$ACTIVE_CNT" -gt 0 ]; then
      echo "[WARN] 当前有 ${ACTIVE_CNT} 个视频任务正在制作中！"
      echo "为避免中断成片制作，已取消停止。请等待制作完成，或使用 --force 强制停止（已完成步骤可断点续跑）。"
      exit 2
    fi
  fi
fi

STOPPED=0
if [ -f "$PID_FILE" ]; then
  PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
    kill "$PID" 2>/dev/null || true
    for _ in $(seq 1 20); do
      if ! kill -0 "$PID" 2>/dev/null; then
        break
      fi
      sleep 0.25
    done
    if kill -0 "$PID" 2>/dev/null; then
      kill -9 "$PID" 2>/dev/null || true
    fi
    STOPPED=1
  fi
  rm -f "$PID_FILE"
fi

# Fallback: only kill uvicorn studio.server listening on DSH_PORT
for P in $(lsof -ti ":${DSH_PORT}" 2>/dev/null || true); do
  CMD="$(ps -p "$P" -o command= 2>/dev/null || true)"
  if echo "$CMD" | grep -q "studio.server:app"; then
    kill "$P" 2>/dev/null || true
    sleep 0.5
    if kill -0 "$P" 2>/dev/null; then
      kill -9 "$P" 2>/dev/null || true
    fi
    STOPPED=1
  fi
done

if [ "$QUIET" != "1" ]; then
  if [ "$STOPPED" = "1" ]; then
    echo "[OK] 数字人口播工作台已安全停止（客户数据完好保存在 ${DSH_DATA_DIR}）。"
  else
    echo "[INFO] 数字人口播工作台当前未在运行。"
  fi
fi
