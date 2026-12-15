#!/usr/bin/env python3
"""Standalone offline faster-whisper transcription worker executed inside `venv_audio_python`.

Zero external dependencies besides `faster_whisper` (safe to run inside isolated audio virtualenvs).
Streams `PROGRESS:{...}` JSON lines to stdout and writes clean line-per-sentence UTF-8 text to `--out`.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import time

if os.environ.get("WHISPER_ALLOW_DOWNLOAD", "").strip() not in ("1", "true", "yes"):
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.pop("ALL_PROXY", None)
os.environ.pop("all_proxy", None)

from faster_whisper import WhisperModel

DEFAULT_INITIAL_PROMPT = "以下是保研、考研、科研论文、学科竞赛与高校规划的中文直播口播内容，请使用规范简体中文和标点。"


def split_transcript_segment(text: str) -> list[str]:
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


def _load_model() -> WhisperModel:
    os.environ.setdefault("CT2_VERBOSE", "0")
    threads = min(4, max(2, (os.cpu_count() or 4) // 2))
    try:
        return WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=threads, local_files_only=True)
    except Exception as exc:
        if os.environ.get("WHISPER_ALLOW_DOWNLOAD", "").strip() in ("1", "true", "yes"):
            os.environ["HF_HUB_OFFLINE"] = "0"
            return WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=threads, local_files_only=False)
        err_l = str(exc).lower()
        if any(k in err_l for k in ("invalid payload", "unable to open", "corrupt", "model.bin", "incomplete")):
            raise RuntimeError(f"本地离线语音识别模型文件损坏（{exc}），请在「设置 → 本机运行环境」点击「修复语音模型」重新下载。") from None
        raise RuntimeError(f"未找到本地离线 faster-whisper small 模型（{exc}），请先在「设置 → 本机运行环境」一键下载或运行安装自检脚本。") from None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--duration", type=float, default=0.0)
    args = ap.parse_args()

    wav_path = pathlib.Path(args.wav)
    out_path = pathlib.Path(args.out)
    dur = max(0.0, float(args.duration or 0.0))

    model = _load_model()
    segments_gen, info = model.transcribe(
        str(wav_path),
        language="zh",
        beam_size=2,
        condition_on_previous_text=False,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        initial_prompt=DEFAULT_INITIAL_PROMPT,
    )
    if dur <= 0 and getattr(info, "duration", None):
        dur = float(info.duration)

    lines: list[str] = []
    last_emit = time.monotonic()
    for seg in segments_gen:
        seg_lines = split_transcript_segment(getattr(seg, "text", "") or "")
        if seg_lines:
            lines.extend(seg_lines)
        now = time.monotonic()
        if now - last_emit >= 0.8:
            last_emit = now
            print(
                "PROGRESS:"
                + json.dumps(
                    {
                        "processed_sec": round(float(getattr(seg, "end", 0.0) or 0.0), 1),
                        "duration": round(dur, 2),
                        "lines": len(lines),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(
        "PROGRESS:"
        + json.dumps({"processed_sec": round(dur, 2), "duration": round(dur, 2), "lines": len(lines)}, ensure_ascii=False),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr, flush=True)
        raise SystemExit(1)
