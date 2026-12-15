#!/usr/bin/env bash
# Digital Human Video Studio — Safe Stop Script (guards ALL active jobs unless --force; fail-closed on parse error)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# Unified PATH + DSH_* environment bootstrap
# shellcheck source=_env.sh
source "$SCRIPT_DIR/_env.sh"
dsh_init_env "$APP_DIR"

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

# Pick isolated runtime venv python first, falling back to system python3 only if needed
PARSE_PY=""
if [ -x "$DSH_RUNTIME_DIR/venv/bin/python" ]; then
  PARSE_PY="$DSH_RUNTIME_DIR/venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PARSE_PY="$(command -v python3)"
fi

# Detect whether a studio server process is currently alive (PID file or listening on DSH_PORT)
SERVER_RUNNING=0
if [ -f "$PID_FILE" ]; then
  _CHK_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [ -n "$_CHK_PID" ] && kill -0 "$_CHK_PID" 2>/dev/null; then
    SERVER_RUNNING=1
  fi
fi
if [ "$SERVER_RUNNING" = "0" ]; then
  for _P in $(lsof -ti ":${DSH_PORT}" 2>/dev/null || true); do
    _CMD="$(ps -p "$_P" -o command= 2>/dev/null || true)"
    if echo "$_CMD" | grep -q "studio.server:app"; then
      SERVER_RUNNING=1
      break
    fi
  done
fi

# Check for ANY active jobs (produce/rework/batch/analyze/transcribe) via HTTP AND disk ledgers unless --force
if [ "$FORCE" != "1" ]; then
  HEALTH_JSON="$(curl -fsS --max-time 3 "${URL}/api/video/health" 2>/dev/null || true)"
  if [ "$SERVER_RUNNING" = "1" ] && [ -z "$HEALTH_JSON" ]; then
    echo "[WARN] 检测到工作台进程仍在运行，但健康检查无响应。为避免中断可能正在进行的任务已取消停止，请确认无活跃任务后使用 --force。"
    exit 2
  fi
  if [ "$SERVER_RUNNING" = "1" ] && [ -z "$PARSE_PY" ]; then
    echo "[WARN] 检测到工作台正在运行，但无法解析任务状态（缺少 Python 解析器）。为防中断制作已取消停止，如确认无进行中任务请使用 --force。"
    exit 2
  fi
  if [ -n "$PARSE_PY" ] && { [ -n "$HEALTH_JSON" ] || [ "$SERVER_RUNNING" = "1" ] || [ -d "$DSH_DATA_DIR" ]; }; then
    ACTIVE_CNT="$("$PARSE_PY" -c '
import sys, json, os, pathlib

health_raw = sys.argv[1]
data_dir = pathlib.Path(sys.argv[2])

def pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False

http_tot = 0
if health_raw.strip():
    d = json.loads(health_raw)
    tot = d.get("active_total_jobs")
    if tot is None:
        tot = int(d.get("active_production_jobs") or 0) + int(d.get("active_batches") or 0) + int(d.get("active_analyzes") or 0) + int(d.get("active_transcriptions") or 0)
    http_tot = int(tot or 0)

disk_tot = 0
# 1. Livestream transcribe ledger (alive PIDs)
tr_f = data_dir / "livestreams" / "_transcribe_jobs.json"
if tr_f.is_file():
    try:
        tdoc = json.loads(tr_f.read_text(encoding="utf-8"))
        if isinstance(tdoc, dict):
            for rec in tdoc.values():
                if isinstance(rec, dict) and rec.get("status") in ("queued", "extracting", "transcribing") and pid_alive(rec.get("pid")):
                    disk_tot += 1
    except Exception:
        pass

# 2. Studio jobs ledger (batch script gen & topic analysis alive PIDs)
jobs_f = data_dir / "runs" / "_studio_jobs.json"
if jobs_f.is_file():
    try:
        jdoc = json.loads(jobs_f.read_text(encoding="utf-8"))
        items = jdoc.values() if isinstance(jdoc, dict) else (jdoc if isinstance(jdoc, list) else [])
        for job in items:
            if isinstance(job, dict) and job.get("status") in ("queued", "running") and pid_alive(job.get("pid")):
                disk_tot += 1
    except Exception:
        pass

# 3. Non-archived run state.json (producing/reworking with alive PID)
runs_dir = data_dir / "runs"
if runs_dir.is_dir():
    for sp in runs_dir.rglob("state.json"):
        try:
            st = json.loads(sp.read_text(encoding="utf-8"))
            if st.get("is_archived"):
                continue
            if st.get("review_status") in ("producing", "reworking") and pid_alive((st.get("active_job") or {}).get("pid")):
                disk_tot += 1
        except Exception:
            pass

print(max(http_tot, disk_tot))
' "$HEALTH_JSON" "$DSH_DATA_DIR" 2>/dev/null || echo "__PARSE_ERR__")"
    if [ "$ACTIVE_CNT" = "__PARSE_ERR__" ]; then
      echo "[WARN] 检测到工作台正在运行，但健康检查或任务状态解析异常。为避免误杀正在进行的任务已取消停止，请确认后使用 --force。"
      exit 2
    fi
    if [ "$ACTIVE_CNT" -gt 0 ]; then
      echo "[WARN] 当前有 ${ACTIVE_CNT} 个任务正在后台进行中（制作/返工/写稿/选题或直播转写）！"
      echo "为避免中断任务，已取消停止。请等待完成后再停止，或使用 --force 强制停止（已完成步骤可断点续跑）。"
      exit 2
    fi
  fi
fi

STOPPED=0
if [ -f "$PID_FILE" ]; then
  PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
    kill "$PID" 2>/dev/null || true
    for _ in $(seq 1 24); do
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
    for _ in $(seq 1 12); do
      if ! kill -0 "$P" 2>/dev/null; then
        break
      fi
      sleep 0.25
    done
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
