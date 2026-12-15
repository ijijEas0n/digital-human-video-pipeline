#!/usr/bin/env python3
"""Livestream Media Discovery, Deduplicated Offline Whisper Auto-Transcription, and Safe Cleanup.

Design guarantees:
1. Fingerprint deduplication: every media file is fingerprinted by (size + head 64KB + tail 64KB).
   Once transcribed to `livestreams/<safe_name>/normalized.txt` + `transcribe_meta.json`, it is
   NEVER re-transcribed automatically.
2. Atomic writes: transcripts are written to `.tmp` and atomically replaced only upon full completion,
   preventing partial/corrupted files after interruption.
3. Strict data integrity on cleanup:
   - `media_only` deletes ONLY the managed source media file inside `livestreams/` and ONLY after a
     valid `normalized.txt` is safely on disk; `normalized.txt`, `_pools/`, and `runs/` stay intact.
   - `transcript_and_pool` is allowed ONLY for managed transcripts inside `livestreams/` with ZERO
     linked non-archived runs in `runs/`; never touches external directories or `runs/`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from .common import atomic_write_json, is_legacy_archived_state, load_profile, read_state_readonly, utc_now_iso
from .job_orchestrator import get_pool_path
from .runtime_paths import get_hf_cache_dir, get_livestreams_root, get_runs_root

MEDIA_EXTENSIONS = {".mp4", ".mov", ".mkv", ".m4a", ".mp3", ".wav", ".aac", ".flac", ".webm"}
DEFAULT_INITIAL_PROMPT = "以下是保研、考研、科研论文、学科竞赛与高校规划的中文直播口播内容，请使用规范简体中文和标点。"


def sanitize_live_name(name: str) -> str:
    safe = re.sub(r"[\\/:*?\"<>|\n\r\t]+", "_", (name or "").strip()).strip(" ._")[:60]
    return safe or "livestream"


def compute_media_fingerprint(media_path: pathlib.Path) -> str:
    """Fast deterministic fingerprint (<2ms even for 3GB MP4): sha256(size + head 64KB + tail 64KB)."""
    p = media_path.resolve()
    st = p.stat()
    size = st.st_size
    h = hashlib.sha256()
    h.update(f"size:{size}:".encode("utf-8"))
    chunk_sz = 65536
    with p.open("rb") as f:
        head = f.read(chunk_sz)
        h.update(head)
        if size > chunk_sz:
            f.seek(max(0, size - chunk_sz))
            tail = f.read(chunk_sz)
            h.update(tail)
    return h.hexdigest()[:16]


def probe_media_duration(media_path: pathlib.Path) -> float:
    """Probe media duration in seconds using ffprobe; returns 0.0 on failure."""
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        val = (res.stdout or "").strip()
        return max(0.0, float(val)) if val else 0.0
    except Exception:
        return 0.0


def _read_meta(meta_path: pathlib.Path) -> dict[str, Any] | None:
    if not meta_path.is_file():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def is_valid_transcript_lines(lines: list[str]) -> bool:
    """Single source of truth for transcript validity across import, transcription, listing, and cleanup."""
    non_empty = [ln.strip() for ln in lines if ln and ln.strip()]
    total_chars = sum(len(ln) for ln in non_empty)
    return len(non_empty) >= 20 or (len(non_empty) >= 5 and total_chars >= 200) or total_chars >= 300


def _is_valid_transcript(txt_path: pathlib.Path) -> tuple[bool, int]:
    if not txt_path.is_file():
        return False, 0
    try:
        lines = txt_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        return is_valid_transcript_lines(lines), len(lines)
    except Exception:
        return False, 0


def load_transcribe_meta_index(livestreams_root: pathlib.Path | None = None) -> dict[str, dict[str, Any]]:
    """Index all valid transcribe_meta.json records under livestreams_root.

    Returns dict with:
      - by_fp: {media_fp: record}
      - by_transcript: {resolved_transcript_path_str: record}
      - by_media_path: {resolved_source_media_path_str: record}
    """
    lroot = (livestreams_root or get_livestreams_root()).resolve()
    by_fp: dict[str, dict[str, Any]] = {}
    by_transcript: dict[str, dict[str, Any]] = {}
    by_media_path: dict[str, dict[str, Any]] = {}
    if not lroot.is_dir():
        return {"by_fp": by_fp, "by_transcript": by_transcript, "by_media_path": by_media_path}

    for mp in lroot.rglob("transcribe_meta.json"):
        if "_pools" in mp.parts:
            continue
        meta = _read_meta(mp)
        if not meta:
            continue
        txt_path = mp.parent / "normalized.txt"
        valid, line_count = _is_valid_transcript(txt_path)
        rec = dict(meta)
        rec["meta_path"] = str(mp.resolve())
        rec["transcript_path"] = str(txt_path.resolve())
        rec["transcript_valid"] = valid
        rec["lines"] = line_count if valid else int(rec.get("lines") or 0)
        src_raw = rec.get("source_media_path")
        src_exists = False
        src_size = int(rec.get("source_media_size_bytes") or 0)
        if src_raw:
            sp = pathlib.Path(str(src_raw)).expanduser()
            if sp.is_file():
                src_exists = True
                try:
                    src_size = sp.stat().st_size
                except Exception:
                    pass
                by_media_path[str(sp.resolve())] = rec
        rec["source_media_exists"] = src_exists
        rec["source_media_size_bytes"] = src_size
        fp = str(rec.get("media_fp") or "").strip()
        if fp and valid:
            by_fp[fp] = rec
        if txt_path.is_file():
            by_transcript[str(txt_path.resolve())] = rec
    return {"by_fp": by_fp, "by_transcript": by_transcript, "by_media_path": by_media_path}


def count_linked_runs(
    transcript_path: pathlib.Path,
    runs_root: pathlib.Path | None = None,
) -> list[dict[str, str]]:
    """Return non-archived runs referencing transcript_path (never deletes or mutates anything)."""
    tpath = transcript_path.expanduser().resolve()
    tpath_str = str(tpath)
    rroot = (runs_root or get_runs_root()).resolve()
    linked: list[dict[str, str]] = []
    if not rroot.is_dir():
        return linked

    for sp in rroot.rglob("state.json"):
        run_dir = sp.parent
        if run_dir.name.startswith("_"):
            continue
        st = read_state_readonly(run_dir)
        if not st:
            continue
        # Only ignore legacy pre-studio runs without review_status; PROTECT user_archived runs because users can restore them!
        if is_legacy_archived_state(st) and st.get("archived_reason") != "user_archived":
            continue
        src = st.get("source") or {}
        raw_tp = src.get("transcript_path")
        if not raw_tp:
            topic_p = run_dir / "topic.json"
            if topic_p.is_file():
                try:
                    td = json.loads(topic_p.read_text(encoding="utf-8"))
                    raw_tp = td.get("transcript") if isinstance(td, dict) else None
                except Exception:
                    raw_tp = None
        if not raw_tp:
            continue
        try:
            cand = str(pathlib.Path(str(raw_tp)).expanduser().resolve())
        except Exception:
            cand = str(raw_tp)
        if cand == tpath_str:
            linked.append({
                "run_dir": str(run_dir),
                "name": run_dir.name,
                "review_status": str(st.get("review_status") or ""),
            })
    return linked


def _split_transcript_segment(text: str) -> list[str]:
    txt = re.sub(r"\s+", " ", (text or "").strip())
    if not txt:
        return []
    if len(txt) <= 90:
        return [txt]
    parts = [p.strip() for p in re.split(r"(?<=[。！？!?；;])\s*", txt) if p.strip()]
    out: list[str] = []
    for part in parts:
        if len(part) <= 100:
            out.append(part)
        else:
            # Secondary split on comma for very long run-on speech
            subparts = [s.strip() for s in re.split(r"(?<=[，,])\s*", part) if s.strip()]
            buf = ""
            for s in subparts:
                if buf and len(buf) + len(s) > 85:
                    out.append(buf)
                    buf = s
                else:
                    buf = (buf + s) if buf else s
            if buf:
                out.append(buf)
    return out


def _choose_output_dir(lroot: pathlib.Path, stem: str, media_fp: str) -> pathlib.Path:
    base_name = sanitize_live_name(stem)
    cand = lroot / base_name
    txt_p = cand / "normalized.txt"
    meta_p = cand / "transcribe_meta.json"
    if not txt_p.exists() and not meta_p.exists():
        return cand
    existing_meta = _read_meta(meta_p)
    if existing_meta and str(existing_meta.get("media_fp") or "") == media_fp:
        return cand
    # Collision with another transcript: append short fingerprint to never clobber existing data
    return lroot / f"{base_name[:52]}_{media_fp[:6]}"


class LivestreamTranscribeManager:
    """Single-worker background offline Whisper transcriber with fingerprint deduplication."""

    def __init__(self, livestreams_root: pathlib.Path | None = None) -> None:
        self._explicit_root = livestreams_root
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}  # keyed by media_fp
        self._queue: queue.Queue[str] = queue.Queue()
        self._worker_started = False
        self._whisper_model: Any = None
        self._model_lock = threading.Lock()

    def _lroot(self) -> pathlib.Path:
        return (self._explicit_root or get_livestreams_root()).resolve()

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker_started:
                return
            self._worker_started = True
            t = threading.Thread(target=self._worker_loop, daemon=True, name="livestream-transcriber")
            t.start()

    def _run_whisper_subprocess(
        self,
        wav_path: pathlib.Path,
        out_txt: pathlib.Path,
        dur: float,
        fp: str,
    ) -> tuple[list[str], float]:
        """Run faster-whisper inside the configured audio virtualenv (`venv_audio_python`) with live progress."""
        try:
            profile = load_profile()
            whisper_py = str((profile.get("paths") or {}).get("venv_audio_python") or sys.executable)
        except Exception:
            whisper_py = sys.executable
        if not pathlib.Path(whisper_py).is_file():
            whisper_py = sys.executable

        env = os.environ.copy()
        hf_dir = get_hf_cache_dir()
        if hf_dir is not None:
            env["HF_HOME"] = str(hf_dir)
        if env.get("WHISPER_ALLOW_DOWNLOAD", "").strip() not in ("1", "true", "yes"):
            env.setdefault("HF_HUB_OFFLINE", "1")
        env.pop("ALL_PROXY", None)
        env.pop("all_proxy", None)

        repo_root = pathlib.Path(__file__).resolve().parents[2]
        env["PYTHONPATH"] = str(repo_root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        worker_script = pathlib.Path(__file__).resolve().parent / "whisper_transcribe_worker.py"
        cmd = [
            whisper_py,
            "-u",
            str(worker_script),
            "--wav",
            str(wav_path),
            "--out",
            str(out_txt),
            "--duration",
            f"{dur:.3f}",
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            cwd=str(repo_root),
        )
        detected_dur = dur
        err_tail: list[str] = []
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            ln = raw_line.strip()
            if ln.startswith("PROGRESS:"):
                try:
                    info = json.loads(ln[len("PROGRESS:") :])
                    d_val = float(info.get("duration") or detected_dur or 0.0)
                    if d_val > 0:
                        detected_dur = d_val
                    seg_end = float(info.get("processed_sec") or 0.0)
                    line_cnt = int(info.get("lines") or 0)
                    pct = (
                        5 + int(min(93.0, (seg_end / detected_dur) * 93.0))
                        if detected_dur > 0
                        else min(95, 10 + line_cnt // 20)
                    )
                    self._update_job(
                        fp,
                        duration_sec=round(detected_dur, 2),
                        processed_sec=round(seg_end, 1),
                        percent=max(5, min(98, pct)),
                        lines=line_cnt,
                    )
                except Exception:
                    pass
            elif ln:
                err_tail.append(ln)
                if len(err_tail) > 40:
                    err_tail = err_tail[-40:]
        ret = proc.wait()
        if ret != 0:
            msg = err_tail[-1] if err_tail else f"Whisper 子进程退出码 {ret}"
            raise RuntimeError(msg[:260])
        if not out_txt.is_file():
            raise RuntimeError("离线转录未生成文字输出文件")
        lines = [x.strip() for x in out_txt.read_text(encoding="utf-8", errors="ignore").splitlines() if x.strip()]
        return lines, detected_dur

    def discover_media(self) -> list[dict[str, Any]]:
        """Scan livestreams/ for media files and merge with cached meta & active transcription jobs."""
        lroot = self._lroot()
        idx = load_transcribe_meta_index(lroot)
        by_fp = idx["by_fp"]
        by_media_path = idx["by_media_path"]
        items: list[dict[str, Any]] = []
        if not lroot.is_dir():
            return items

        with self._lock:
            jobs_snap = {k: dict(v) for k, v in self._jobs.items()}

        media_files: list[pathlib.Path] = []
        for p in sorted(lroot.rglob("*")):
            if not p.is_file():
                continue
            if any(part.startswith(".") or part == "_pools" for part in p.relative_to(lroot).parts):
                continue
            if p.suffix.lower() in MEDIA_EXTENSIONS:
                media_files.append(p)

        for mp in media_files:
            try:
                rp = mp.resolve()
                size_bytes = rp.stat().st_size
            except Exception:
                continue
            if size_bytes <= 0:
                continue
            try:
                fp = compute_media_fingerprint(rp)
            except Exception:
                continue

            cached = by_fp.get(fp) or by_media_path.get(str(rp))
            job = jobs_snap.get(fp)
            if cached and cached.get("transcript_valid"):
                items.append({
                    "media_fp": fp,
                    "media_path": str(rp),
                    "media_name": rp.name,
                    "live_name": str(cached.get("live_name") or sanitize_live_name(rp.stem)),
                    "size_bytes": size_bytes,
                    "status": "transcribed",
                    "percent": 100,
                    "processed_sec": float(cached.get("duration_sec") or 0.0),
                    "duration_sec": float(cached.get("duration_sec") or 0.0),
                    "lines": int(cached.get("lines") or 0),
                    "transcript_path": str(cached.get("transcript_path") or ""),
                    "transcribed_at": cached.get("transcribed_at"),
                    "error": None,
                })
            elif job:
                items.append({
                    "media_fp": fp,
                    "media_path": str(rp),
                    "media_name": rp.name,
                    "live_name": str(job.get("live_name") or sanitize_live_name(rp.stem)),
                    "size_bytes": size_bytes,
                    "status": str(job.get("status") or "queued"),
                    "percent": int(job.get("percent") or 0),
                    "processed_sec": float(job.get("processed_sec") or 0.0),
                    "duration_sec": float(job.get("duration_sec") or 0.0),
                    "lines": int(job.get("lines") or 0),
                    "transcript_path": job.get("transcript_path"),
                    "transcribed_at": job.get("finished_at"),
                    "error": job.get("error"),
                })
            else:
                items.append({
                    "media_fp": fp,
                    "media_path": str(rp),
                    "media_name": rp.name,
                    "live_name": sanitize_live_name(rp.stem),
                    "size_bytes": size_bytes,
                    "status": "pending",
                    "percent": 0,
                    "processed_sec": 0.0,
                    "duration_sec": 0.0,
                    "lines": 0,
                    "transcript_path": None,
                    "transcribed_at": None,
                    "error": None,
                })
        return items

    def enqueue_media(
        self,
        media_path: pathlib.Path,
        *,
        live_name: str | None = None,
        retry_failed: bool = False,
    ) -> dict[str, Any]:
        """Enqueue a single media file if not already transcribed/queued/running (deduped by media_fp)."""
        rp = media_path.expanduser().resolve()
        if not rp.is_file():
            raise ValueError(f"媒体文件不存在: {rp}")
        fp = compute_media_fingerprint(rp)
        lroot = self._lroot()
        idx = load_transcribe_meta_index(lroot)
        cached = idx["by_fp"].get(fp)
        if cached and cached.get("transcript_valid"):
            return {
                "media_fp": fp,
                "status": "transcribed",
                "reused": True,
                "live_name": cached.get("live_name"),
                "transcript_path": cached.get("transcript_path"),
                "lines": cached.get("lines"),
            }

        target_name = sanitize_live_name(live_name or rp.stem)
        with self._lock:
            existing = self._jobs.get(fp)
            if existing:
                st = existing.get("status")
                if st in ("queued", "transcribing", "transcribed"):
                    return dict(existing)
                if st == "failed" and not retry_failed:
                    return dict(existing)
            job = {
                "media_fp": fp,
                "media_path": str(rp),
                "media_name": rp.name,
                "live_name": target_name,
                "size_bytes": rp.stat().st_size,
                "status": "queued",
                "percent": 0,
                "processed_sec": 0.0,
                "duration_sec": 0.0,
                "lines": 0,
                "transcript_path": None,
                "pid": os.getpid(),
                "queued_at": utc_now_iso(),
                "started_at": None,
                "finished_at": None,
                "error": None,
            }
            self._jobs[fp] = job
            self._persist_jobs_unlocked()
            self._queue.put(fp)
        self._ensure_worker()
        return dict(job)

    def enqueue_all_pending(self, *, retry_failed: bool = False) -> list[dict[str, Any]]:
        """Auto-enqueue all untranscribed media files discovered under livestreams/."""
        discovered = self.discover_media()
        queued: list[dict[str, Any]] = []
        for item in discovered:
            if item["status"] == "pending" or (retry_failed and item["status"] == "failed"):
                try:
                    queued.append(
                        self.enqueue_media(
                            pathlib.Path(item["media_path"]),
                            live_name=item["live_name"],
                            retry_failed=retry_failed,
                        )
                    )
                except Exception:
                    continue
        return queued

    def is_media_active(self, media_path: pathlib.Path) -> bool:
        try:
            rp = str(media_path.expanduser().resolve())
        except Exception:
            return False
        with self._lock:
            for j in self._jobs.values():
                if j.get("media_path") == rp and j.get("status") in ("queued", "transcribing"):
                    return True
        return False

    def _persist_jobs_unlocked(self) -> None:
        try:
            lroot = self._lroot()
            lroot.mkdir(parents=True, exist_ok=True)
            active_only = {
                fp: {
                    "media_fp": fp,
                    "live_name": j.get("live_name"),
                    "status": j.get("status"),
                    "pid": j.get("pid") or os.getpid(),
                    "percent": j.get("percent", 0),
                }
                for fp, j in self._jobs.items()
                if j.get("status") in ("queued", "extracting", "transcribing")
            }
            atomic_write_json(lroot / "_transcribe_jobs.json", active_only)
        except Exception:
            pass

    def recover_orphaned_transcriptions(self) -> int:
        """Clear stale dead-PID entries in _transcribe_jobs.json on server startup."""
        lroot = self._lroot()
        jf = lroot / "_transcribe_jobs.json"
        if not jf.is_file():
            return 0
        try:
            doc = json.loads(jf.read_text(encoding="utf-8"))
        except Exception:
            return 0
        if not isinstance(doc, dict) or not doc:
            return 0
        cur_pid = os.getpid()
        alive_only: dict[str, Any] = {}
        removed = 0
        for fp, rec in doc.items():
            pid = (rec or {}).get("pid") if isinstance(rec, dict) else None
            is_alive = False
            if isinstance(pid, int) and pid > 0 and pid != cur_pid:
                try:
                    os.kill(pid, 0)
                    is_alive = True
                except OSError:
                    is_alive = False
            if is_alive:
                alive_only[fp] = rec
            else:
                removed += 1
        if removed > 0:
            atomic_write_json(jf, alive_only)
        return removed

    def list_active_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            seen_keys: set[str] = set()
            for fp, j in self._jobs.items():
                if j.get("status") in ("queued", "extracting", "transcribing"):
                    out.append(dict(j))
                    seen_keys.add(fp)
                    if j.get("job_id"):
                        seen_keys.add(str(j.get("job_id")))
        # Also honor live on-disk ledger entries (e.g. separate process / CLI transcribe)
        jf = self._lroot() / "_transcribe_jobs.json"
        if jf.is_file():
            try:
                doc = json.loads(jf.read_text(encoding="utf-8"))
                if isinstance(doc, dict):
                    for fp, rec in doc.items():
                        if not isinstance(rec, dict):
                            continue
                        if rec.get("status") not in ("queued", "extracting", "transcribing"):
                            continue
                        if fp in seen_keys or (rec.get("job_id") and str(rec.get("job_id")) in seen_keys):
                            continue
                        pid = rec.get("pid")
                        if isinstance(pid, int) and pid > 0:
                            try:
                                os.kill(pid, 0)
                                out.append(dict(rec))
                                seen_keys.add(fp)
                            except OSError:
                                pass
            except Exception:
                pass
        return out

    def _update_job(self, fp: str, **updates: Any) -> None:
        with self._lock:
            if fp in self._jobs:
                self._jobs[fp].update(updates)
                self._persist_jobs_unlocked()

    def _worker_loop(self) -> None:
        while True:
            fp = self._queue.get()
            try:
                self._run_one(fp)
            except Exception as e:
                self._update_job(fp, status="failed", error=str(e), finished_at=utc_now_iso())
            finally:
                self._queue.task_done()

    def _run_one(self, fp: str) -> None:
        with self._lock:
            job = dict(self._jobs.get(fp) or {})
        if not job:
            return
        media_path = pathlib.Path(job["media_path"])
        if not media_path.is_file():
            self._update_job(fp, status="failed", error="源媒体文件已不存在", finished_at=utc_now_iso())
            return

        # Re-check cache right before heavy work (idempotency guard)
        lroot = self._lroot()
        cached = load_transcribe_meta_index(lroot)["by_fp"].get(fp)
        if cached and cached.get("transcript_valid"):
            self._update_job(
                fp,
                status="transcribed",
                percent=100,
                lines=int(cached.get("lines") or 0),
                duration_sec=float(cached.get("duration_sec") or 0.0),
                processed_sec=float(cached.get("duration_sec") or 0.0),
                transcript_path=str(cached.get("transcript_path") or ""),
                finished_at=utc_now_iso(),
                error=None,
            )
            return

        self._update_job(fp, status="transcribing", started_at=utc_now_iso(), percent=1, error=None)
        dur = probe_media_duration(media_path)
        self._update_job(fp, duration_sec=round(dur, 2))

        with tempfile.TemporaryDirectory(prefix="dsh_live_asr_") as tmpdir:
            tmp_wav = pathlib.Path(tmpdir) / "audio_16k.wav"
            ff_cmd = [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(media_path),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                str(tmp_wav),
            ]
            proc = subprocess.run(ff_cmd, capture_output=True, text=True, check=False)
            if proc.returncode != 0 or not tmp_wav.is_file():
                err_msg = (proc.stderr or "FFmpeg 提取音频失败").strip()[:240]
                self._update_job(fp, status="failed", error=err_msg, finished_at=utc_now_iso())
                return

            if dur <= 0:
                dur = probe_media_duration(tmp_wav)
                self._update_job(fp, duration_sec=round(dur, 2))

            self._update_job(fp, percent=5)
            tmp_out_txt = pathlib.Path(tmpdir) / "transcript.txt"
            lines, dur = self._run_whisper_subprocess(tmp_wav, tmp_out_txt, dur, fp)

        if not is_valid_transcript_lines(lines):
            self._update_job(
                fp,
                status="failed",
                error=f"转录结果过短（仅 {len(lines)} 行 / {sum(len(x) for x in lines)} 字），请检查视频是否包含清晰人声",
                finished_at=utc_now_iso(),
            )
            return

        out_dir = _choose_output_dir(lroot, job.get("live_name") or media_path.stem, fp)
        out_dir.mkdir(parents=True, exist_ok=True)
        txt_path = out_dir / "normalized.txt"
        tmp_txt = out_dir / ".normalized.txt.tmp"
        tmp_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(tmp_txt, txt_path)

        meta = {
            "schema_version": "1.0",
            "live_name": out_dir.name,
            "media_fp": fp,
            "source_media_path": str(media_path.resolve()),
            "source_media_name": media_path.name,
            "source_media_size_bytes": media_path.stat().st_size if media_path.is_file() else int(job.get("size_bytes") or 0),
            "source_media_exists": media_path.is_file(),
            "transcript_path": str(txt_path.resolve()),
            "lines": len(lines),
            "chars": sum(len(x) for x in lines),
            "duration_sec": round(dur, 2),
            "transcribed_at": utc_now_iso(),
            "engine": "faster-whisper:small:int8",
            "media_cleaned_at": None,
        }
        atomic_write_json(out_dir / "transcribe_meta.json", meta)

        self._update_job(
            fp,
            status="transcribed",
            percent=100,
            processed_sec=round(dur, 2),
            duration_sec=round(dur, 2),
            lines=len(lines),
            live_name=out_dir.name,
            transcript_path=str(txt_path.resolve()),
            finished_at=utc_now_iso(),
            error=None,
        )


def cleanup_livestream_item(
    transcript_path: pathlib.Path,
    *,
    mode: str,
    runs_root: pathlib.Path | None = None,
    livestreams_root: pathlib.Path | None = None,
    transcriber: LivestreamTranscribeManager | None = None,
) -> dict[str, Any]:
    """Safely clean up either the source media file or an unreferenced managed transcript.

    Modes:
      - `media_only`: Deletes ONLY the source MP4/audio inside `livestreams/` after verifying
        `normalized.txt` is safely persisted. Keeps transcript, mother-topic pool, and all runs 100% intact.
      - `transcript_and_pool`: Deletes ONLY a managed transcript directory inside `livestreams/`
        and its pool cache, strictly refusing if any non-archived run still references it.
    """
    if mode not in ("media_only", "transcript_and_pool"):
        raise ValueError(f"不支持的清理模式: {mode}")

    lroot = (livestreams_root or get_livestreams_root()).resolve()
    tpath = transcript_path.expanduser().resolve()
    if not tpath.is_file():
        raise ValueError("目标直播文字稿不存在")

    idx = load_transcribe_meta_index(lroot)
    meta = idx["by_transcript"].get(str(tpath))

    if mode == "media_only":
        if not meta or not meta.get("source_media_path"):
            raise ValueError("该文字稿没有关联的本地源视频文件")
        valid_txt, line_cnt = _is_valid_transcript(tpath)
        if not valid_txt:
            raise ValueError(f"文字稿未完成或过短（{line_cnt} 行），禁止清理源视频以防数据丢失")
        src_media = pathlib.Path(str(meta["source_media_path"])).expanduser().resolve()
        if not src_media.is_relative_to(lroot):
            raise ValueError("源视频不在受管 livestreams 目录内，为保护外部文件拒绝自动删除")
        if transcriber and transcriber.is_media_active(src_media):
            raise ValueError("该视频正在转录中，请等转录完成后再清理")
        freed_bytes = 0
        if src_media.is_file():
            freed_bytes = src_media.stat().st_size
            src_media.unlink()
        # Update meta sidecar without touching normalized.txt / _pools / runs
        meta_path = pathlib.Path(str(meta["meta_path"]))
        updated_meta = _read_meta(meta_path) or {}
        updated_meta["source_media_exists"] = False
        updated_meta["media_cleaned_at"] = utc_now_iso()
        atomic_write_json(meta_path, updated_meta)
        return {
            "ok": True,
            "mode": mode,
            "freed_bytes": freed_bytes,
            "deleted_path": str(src_media),
            "message": f"已清理源视频（释放 {freed_bytes / (1024 ** 3):.2f} GB），文字稿、母料池与已有文案任务均完好保留",
        }

    # mode == "transcript_and_pool"
    if not tpath.is_relative_to(lroot):
        raise ValueError("外部目录中的历史文字稿受保护，不可从工作台删除")
    target_dir = tpath.parent
    if target_dir == lroot or target_dir.name == "_pools" or "_pools" in target_dir.relative_to(lroot).parts:
        raise ValueError("目录结构受保护，拒绝删除")

    linked = count_linked_runs(tpath, runs_root=runs_root)
    if linked:
        raise ValueError(
            f"已有 {len(linked)} 篇文案/任务关联此直播文字稿，为防数据错乱已拦截删除（如需省空间可仅清理源视频）"
        )

    freed_bytes = 0
    for f in target_dir.rglob("*"):
        if f.is_file():
            try:
                freed_bytes += f.stat().st_size
            except Exception:
                pass
    pool_file = get_pool_path(tpath)
    if pool_file.is_file():
        try:
            freed_bytes += pool_file.stat().st_size
        except Exception:
            pass
        pool_file.unlink()
    shutil.rmtree(target_dir)
    return {
        "ok": True,
        "mode": mode,
        "freed_bytes": freed_bytes,
        "deleted_path": str(target_dir),
        "message": "已清理该场未关联任务的文字稿及母料缓存（不影响其他直播与任务）",
    }
