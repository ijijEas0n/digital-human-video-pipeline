#!/usr/bin/env python3
"""Offline faster-whisper small alignment worker (invoked inside ~/.venv_audio)."""
from __future__ import annotations

import argparse
import difflib
import json
import os
import pathlib
import re
import time

if os.environ.get("WHISPER_ALLOW_DOWNLOAD", "").strip() not in ("1", "true", "yes"):
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.pop("ALL_PROXY", None)
os.environ.pop("all_proxy", None)

from faster_whisper import WhisperModel

PUNCT_SPLIT_RE = re.compile(r"[，。！？；：、,.!?;:]+")
PUNCT_STRIP_SET = set(" ，。！？；：、,.!?;:　\"'“”‘’（）()《》<>")
DIGIT_TO_ZH = str.maketrans("0123456789", "零一二三四五六七八九")


def norm_for_align(s: str) -> str:
    return s.lower().translate(DIGIT_TO_ZH)


def split_clause_max_len(clause: str, max_len: int = 14, highlights=None) -> list[str]:
    clause = clause.strip()
    if not clause:
        return []
    if len(clause) <= max_len:
        return [clause]

    parts = []
    rem = clause
    while len(rem) > max_len:
        num_chunks = (len(rem) + max_len - 1) // max_len
        target = min(max_len, (len(rem) + num_chunks - 1) // num_chunks)
        best = target
        hl_ranges = []
        for kw in (highlights or []):
            if not kw:
                continue
            s = 0
            while True:
                idx = rem.find(kw, s)
                if idx == -1:
                    break
                hl_ranges.append((idx, idx + len(kw)))
                s = idx + len(kw)

        def breaks_hl(pos: int) -> bool:
            return any(a < pos < b for a, b in hl_ranges)

        split_before_chars = set("在都和与或而比把被")
        found = False
        for offset in range(0, max_len):
            for cand in (target - offset, target + offset):
                if 3 <= cand <= max_len and (len(rem) - cand) >= 3:
                    if not breaks_hl(cand) and rem[cand] in split_before_chars:
                        best = cand
                        found = True
                        break
            if found:
                break
        if not found:
            for offset in range(0, max_len):
                for cand in (target + offset, target - offset):
                    if 2 <= cand <= max_len and (len(rem) - cand) >= 2:
                        if not breaks_hl(cand):
                            best = cand
                            found = True
                            break
                if found:
                    break
        parts.append(rem[:best].strip())
        rem = rem[best:].strip()
    if rem:
        parts.append(rem)
    return [p for p in parts if p]


def split_text_to_subtitles(text: str, max_len: int = 14, highlights=None) -> list[str]:
    raw_clauses = [c.strip() for c in PUNCT_SPLIT_RE.split(text) if c.strip()]
    out = []
    for cl in raw_clauses:
        out.extend(split_clause_max_len(cl, max_len=max_len, highlights=highlights))
    return out


def align_chunks_to_words(chunk_metas: list[dict], p_start: float, p_end: float, words: list[dict]) -> tuple[list[dict], str, float]:
    chunk_spans = []
    spoken_chars = []
    for cm in chunk_metas:
        c_start = len(spoken_chars)
        for ch in norm_for_align(cm["text"]):
            if ch not in PUNCT_STRIP_SET and not ch.isspace():
                spoken_chars.append(ch)
        c_end = len(spoken_chars)
        chunk_spans.append((cm, c_start, c_end))

    n_orig = len(spoken_chars)
    if n_orig == 0:
        return [], "empty", 0.0

    asr_chars = []
    asr_times = []
    for w in words:
        wt = norm_for_align(w["word"].strip())
        ws = max(p_start, float(w["start"]))
        we = min(p_end, float(w["end"]))
        if we <= ws:
            continue
        chars = [c for c in wt if c not in PUNCT_STRIP_SET and not c.isspace()]
        if not chars:
            continue
        dt = (we - ws) / len(chars)
        for i, c in enumerate(chars):
            asr_chars.append(c)
            asr_times.append((ws + i * dt, ws + (i + 1) * dt))

    sm = difflib.SequenceMatcher(None, spoken_chars, asr_chars, autojunk=False)
    matched = [None] * n_orig
    matched_count = 0
    for block in sm.get_matching_blocks():
        for k in range(block.size):
            matched[block.a + k] = asr_times[block.b + k]
            matched_count += 1
    match_ratio = matched_count / float(n_orig)

    if matched_count < max(2, int(0.3 * n_orig)) or not asr_chars:
        total_dur = p_end - p_start
        res = []
        for cm, c0, c1 in chunk_spans:
            t0 = p_start + total_dur * (c0 / n_orig)
            t1 = p_start + total_dur * (c1 / n_orig)
            res.append({**cm, "start": round(t0, 3), "end": round(t1, 3)})
        return res, f"fallback_prop ({matched_count}/{n_orig})", round(match_ratio, 3)

    char_starts = [None] * n_orig
    char_ends = [None] * n_orig
    for i, m in enumerate(matched):
        if m is not None:
            char_starts[i], char_ends[i] = m

    anchors = [(i, char_starts[i], char_ends[i]) for i in range(n_orig) if char_starts[i] is not None]
    first_i, first_s, _ = anchors[0]
    if first_i > 0:
        dt = (first_s - p_start) / first_i
        for i in range(first_i):
            char_starts[i] = p_start + i * dt
            char_ends[i] = p_start + (i + 1) * dt

    for a_idx in range(len(anchors) - 1):
        i0, s0, e0 = anchors[a_idx]
        i1, s1, e1 = anchors[a_idx + 1]
        gap = i1 - i0
        if gap > 1:
            dt = max(0.0, s1 - e0) / (gap - 1)
            for k in range(1, gap):
                char_starts[i0 + k] = e0 + (k - 1) * dt
                char_ends[i0 + k] = e0 + k * dt

    last_i, _, last_e = anchors[-1]
    rem = n_orig - 1 - last_i
    if rem > 0:
        dt = max(0.0, p_end - last_e) / rem
        for k in range(1, rem + 1):
            char_starts[last_i + k] = last_e + (k - 1) * dt
            char_ends[last_i + k] = last_e + k * dt

    res = []
    for idx, (cm, c0, c1) in enumerate(chunk_spans):
        t0 = p_start if idx == 0 else res[-1]["end"]
        if idx == len(chunk_spans) - 1:
            t1 = p_end
        else:
            end_c = char_ends[c1 - 1]
            next_s = char_starts[c1]
            t1 = max(t0 + 0.18, (end_c + next_s) / 2.0)
            t1 = min(t1, p_end - 0.08 * (len(chunk_spans) - 1 - idx))
        res.append({**cm, "start": round(t0, 3), "end": round(t1, 3)})

    if res:
        res[0]["start"] = round(p_start, 3)
        res[-1]["end"] = round(p_end, 3)
        for i in range(1, len(res)):
            res[i]["start"] = res[i - 1]["end"]

    return res, f"whisper_aligned ({matched_count}/{n_orig})", round(match_ratio, 3)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--from-cache", action="store_true")
    args = ap.parse_args()

    run_dir = pathlib.Path(args.run_dir).resolve()
    t0 = time.perf_counter()
    script = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
    voice_meta = json.loads((run_dir / "voice_meta.json").read_text(encoding="utf-8"))
    voice_wav = run_dir / "voice.wav"
    words_cache = run_dir / "whisper_words.json"

    # Build domain hint prompt from script highlights & title
    hl_words = []
    for s in script.get("segments") or []:
        hl_words.extend(s.get("highlight") or [])
    hint = "，".join(dict.fromkeys(["保研", "985", "211", "北航", "科研", "论文", "实习"] + hl_words[:20])) + "。"

    if args.from_cache and words_cache.is_file():
        cached = json.loads(words_cache.read_text(encoding="utf-8"))
        whisper_words = [w for seg in cached["segments"] for w in seg["words"]]
        whisper_segs = cached["segments"]
    else:
        print("[whisper] Loading faster-whisper small...", flush=True)
        try:
            model = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=8, local_files_only=True)
        except Exception:
            if os.environ.get("WHISPER_ALLOW_DOWNLOAD", "").strip() in ("1", "true", "yes"):
                os.environ["HF_HUB_OFFLINE"] = "0"
                model = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=8, local_files_only=False)
            else:
                raise RuntimeError("未找到本地 faster-whisper small 模型，请先运行安装/自检脚本完成模型预下载")
        segments_gen, info = model.transcribe(
            str(voice_wav),
            language="zh",
            beam_size=1,
            condition_on_previous_text=False,
            word_timestamps=True,
            vad_filter=False,
            initial_prompt=hint,
        )
        whisper_words = []
        whisper_segs = []
        for ws in segments_gen:
            w_list = []
            for w in (ws.words or []):
                wd = {"word": w.word, "start": round(w.start, 3), "end": round(w.end, 3), "prob": round(w.probability, 3)}
                whisper_words.append(wd)
                w_list.append(wd)
            whisper_segs.append({"start": round(ws.start, 3), "end": round(ws.end, 3), "text": ws.text, "words": w_list})
        words_cache.write_text(
            json.dumps({"language": info.language, "duration": info.duration, "segments": whisper_segs}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[whisper] Transcribed {len(whisper_words)} words in {time.perf_counter()-t0:.2f}s", flush=True)

    script_by_id = {s["id"]: s for s in script["segments"]}
    all_subtitles = []
    seg_timings = {}
    align_report = []

    for para in voice_meta["paragraphs"]:
        pid = para["para_id"]
        p_start = float(para["start"])
        p_end = float(para["end"])
        chunk_metas = []
        for sid in para["seg_ids"]:
            s_info = script_by_id[sid]
            highlights = s_info.get("highlight") or []
            for ch in split_text_to_subtitles(s_info["text"], max_len=14, highlights=highlights):
                chunk_metas.append({
                    "seg_id": sid,
                    "text": ch,
                    "highlight": [kw for kw in highlights if kw in ch],
                })

        p_words = [w for w in whisper_words if p_start - 0.15 <= (w["start"] + w["end"]) / 2.0 <= p_end + 0.15]
        asr_text = "".join(w["word"] for w in p_words)
        aligned, method, ratio = align_chunks_to_words(chunk_metas, p_start, p_end, p_words)
        all_subtitles.extend(aligned)
        align_report.append({
            "para_id": pid,
            "method": method,
            "match_ratio": ratio,
            "chunks": len(aligned),
            "asr_text": asr_text,
        })
        print(f"  {pid} [{p_start:.2f}-{p_end:.2f}]: {method} -> {len(aligned)} lines", flush=True)

        for sid in para["seg_ids"]:
            items = [x for x in aligned if x["seg_id"] == sid]
            seg_timings[sid] = {
                "start": items[0]["start"],
                "end": items[-1]["end"],
                "duration": round(items[-1]["end"] - items[0]["start"], 3),
            }

    elapsed = time.perf_counter() - t0
    out = {
        "elapsed_sec": round(elapsed, 2),
        "report": align_report,
        "seg_timings": seg_timings,
        "subtitles": all_subtitles,
    }
    (run_dir / "subtitles_aligned.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[whisper] Saved {len(all_subtitles)} subtitles in {elapsed:.2f}s", flush=True)


if __name__ == "__main__":
    main()
