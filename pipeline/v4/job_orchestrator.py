#!/usr/bin/env python3
"""Persistent Job Queue, Crash/Restart Recovery, Livestream Batch Creation, and Auto-Produce Orchestrator."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import threading
import time
import uuid
from typing import Any

from .broll_manager import run_broll_step
from .common import (
    atomic_write_json,
    compute_script_hash,
    init_or_load_state,
    is_legacy_archived_state,
    load_profile,
    read_state_readonly,
    update_state_atomic,
    utc_now_iso,
)
from .rework_engine import ReworkOverflowError, execute_rework_plan
from .step_audio import run_audio_step
from .step_lipsync import run_lipsync_step
from .step_render import run_render_step
from .step_script_gen import (
    _extract_transcript_excerpt,
    extract_merged_evidence,
    generate_script_three_stage,
    mine_topics_from_transcript,
)
from .script_structure import get_tier_spec, normalize_duration_tier
from .runtime_paths import get_pools_dir, sanitize_secret_text, get_runs_root
from .studio_config import get_transcript_roots, load_studio_settings
from .version_store import snapshot_current_to_version

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
POOLS_DIR: pathlib.Path | None = None  # Overridable in tests; None resolves dynamically via runtime_paths.get_pools_dir()


def _pools_dir() -> pathlib.Path:
    return POOLS_DIR if POOLS_DIR is not None else get_pools_dir()

VARIANT_ANGLES: list[tuple[str, str]] = [
    (
        "主线直击",
        "以最具冲击力的反常识结论开场，直接拆清直播原话背后的高校/导师真实规则与核心判断标准。",
    ),
    (
        "痛点避坑",
        "从学生最容易踩的坑和沉没成本反面切入，用原话中的真实案例算清走弯路的代价，强警示感，严禁复用主线版的开场句式。",
    ),
    (
        "实操破局",
        "从具体受众的可执行破局顺序切入，强调时间节点、优先级与先后取舍，严禁复用前作的标题和开头。",
    ),
    (
        "双非逆袭",
        "聚焦普通本科/双非或弱背景同学如何利用直播原话里的规则漏洞与信息差实现弯道超车，视角更贴近普通学生。",
    ),
    (
        "导师视角",
        "站在高校导师与夏令营面试官的考核压力与筛选心理切入，揭示导师真正看重和淘汰的底层标准。",
    ),
    (
        "低年级布局",
        "面向大一大二早鸟同学，从时间复利和提前避开无效内卷的角度拆解该如何提早卡位。",
    ),
    (
        "大三急救",
        "面向大三时间紧迫、简历偏空的冲刺同学，讲清最后阶段必须果断砍掉什么、死磕什么。",
    ),
    (
        "对比算账",
        "把两条不同准备路径的时间成本、考核权重与最终去向并排算清一笔硬账，用强烈反差推动判断。",
    ),
    (
        "案例复盘",
        "直接以直播原话中提到的真实个案/亲身经历开场，通过具体故事细节自然推导出可复用的保研策略。",
    ),
    (
        "破除误区",
        "专门拆解保研学生和家长最容易深信不疑的一个惯性误区，逐层纠偏直击决策盲区。",
    ),
]


def get_pool_path(transcript_path: pathlib.Path) -> pathlib.Path:
    tpath = transcript_path.resolve()
    h = hashlib.sha256(str(tpath).encode("utf-8")).hexdigest()[:10]
    slug = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff]+", "_", tpath.parent.name).strip("_")[:24] or "live"
    return _pools_dir() / f"{slug}_{h}.json"


def load_livestream_pool(transcript_path: pathlib.Path) -> dict[str, Any] | None:
    p = get_pool_path(transcript_path)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("topics"), list):
            return data
    except Exception:
        return None
    return None


def save_livestream_pool(transcript_path: pathlib.Path, pool_data: dict[str, Any]) -> pathlib.Path:
    pdir = _pools_dir()
    pdir.mkdir(parents=True, exist_ok=True)
    p = get_pool_path(transcript_path)
    atomic_write_json(p, pool_data)
    return p


def get_angles_cache_path(transcript_path: pathlib.Path, mother_topic_id: str) -> pathlib.Path:
    tpath = transcript_path.resolve()
    key = f"{tpath}::{mother_topic_id.strip()}"
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    slug = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff]+", "_", mother_topic_id.strip()).strip("_")[:20] or "mother"
    return _pools_dir() / "_angles" / f"{slug}_{h}.json"


def load_cached_derivative_angles(transcript_path: pathlib.Path, mother_topic_id: str) -> dict[str, Any] | None:
    p = get_angles_cache_path(transcript_path, mother_topic_id)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("angles"), list):
            return data
    except Exception:
        return None
    return None


def save_cached_derivative_angles(
    transcript_path: pathlib.Path,
    mother_topic_id: str,
    doc: dict[str, Any],
) -> pathlib.Path:
    p = get_angles_cache_path(transcript_path, mother_topic_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(p, doc)
    return p


def list_registered_transcript_paths(runs_root: pathlib.Path | None = None) -> set[pathlib.Path]:
    """Return resolved transcript paths already trusted via existing pools or run history.

    This guarantees historical tasks and cached mother-topic pools continue working
    seamlessly even after external personal paths are removed from default transcript_roots,
    without modifying any stored path hashes or breaking mother-topic grouping.
    """
    registered: set[pathlib.Path] = set()
    pdir = _pools_dir()
    if pdir.is_dir():
        for pf in pdir.glob("*.json"):
            try:
                doc = json.loads(pf.read_text(encoding="utf-8"))
                raw_tp = doc.get("transcript_path") if isinstance(doc, dict) else None
                if raw_tp:
                    tp = pathlib.Path(str(raw_tp)).expanduser().resolve()
                    if tp.is_file():
                        registered.add(tp)
            except Exception:
                continue

    rroot = (runs_root or get_runs_root()).resolve()
    if rroot.is_dir():
        for sp in rroot.rglob("state.json"):
            try:
                st = read_state_readonly(sp.parent) or {}
                src = st.get("source") or {}
                raw_tp = src.get("transcript_path")
                if raw_tp:
                    tp = pathlib.Path(str(raw_tp)).expanduser().resolve()
                    if tp.is_file():
                        registered.add(tp)
            except Exception:
                continue
    return registered


def is_allowed_transcript_path(
    transcript_path: pathlib.Path,
    runs_root: pathlib.Path | None = None,
) -> bool:
    """Check whether transcript_path is an existing file inside allowed roots or registered history."""
    try:
        tpath = transcript_path.expanduser().resolve()
    except Exception:
        return False
    if not tpath.is_file():
        return False
    roots = [r.resolve() for r in get_transcript_roots()]
    for r in roots:
        try:
            if tpath.is_relative_to(r):
                return True
        except Exception:
            if str(tpath).startswith(str(r)):
                return True
    return tpath in list_registered_transcript_paths(runs_root=runs_root)


def _validate_transcript_path(
    transcript_path: pathlib.Path,
    runs_root: pathlib.Path | None = None,
) -> pathlib.Path:
    tpath = transcript_path.expanduser().resolve()
    if not is_allowed_transcript_path(tpath, runs_root=runs_root):
        raise ValueError("所选直播文字稿不在允许的本地目录中或文件不存在")
    if len(tpath.read_text(encoding="utf-8", errors="ignore").strip()) < 200:
        raise ValueError("所选直播文字稿内容过短，无法提取有效原话依据")
    return tpath


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


class _DynamicConcurrencyGate:
    """Thread-safe context-manager semaphore supporting live max_concurrent hot-reload."""

    def __init__(self, limit: int) -> None:
        self._cond = threading.Condition()
        self._limit = max(1, int(limit))
        self._in_use = 0

    @property
    def _value(self) -> int:
        with self._cond:
            return max(0, self._limit - self._in_use)

    @property
    def limit(self) -> int:
        with self._cond:
            return self._limit

    def set_limit(self, new_limit: int) -> None:
        with self._cond:
            self._limit = max(1, min(8, int(new_limit)))
            self._cond.notify_all()

    def __enter__(self) -> "_DynamicConcurrencyGate":
        with self._cond:
            while self._in_use >= self._limit:
                self._cond.wait()
            self._in_use += 1
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        with self._cond:
            self._in_use = max(0, self._in_use - 1)
            self._cond.notify_all()


class StudioJobManager:
    """Thread-safe persistent job orchestrator with restart recovery, concurrency cap, and idempotency."""

    def __init__(self, runs_root: pathlib.Path) -> None:
        self.runs_root = runs_root.resolve()
        self.queue_file = self.runs_root / "_studio_jobs.json"
        self._lock = threading.Lock()
        self._active_threads: dict[str, threading.Thread] = {}
        self._jobs: dict[str, dict[str, Any]] = {}
        self._idempotency: dict[str, str] = {}
        settings = load_studio_settings()
        max_c = max(1, int((settings.get("concurrency") or {}).get("max_concurrent_jobs", 2)))
        self._sem = _DynamicConcurrencyGate(max_c)
        self._load_persisted_jobs()

    def update_max_concurrent(self, new_limit: int) -> int:
        self._sem.set_limit(new_limit)
        return self._sem.limit

    def _load_persisted_jobs(self) -> None:
        if not self.queue_file.is_file():
            return
        try:
            data = json.loads(self.queue_file.read_text(encoding="utf-8"))
            self._jobs = data.get("jobs") or {}
        except Exception:
            self._jobs = {}

    def _persist_jobs_unlocked(self) -> None:
        self.runs_root.mkdir(parents=True, exist_ok=True)
        # Keep recent 60 jobs
        items = list(self._jobs.items())[-60:]
        self._jobs = dict(items)
        atomic_write_json(self.queue_file, {"updated_at": utc_now_iso(), "jobs": self._jobs})

    def recover_orphaned_jobs(self) -> list[str]:
        """Scan persisted jobs & non-archived runs on startup; mark dead-PID running jobs as recoverable failed."""
        recovered: list[str] = []
        current_pid = os.getpid()

        with self._lock:
            changed = False
            for jid, j in self._jobs.items():
                if j.get("status") in ("queued", "running"):
                    jpid = j.get("pid")
                    if jpid != current_pid or jid not in self._active_threads:
                        j["status"] = "failed"
                        j["finished_at"] = utc_now_iso()
                        j["error"] = "服务重启导致任务中断，可重试继续"
                        recovered.append(jid)
                        changed = True
            if changed:
                self._persist_jobs_unlocked()

        if self.runs_root.is_dir():
            for sp in self.runs_root.rglob("state.json"):
                run_dir = sp.parent
                if run_dir.name.startswith("_"):
                    continue
                st = read_state_readonly(run_dir)
                if not st or is_legacy_archived_state(st):
                    continue
                rstatus = st.get("review_status")
                aj = st.get("active_job")
                if rstatus in ("producing", "reworking") or (aj and aj.get("status") == "running"):
                    aj_pid = (aj or {}).get("pid")
                    if aj_pid != current_pid or not _pid_alive(aj_pid):
                        prev_stage = (aj or {}).get("stage") or "unknown"

                        def _mark_recovered(s: dict[str, Any]) -> None:
                            s["review_status"] = "failed"
                            s["active_job"] = None
                            s["error_info"] = {
                                "stage": prev_stage,
                                "message_zh": "服务重启导致制作中断，已完成步骤已保留，点击重试可从断点继续",
                                "raw_error": "orphaned_active_job_on_restart",
                                "recoverable": True,
                                "occurred_at": utc_now_iso(),
                            }

                        update_state_atomic(run_dir, _mark_recovered)
                        recovered.append(run_dir.name)
                elif (
                    rstatus == "script_pending"
                    and not (run_dir / "script.json").is_file()
                    and ((st.get("steps") or {}).get("script") or {}).get("status") == "running"
                ):
                    def _mark_script_shell_failed(s: dict[str, Any]) -> None:
                        s["review_status"] = "failed"
                        s.setdefault("steps", {}).setdefault("script", {})["status"] = "failed"
                        s["error_info"] = {
                            "stage": "script",
                            "message_zh": "上次写稿因服务中断未完成，可点击重试重新生成文案",
                            "raw_error": "orphaned_script_generation_on_restart",
                            "recoverable": True,
                            "occurred_at": utc_now_iso(),
                        }

                    update_state_atomic(run_dir, _mark_script_shell_failed)
                    recovered.append(run_dir.name)
        return recovered

    def list_all_active_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                json.loads(json.dumps(j))
                for j in self._jobs.values()
                if j.get("status") in ("queued", "running")
            ]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return json.loads(json.dumps(j)) if j else None

    def list_batch_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            out = [
                json.loads(json.dumps(j))
                for j in self._jobs.values()
                if j.get("kind") == "livestream_batch"
            ]
            out.sort(key=lambda x: x.get("started_at") or "", reverse=True)
            return out[:15]

    def list_active_jobs_by_kind(self, kind: str) -> list[dict[str, Any]]:
        with self._lock:
            return [
                json.loads(json.dumps(j))
                for j in self._jobs.values()
                if j.get("kind") == kind and j.get("status") in ("queued", "running")
            ]

    def get_active_job_for_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            for j in reversed(list(self._jobs.values())):
                if j.get("run_id") == run_id and j.get("status") in ("queued", "running"):
                    return json.loads(json.dumps(j))
            return None

    def _update_job(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            j = self._jobs.get(job_id)
            if not j:
                return
            j.update(fields)
            self._persist_jobs_unlocked()

    def _append_log(self, job_id: str, msg: str) -> None:
        with self._lock:
            j = self._jobs.get(job_id)
            if not j:
                return
            logs = j.setdefault("logs", [])
            logs.append(f"[{utc_now_iso()[-9:-1]}] {msg}")
            if len(logs) > 200:
                j["logs"] = logs[-150:]
            self._persist_jobs_unlocked()

    def submit_auto_produce(
        self,
        run_id: str,
        run_dir: pathlib.Path,
        idempotency_key: str,
        force: bool = False,
        pause_after_audio: bool = False,
        resume_from_audio: bool = False,
    ) -> dict[str, Any]:
        """Submit background auto-produce job (only after script review approval & lock!)."""
        st = read_state_readonly(run_dir)
        if not st or not st.get("script_locked") or not st.get("approved_script_rev"):
            raise PermissionError("文案尚未通过审核并锁定，禁止进入自动出片流程")

        with self._lock:
            existing_jid = self._idempotency.get(idempotency_key)
            if existing_jid and existing_jid in self._jobs:
                ej = self._jobs[existing_jid]
                if ej.get("status") in ("queued", "running", "done"):
                    return json.loads(json.dumps(ej))
            for j in self._jobs.values():
                if j.get("run_id") == run_id and j.get("status") in ("queued", "running"):
                    return json.loads(json.dumps(j))

            job_id = f"prod_{uuid.uuid4().hex[:8]}"
            job = {
                "job_id": job_id,
                "kind": "auto_produce",
                "run_id": run_id,
                "status": "queued",
                "stage": "queued",
                "progress_label": "排队等待继续制作" if resume_from_audio else "排队等待制作",
                "pause_after_audio": bool(pause_after_audio),
                "resume_from_audio": bool(resume_from_audio),
                "pid": os.getpid(),
                "idempotency_key": idempotency_key,
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error": None,
                "logs": [],
            }
            self._jobs[job_id] = job
            self._idempotency[idempotency_key] = job_id
            self._persist_jobs_unlocked()

        def _set_run_stage(stage: str, label: str) -> None:
            self._update_job(job_id, status="running", stage=stage, progress_label=label)
            self._append_log(job_id, label)

            def _mut(s: dict[str, Any]) -> None:
                s["review_status"] = "producing"
                s["active_job"] = {
                    "job_id": job_id,
                    "type": "auto_produce",
                    "status": "running",
                    "stage": stage,
                    "progress_label": label,
                    "pid": os.getpid(),
                    "started_at": job["started_at"],
                }

            update_state_atomic(run_dir, _mut)

        def _worker() -> None:
            with self._sem:
                profile = load_profile()
                try:
                    if not resume_from_audio:
                        _set_run_stage("audio", "正在配音与音频质检")
                        run_audio_step(run_dir, profile, force=force, auto_heal=True)

                    if pause_after_audio and not resume_from_audio:
                        def _pause_mut(s: dict[str, Any]) -> None:
                            s["review_status"] = "audio_review_pending"
                            s["active_job"] = None
                            s["error_info"] = None

                        update_state_atomic(run_dir, _pause_mut)
                        self._update_job(
                            job_id,
                            status="done",
                            stage="audio_review_pending",
                            progress_label="配音与质检已完成，等待试听确认后继续做口型",
                            finished_at=utc_now_iso(),
                        )
                        return

                    _set_run_stage("broll", "正在匹配实拍画面与信息卡轨道")
                    run_broll_step(run_dir, profile, commit_usage=True, force=force)

                    def _on_lipsync_prog(done_n: int, total_n: int, seg_id: str | None) -> None:
                        lbl = (
                            f"正在生成人物露脸口型（{done_n}/{total_n} 段）"
                            if total_n > 0
                            else "正在生成人物露脸口型"
                        )
                        _set_run_stage("lipsync", lbl)

                    _set_run_stage("lipsync", "正在生成人物露脸口型")
                    run_lipsync_step(run_dir, profile, force=force, progress_cb=_on_lipsync_prog)

                    _set_run_stage("render", "正在分段并行合成成片并做全片校验")
                    verify = run_render_step(run_dir, profile, export_dir=None, force=True)
                    if not verify.get("pass"):
                        raise RuntimeError(f"全片校验未通过：{'; '.join(verify.get('hard_warnings') or [])}")

                    # Snapshot as v1 (NEVER auto-approve or auto-export!)
                    snapshot_current_to_version(run_dir, 1, rework_summary={"origin": "auto_produce"}, overwrite=True)

                    def _done_mut(s: dict[str, Any]) -> None:
                        s["video_version"] = max(1, int(s.get("video_version") or 0))
                        s["review_status"] = "video_pending"
                        s["active_job"] = None
                        s["error_info"] = None

                    update_state_atomic(run_dir, _done_mut)
                    self._update_job(
                        job_id,
                        status="done",
                        stage="done",
                        progress_label="已生成 v1，等待成片审核",
                        finished_at=utc_now_iso(),
                    )
                except Exception as e:
                    err_msg = sanitize_secret_text(str(e))
                    cur_stage = (self.get_job(job_id) or {}).get("stage") or "unknown"

                    def _fail_mut(s: dict[str, Any]) -> None:
                        s["review_status"] = "failed"
                        s["active_job"] = None
                        s["error_info"] = {
                            "stage": cur_stage,
                            "message_zh": _friendly_error_zh(cur_stage, err_msg),
                            "raw_error": err_msg,
                            "recoverable": True,
                            "occurred_at": utc_now_iso(),
                        }

                    update_state_atomic(run_dir, _fail_mut)
                    self._update_job(
                        job_id,
                        status="failed",
                        error=err_msg,
                        progress_label="制作异常已暂停",
                        finished_at=utc_now_iso(),
                    )
                    self._append_log(job_id, f"[失败] {err_msg}")
                finally:
                    with self._lock:
                        self._active_threads.pop(job_id, None)

        th = threading.Thread(target=_worker, daemon=True)
        with self._lock:
            self._active_threads[job_id] = th
        th.start()
        return self.get_job(job_id) or {}

    def submit_rework(
        self,
        run_id: str,
        run_dir: pathlib.Path,
        plan: dict[str, Any],
        idempotency_key: str,
        allow_overflow_recompute: bool = False,
    ) -> dict[str, Any]:
        """Submit background consolidated rework job producing v(N+1) without touching previous versions."""
        with self._lock:
            existing_jid = self._idempotency.get(idempotency_key)
            if existing_jid and existing_jid in self._jobs:
                ej = self._jobs[existing_jid]
                if ej.get("status") in ("queued", "running", "done"):
                    return json.loads(json.dumps(ej))
            for j in self._jobs.values():
                if j.get("run_id") == run_id and j.get("status") in ("queued", "running"):
                    raise RuntimeError("当前视频已有任务正在运行，请等待完成后再提交返工")

            job_id = f"rwk_{uuid.uuid4().hex[:8]}"
            job = {
                "job_id": job_id,
                "kind": "rework",
                "run_id": run_id,
                "status": "queued",
                "stage": "queued",
                "progress_label": "排队等待返工",
                "pid": os.getpid(),
                "idempotency_key": idempotency_key,
                "started_at": utc_now_iso(),
                "finished_at": None,
                "error": None,
                "overflow_required": None,
                "logs": [],
            }
            self._jobs[job_id] = job
            self._idempotency[idempotency_key] = job_id
            self._persist_jobs_unlocked()

        def _prog(stage: str, label: str) -> None:
            self._update_job(job_id, status="running", stage=stage, progress_label=label)
            self._append_log(job_id, label)

            def _mut(s: dict[str, Any]) -> None:
                s["review_status"] = "reworking"
                s["active_job"] = {
                    "job_id": job_id,
                    "type": "rework",
                    "status": "running",
                    "stage": stage,
                    "progress_label": label,
                    "pid": os.getpid(),
                    "started_at": job["started_at"],
                }

            update_state_atomic(run_dir, _mut)

        def _worker() -> None:
            with self._sem:
                profile = load_profile()
                try:
                    _prog("rework", "正在执行局部返工")
                    res = execute_rework_plan(
                        run_dir,
                        plan,
                        profile,
                        allow_overflow_recompute=allow_overflow_recompute,
                        progress_cb=_prog,
                    )
                    # Only clear submitted executable drafts AFTER rework succeeds (if rework fails, user drafts stay intact!)
                    src_ver = str(plan.get("_source_version") or "").strip()
                    if src_ver:
                        try:
                            draft_path = run_dir / "rework_drafts.json"
                            doc = json.loads(draft_path.read_text(encoding="utf-8")) if draft_path.is_file() else {"by_version": {}}
                            doc.setdefault("by_version", {})[src_ver] = list(plan.get("unsupported_items") or [])
                            atomic_write_json(draft_path, doc)
                        except Exception:
                            pass
                    self._update_job(
                        job_id,
                        status="done",
                        stage="done",
                        progress_label=f"已生成 {res['new_version']}，待成片审核",
                        result=res,
                        finished_at=utc_now_iso(),
                    )
                except ReworkOverflowError as oe:
                    def _ov_mut(s: dict[str, Any]) -> None:
                        s["review_status"] = "video_pending"
                        s["active_job"] = None

                    update_state_atomic(run_dir, _ov_mut)
                    self._update_job(
                        job_id,
                        status="needs_confirm",
                        stage="overflow",
                        progress_label="配音超长需确认重算后续口型",
                        error=sanitize_secret_text(str(oe)),
                        overflow_required={
                            "message": sanitize_secret_text(str(oe)),
                            "overflow_details": oe.overflow_details,
                            "affected_anchors": oe.affected_anchors,
                            "est_extra_cost_cny": oe.est_extra_cost_cny,
                        },
                        finished_at=utc_now_iso(),
                    )
                except Exception as e:
                    err_msg = sanitize_secret_text(str(e))

                    def _fail_mut(s: dict[str, Any]) -> None:
                        # Previous version remains intact and playable!
                        s["review_status"] = "video_pending" if (s.get("video_version") or 0) > 0 else "failed"
                        s["active_job"] = None
                        s["error_info"] = {
                            "stage": "rework",
                            "message_zh": f"返工未完成，已自动保留上一版本成片：{err_msg}",
                            "raw_error": err_msg,
                            "recoverable": True,
                            "occurred_at": utc_now_iso(),
                        }

                    update_state_atomic(run_dir, _fail_mut)
                    self._update_job(
                        job_id,
                        status="failed",
                        error=err_msg,
                        progress_label="返工失败（已保留旧版）",
                        finished_at=utc_now_iso(),
                    )
                finally:
                    with self._lock:
                        self._active_threads.pop(job_id, None)

        th = threading.Thread(target=_worker, daemon=True)
        with self._lock:
            self._active_threads[job_id] = th
        th.start()
        return self.get_job(job_id) or {}

    def get_active_analyze_job(self, transcript_path: pathlib.Path) -> dict[str, Any] | None:
        tstr = str(transcript_path.resolve())
        with self._lock:
            for j in reversed(list(self._jobs.values())):
                if (
                    j.get("kind") == "livestream_analyze"
                    and j.get("transcript_path") == tstr
                    and j.get("status") in ("queued", "running")
                ):
                    return json.loads(json.dumps(j))
        return None

    def submit_livestream_analyze(
        self,
        transcript_path: pathlib.Path,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Analyze a livestream transcript adaptively into a persistent mother-topic pool (no script writing yet)."""
        tpath = _validate_transcript_path(transcript_path, runs_root=self.runs_root)

        with self._lock:
            # Reuse in-flight analyze job for the same transcript
            for j in self._jobs.values():
                if (
                    j.get("kind") == "livestream_analyze"
                    and j.get("transcript_path") == str(tpath)
                    and j.get("status") in ("queued", "running")
                ):
                    return json.loads(json.dumps(j))

            job_id = f"analyze_{uuid.uuid4().hex[:8]}"
            job = {
                "job_id": job_id,
                "kind": "livestream_analyze",
                "live_name": tpath.parent.name,
                "transcript_path": str(tpath),
                "status": "queued",
                "stage": "analyzing",
                "progress_pct": 3,
                "progress_label": f"准备通读「{tpath.parent.name}」并拆解原始母料",
                "partial_topics": [],
                "stream_chars": 0,
                "elapsed_sec": 0.0,
                "pid": os.getpid(),
                "idempotency_key": idempotency_key,
                "started_at": utc_now_iso(),
                "finished_at": None,
                "topic_count": 0,
                "est_cost_cny": 0.0,
                "analyzed_at": None,
                "error": None,
                "logs": [],
            }
            self._jobs[job_id] = job
            self._idempotency[idempotency_key] = job_id
            self._persist_jobs_unlocked()

        def _worker() -> None:
            t0 = time.monotonic()
            with self._sem:
                try:
                    self._update_job(
                        job_id,
                        status="running",
                        stage="analyzing",
                        progress_pct=6,
                        progress_label=f"正在准备「{tpath.parent.name}」全文数据…",
                    )

                    def _on_progress(done: int, total: int, text: str) -> None:
                        pct = int(max(5, min(96, round((done / max(1, total)) * 100))))
                        with self._lock:
                            j = self._jobs.get(job_id)
                            if j:
                                j["progress_pct"] = max(int(j.get("progress_pct") or 0), pct)
                                j["progress_label"] = text
                                j["elapsed_sec"] = round(time.monotonic() - t0, 1)

                    def _on_partial_topic(_new_topic: dict[str, Any], all_topics: list[dict[str, Any]], stream_chars: int) -> None:
                        with self._lock:
                            j = self._jobs.get(job_id)
                            if j:
                                j["partial_topics"] = all_topics
                                j["topic_count"] = len(all_topics)
                                j["stream_chars"] = stream_chars
                                j["elapsed_sec"] = round(time.monotonic() - t0, 1)

                    tmp_out = _pools_dir() / f"_work_{job_id}"
                    mined = mine_topics_from_transcript(
                        tpath,
                        tmp_out,
                        num_topics=None,
                        progress_cb=_on_progress,
                        on_partial_topic=_on_partial_topic,
                    )
                    topics = mined.get("topics") or []
                    if not topics:
                        raise RuntimeError("本场直播未提取到具备足够事实依据的独立母料")

                    analyzed_at = utc_now_iso()
                    pool_doc = {
                        "pool_id": get_pool_path(tpath).stem,
                        "live_name": tpath.parent.name,
                        "transcript_path": str(tpath),
                        "transcript_lines": int(mined.get("transcript_lines") or 0),
                        "analyzed_at": analyzed_at,
                        "est_cost_cny": float(mined.get("est_cost_cny") or 0.0),
                        "mined_by": mined.get("mined_by"),
                        "topics": topics,
                    }
                    save_livestream_pool(tpath, pool_doc)
                    self._update_job(
                        job_id,
                        status="done",
                        stage="done",
                        progress_pct=100,
                        partial_topics=topics,
                        topic_count=len(topics),
                        est_cost_cny=pool_doc["est_cost_cny"],
                        analyzed_at=analyzed_at,
                        elapsed_sec=round(time.monotonic() - t0, 1),
                        progress_label=f"分析完成：共拆出 {len(topics)} 个独立原始母料",
                        finished_at=utc_now_iso(),
                    )
                except Exception as e:
                    self._update_job(
                        job_id,
                        status="failed",
                        error=str(e),
                        elapsed_sec=round(time.monotonic() - t0, 1),
                        progress_label=f"母料分析失败：{e}",
                        finished_at=utc_now_iso(),
                    )
                finally:
                    with self._lock:
                        self._active_threads.pop(job_id, None)

        th = threading.Thread(target=_worker, daemon=True)
        with self._lock:
            self._active_threads[job_id] = th
        th.start()
        return self.get_job(job_id) or {}

    def submit_livestream_batch(
        self,
        transcript_path: pathlib.Path,
        num_topics: int,
        exclude_titles: list[str],
        idempotency_key: str,
        selected_items: list[dict[str, Any]] | None = None,
        existing_angles_by_topic: dict[str, list[str]] | None = None,
        existing_max_variant_by_topic: dict[str, int] | None = None,
        duration_tier: str = "short",
        merge_mode: bool = False,
        merge_title: str | None = None,
    ) -> dict[str, Any]:
        """Generate scripts (short/medium/long, single or multi-mother merged) into review queue."""
        tpath = _validate_transcript_path(transcript_path, runs_root=self.runs_root)
        tier = normalize_duration_tier(duration_tier)

        # Normalize user-picked mother topics & explicitly chosen derivative angles (or merged long-form topic)
        expanded_plan: list[dict[str, Any]] | None = None
        if selected_items is not None:
            if merge_mode and len(selected_items) >= 2:
                raw_topics = [
                    (it.get("topic") if isinstance(it.get("topic"), dict) else it)
                    for it in selected_items
                    if isinstance(it, dict)
                ]
                _, merged_ranges, _ = extract_merged_evidence(tpath, raw_topics)
                mother_ids = [str(t.get("topic_id") or f"topic_{i:02d}").strip() for i, t in enumerate(raw_topics, start=1)]
                mother_names = [
                    str(t.get("topic_name") or f"{t.get('title_line1', '')} {t.get('title_line2', '')}".strip() or mid)
                    for t, mid in zip(raw_topics, mother_ids)
                ]
                merged_points: list[str] = []
                for t in raw_topics:
                    for cp in (t.get("core_points") or []):
                        s_cp = str(cp).strip()
                        if s_cp and s_cp not in merged_points:
                            merged_points.append(s_cp)
                joined_name = (merge_title or "").strip() or " + ".join(mother_names[:3])
                if len(mother_names) > 3 and not merge_title:
                    joined_name += f" 等{len(mother_names)}个母料"
                merged_topic = {
                    "topic_id": "merged_" + "_".join(mother_ids[:3])[:28],
                    "topic_name": joined_name[:40],
                    "title_line1": str(raw_topics[0].get("title_line1") or joined_name[:11]),
                    "title_line2": str(raw_topics[0].get("title_line2") or "深度拆解完整路径"),
                    "hook": str(raw_topics[0].get("hook") or ""),
                    "core_points": merged_points[:12],
                    "audience": str(raw_topics[0].get("audience") or ""),
                    "line_ranges": [list(p) for p in merged_ranges],
                    "merged_mother_ids": mother_ids,
                    "merged_mother_titles": mother_names,
                }
                expanded_plan = [{
                    "topic": merged_topic,
                    "mother_topic_id": merged_topic["topic_id"],
                    "variant_index": 1,
                    "is_multi_variant": False,
                    "angle_name": "多母料专题合写",
                    "angle_desc": "",
                    "duration_tier": tier,
                    "merged_mothers": [{"topic_id": mid, "title": mtitle} for mid, mtitle in zip(mother_ids, mother_names)],
                }]
            else:
                expanded_plan = []
                for idx, item in enumerate(selected_items, start=1):
                    if not isinstance(item, dict):
                        continue
                    topic_data = item.get("topic") if isinstance(item.get("topic"), dict) else item
                    item_tier = normalize_duration_tier(item.get("duration_tier") or tier)
                    custom_angle = str(item.get("custom_angle") or "").strip()
                    mother_id = str(topic_data.get("topic_id") or f"topic_{idx:02d}").strip()
                    prior_angles = list((existing_angles_by_topic or {}).get(mother_id) or [])
                    prior_count = len(prior_angles)
                    prior_max_var = int((existing_max_variant_by_topic or {}).get(mother_id) or prior_count)
                    base_variant = max(prior_count, prior_max_var)

                    raw_selected_angles = item.get("selected_angles")
                    if isinstance(raw_selected_angles, list) and len(raw_selected_angles) > 0:
                        for v_i, ang in enumerate(raw_selected_angles[:12]):
                            if not isinstance(ang, dict):
                                continue
                            angle_name = str(ang.get("name") or "").strip()
                            if not angle_name:
                                continue
                            angle_desc = str(ang.get("description") or "").strip()
                            hook_preview = str(ang.get("hook_preview") or "").strip()
                            if not angle_desc:
                                angle_desc = (
                                    f"严格围绕「{angle_name}」这一差异化切入视角重组直播原话，"
                                    "更换全新标题与前3秒钩子，严禁与已有分档撞稿。"
                                )
                            parts = [angle_desc]
                            if hook_preview:
                                parts.append(f"参考开场切口：{hook_preview}")
                            if custom_angle:
                                parts.append(f"额外侧重：{custom_angle}")
                            expanded_plan.append({
                                "topic": topic_data,
                                "mother_topic_id": mother_id,
                                "variant_index": base_variant + v_i + 1,
                                "is_multi_variant": True,
                                "angle_name": angle_name,
                                "angle_desc": "；".join(parts),
                                "duration_tier": item_tier,
                            })
                    else:
                        cnt = max(1, min(12, int(item.get("count") or 1)))
                        for v_i in range(cnt):
                            global_var_idx = base_variant + v_i
                            angle_name, angle_desc = VARIANT_ANGLES[global_var_idx % len(VARIANT_ANGLES)]
                            full_angle_desc = f"{angle_desc}（额外侧重：{custom_angle}）" if custom_angle else angle_desc
                            expanded_plan.append({
                                "topic": topic_data,
                                "mother_topic_id": mother_id,
                                "variant_index": global_var_idx + 1,
                                "is_multi_variant": cnt > 1 or prior_count > 0,
                                "angle_name": angle_name,
                                "angle_desc": full_angle_desc,
                                "duration_tier": item_tier,
                            })
            if not expanded_plan:
                raise ValueError("请至少勾选 1 个切入角度或原始母料再开始写稿")
            effective_total = len(expanded_plan)
        else:
            effective_total = max(1, min(10, int(num_topics)))

        with self._lock:
            existing_jid = self._idempotency.get(idempotency_key)
            if existing_jid and existing_jid in self._jobs:
                ej = self._jobs[existing_jid]
                if ej.get("status") in ("queued", "running"):
                    return json.loads(json.dumps(ej))

            live_slug = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "_", tpath.parent.name).strip("_")
            live_slug = re.sub(r"_+", "_", live_slug)[:18].strip("_") or "live"
            job_id = f"batch_{uuid.uuid4().hex[:8]}"
            batch_id = f"live_{live_slug}_{time.strftime('%m%d_%H%M%S')}_{job_id[-4:]}"
            job = {
                "job_id": job_id,
                "kind": "livestream_batch",
                "batch_id": batch_id,
                "live_name": tpath.parent.name,
                "transcript_path": str(tpath),
                "num_topics": effective_total,
                "status": "queued",
                "stage": "writing" if expanded_plan is not None else "mining",
                "progress_label": (
                    f"准备根据所选母料生成 {effective_total} 篇口播稿"
                    if expanded_plan is not None
                    else "正在从直播中提炼选题"
                ),
                "pid": os.getpid(),
                "idempotency_key": idempotency_key,
                "started_at": utc_now_iso(),
                "finished_at": None,
                "created_runs": [],
                "failed_topics": [],
                "error": None,
                "logs": [],
            }
            self._jobs[job_id] = job
            self._idempotency[idempotency_key] = job_id
            self._persist_jobs_unlocked()

        def _worker() -> None:
            with self._sem:
                profile = load_profile()
                batch_dir = self.runs_root / batch_id
                batch_dir.mkdir(parents=True, exist_ok=True)
                try:
                    if expanded_plan is not None:
                        work_items = expanded_plan
                    else:
                        self._update_job(job_id, status="running", stage="mining", progress_label=f"正在提炼「{tpath.parent.name}」的选题")
                        mined = mine_topics_from_transcript(
                            tpath,
                            batch_dir / "_mined",
                            num_topics=effective_total,
                            exclude_titles=exclude_titles,
                        )
                        topics = mined.get("topics") or []
                        if not topics:
                            raise RuntimeError("未能从本场直播提取到有效选题")
                        work_items = [
                            {
                                "topic": t,
                                "mother_topic_id": str(t.get("topic_id") or f"topic_{i:02d}"),
                                "variant_index": 1,
                                "is_multi_variant": False,
                                "angle_name": "主线直击",
                                "angle_desc": "",
                            }
                            for i, t in enumerate(topics, start=1)
                        ]

                    # Track generated angles per mother_topic_id across this batch so 2nd/3rd derivatives never collide
                    angles_tracker: dict[str, list[str]] = {
                        k: list(v) for k, v in (existing_angles_by_topic or {}).items()
                    }
                    total = len(work_items)
                    self._update_job(job_id, status="running", stage="writing", progress_label=f"正在生成第 1/{total} 篇口播稿")

                    for idx, w in enumerate(work_items, start=1):
                        t = w["topic"]
                        mother_id = w["mother_topic_id"]
                        var_idx = int(w["variant_index"])
                        is_multi = bool(w["is_multi_variant"])
                        angle_name = str(w.get("angle_name") or "")
                        angle_desc = str(w.get("angle_desc") or "")
                        item_tier = normalize_duration_tier(w.get("duration_tier") or tier)
                        tier_label = get_tier_spec(item_tier, profile)["label"]

                        base_slug = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "_", str(mother_id or f"topic_{idx:02d}")).strip("_")
                        base_slug = re.sub(r"_+", "_", base_slug)[:24].strip("_") or f"topic_{idx:02d}"
                        tid = f"{base_slug}_c{var_idx}" if is_multi else base_slug
                        run_dir = batch_dir / tid
                        n = 2
                        while run_dir.exists():
                            run_dir = batch_dir / f"{tid}_{n}"
                            n += 1
                        run_dir.mkdir(parents=True, exist_ok=True)
                        line_ranges = t.get("line_ranges") or []
                        valid_pairs = [(int(p[0]), int(p[1])) for p in line_ranges if isinstance(p, (list, tuple)) and len(p) == 2]
                        evidence = _extract_transcript_excerpt(tpath, valid_pairs) if valid_pairs else ""

                        mother_title = (
                            str(t.get("topic_name") or "").strip()
                            or str(t.get("mother_title") or "").strip()
                            or f"{t.get('title_line1', '')} {t.get('title_line2', '')}".strip()
                        )
                        source_meta = {
                            "transcript_path": str(tpath),
                            "live_name": tpath.parent.name,
                            "batch_id": batch_id,
                            "duration_tier": item_tier,
                            "line_ranges": [list(p) for p in valid_pairs],
                            "mother_topic_id": mother_id,
                            "mother_title": mother_title,
                            "merged_mothers": w.get("merged_mothers") or [],
                            "variant_index": var_idx,
                            "variant_angle": angle_name if is_multi else None,
                        }
                        brief = f"{t.get('title_line1', '')} / {t.get('title_line2', '')}\n钩子：{t.get('hook', '')}\n要点：{'；'.join(t.get('core_points') or [])}"
                        topic_obj = {
                            "topic_id": run_dir.name,
                            "duration_tier": item_tier,
                            "mother_topic_id": mother_id,
                            "mother_title": mother_title,
                            "merged_mothers": w.get("merged_mothers") or [],
                            "variant_index": var_idx,
                            "variant_angle": angle_name if is_multi else None,
                            "title_line1": t.get("title_line1", ""),
                            "title_line2": t.get("title_line2", ""),
                            "hook": t.get("hook", ""),
                            "core_points": t.get("core_points") or [],
                            "audience": t.get("audience", ""),
                            "topic_brief": brief,
                            "transcript": str(tpath),
                            "line_ranges": [list(p) for p in valid_pairs],
                            "created_at": utc_now_iso(),
                        }
                        atomic_write_json(run_dir / "topic.json", topic_obj)
                        init_or_load_state(
                            run_dir,
                            topic_id=run_dir.name,
                            profile_id=profile["account_id"],
                            review_status="script_pending",
                            source=source_meta,
                            is_archived=False,
                        )
                        angle_hint = f"（第 {var_idx} 创·{angle_name}）" if is_multi else f"（{tier_label}）"
                        self._update_job(
                            job_id,
                            stage="writing",
                            progress_label=f"正在生成第 {idx}/{total} 篇口播稿{angle_hint}",
                        )

                        if len(evidence.strip()) < 30:
                            def _no_ev(s: dict[str, Any]) -> None:
                                s["review_status"] = "failed"
                                s["error_info"] = {
                                    "stage": "script",
                                    "message_zh": "该选题缺少有效直播原话区间，已停止生成（拒绝凭空编造）",
                                    "raw_error": "missing_valid_line_ranges",
                                    "recoverable": True,
                                    "occurred_at": utc_now_iso(),
                                }

                            update_state_atomic(run_dir, _no_ev)
                            with self._lock:
                                self._jobs[job_id]["failed_topics"].append({"run_dir": str(run_dir), "reason": "缺少有效直播原话依据"})
                                self._persist_jobs_unlocked()
                            continue

                        try:
                            prior_list = angles_tracker.setdefault(mother_id, [])
                            script = generate_script_three_stage(
                                topic_brief=brief,
                                evidence_quotes=evidence,
                                out_run_dir=run_dir,
                                profile=profile,
                                variation_directive=(f"{angle_name}：{angle_desc}" if is_multi else None),
                                existing_angles=(prior_list if prior_list else None),
                                duration_tier=item_tier,
                            )
                            # Record newly generated angle so subsequent derivatives of the same mother topic diverge cleanly
                            gen_t = script.get("title_recommended") or {}
                            first_seg = ((script.get("segments") or [{}])[0]).get("text", "")
                            prior_list.append(
                                f"标题《{gen_t.get('line1', '')} {gen_t.get('line2', '')}》｜开场：{first_seg[:36]}"
                            )
                            shash = compute_script_hash(script)

                            def _ready(s: dict[str, Any]) -> None:
                                s["review_status"] = "script_pending"
                                s["script_rev"] = 1
                                s["script_hash"] = shash
                                s["error_info"] = None

                            update_state_atomic(run_dir, _ready)
                            with self._lock:
                                self._jobs[job_id]["created_runs"].append(f"{batch_id}__{run_dir.name}")
                                self._persist_jobs_unlocked()
                        except Exception as te:
                            def _tfail(s: dict[str, Any]) -> None:
                                s["review_status"] = "failed"
                                s["error_info"] = {
                                    "stage": "script",
                                    "message_zh": f"写稿失败，可单独点击重试：{te}",
                                    "raw_error": str(te),
                                    "recoverable": True,
                                    "occurred_at": utc_now_iso(),
                                }

                            update_state_atomic(run_dir, _tfail)
                            with self._lock:
                                self._jobs[job_id]["failed_topics"].append({"run_dir": str(run_dir), "reason": str(te)})
                                self._persist_jobs_unlocked()

                    with self._lock:
                        created_cnt = len(self._jobs[job_id]["created_runs"])
                        failed_list = list(self._jobs[job_id]["failed_topics"])
                    if created_cnt == 0 and failed_list:
                        first_reason = str(failed_list[0].get("reason") or "写稿全部失败")
                        self._update_job(
                            job_id,
                            status="failed",
                            stage="failed",
                            error=first_reason,
                            progress_label=f"写稿失败（共 {len(failed_list)} 篇均未成功）：{first_reason[:120]}",
                            finished_at=utc_now_iso(),
                        )
                    else:
                        fail_note = f"（另有 {len(failed_list)} 篇失败可单独重试）" if failed_list else ""
                        self._update_job(
                            job_id,
                            status="done",
                            stage="done",
                            progress_label=f"本批完成：已生成 {created_cnt} 条待审文案{fail_note}",
                            finished_at=utc_now_iso(),
                        )
                except Exception as e:
                    self._update_job(
                        job_id,
                        status="failed",
                        error=str(e),
                        progress_label=f"提炼失败：{e}",
                        finished_at=utc_now_iso(),
                    )
                finally:
                    with self._lock:
                        self._active_threads.pop(job_id, None)

        th = threading.Thread(target=_worker, daemon=True)
        with self._lock:
            self._active_threads[job_id] = th
        th.start()
        return self.get_job(job_id) or {}


def _friendly_error_zh(stage: str, raw_error: str) -> str:
    low = raw_error.lower()
    if "balance" in low or "insufficient" in low or "余额" in raw_error:
        if "minimax" in low or stage == "audio":
            return "MiniMax 语音合成余额不足，制作已暂停（未进入付费对口型）；前往「设置」→ MiniMax「去充值」充值后点「从断点重试」即可继续"
        if "wavespeed" in low:
            return "WaveSpeedAI 人物对口型余额不足，制作已暂停（已完成配音与已提交任务自动复用）；前往「设置」→ WaveSpeedAI「去充值」充值后点「从断点重试」即可继续"
        if "runninghub" in low:
            return "RunningHub 人物对口型余额不足，制作已暂停（已完成配音与已提交任务自动复用）；前往「设置」→ RunningHub「去充值」充值后点「从断点重试」即可继续"
        if "atlas" in low:
            return "Atlas Cloud 余额不足，请前往「设置」→ Atlas Cloud「去充值」充值后重试"
        if "deepseek" in low:
            return "DeepSeek 官方余额不足，请前往「设置」→ DeepSeek「去充值」充值后重试"
        if stage == "lipsync":
            return "人物对口型服务余额不足，制作已暂停；前往「设置」对应服务商充值后点「从断点重试」即可继续"
        return "外部服务余额不足，制作已暂停，前往「设置」充值后可从断点重试"
    if stage == "audio":
        return f"配音或音频质检未通过（未进入付费对口型）：{raw_error}"
    if stage == "broll":
        return f"实拍素材匹配异常：{raw_error}"
    if stage == "lipsync":
        return f"人物口型生成中断（已记录任务号，重试将优先对账不盲目重发）：{raw_error}"
    if stage == "render":
        return f"成片合成或全片校验未通过：{raw_error}"
    return f"制作中断：{raw_error}"
