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
os.environ.setdefault("CT2_VERBOSE", "0")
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


def _load_whisper_model() -> WhisperModel:
    os.environ.setdefault("CT2_VERBOSE", "0")
    threads = min(4, max(2, (os.cpu_count() or 4) // 2))
    print(f"[whisper] Loading faster-whisper small (threads={threads})...", flush=True)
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


def _transcribe_wav(model: WhisperModel, wav_path: pathlib.Path, hint: str, offset_sec: float = 0.0) -> tuple[list[dict], list[dict], str, float]:
    segments_gen, info = model.transcribe(
        str(wav_path),
        language="zh",
        beam_size=1,
        condition_on_previous_text=False,
        word_timestamps=True,
        vad_filter=False,
        initial_prompt=hint,
    )
    words: list[dict] = []
    segs: list[dict] = []
    for ws in segments_gen:
        w_list = []
        for w in (ws.words or []):
            wd = {
                "word": w.word,
                "start": round(w.start + offset_sec, 3),
                "end": round(w.end + offset_sec, 3),
                "prob": round(w.probability, 3),
            }
            words.append(wd)
            w_list.append(wd)
        segs.append({
            "start": round(ws.start + offset_sec, 3),
            "end": round(ws.end + offset_sec, 3),
            "text": ws.text,
            "words": w_list,
        })
    return words, segs, info.language, float(info.duration or 0.0)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--from-cache", action="store_true")
    ap.add_argument("--only-paras", default=None, help="Comma-separated 1-based paragraph indices for incremental align")
    args = ap.parse_args()

    run_dir = pathlib.Path(args.run_dir).resolve()
    t0 = time.perf_counter()
    script = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
    voice_meta = json.loads((run_dir / "voice_meta.json").read_text(encoding="utf-8"))
    voice_wav = run_dir / "voice.wav"
    words_cache = run_dir / "whisper_words.json"
    aligned_out = run_dir / "subtitles_aligned.json"

    script_by_id = {s["id"]: s for s in script["segments"]}
    only_para_set: set[int] = set()
    if args.only_paras:
        for tok in str(args.only_paras).split(","):
            tok = tok.strip()
            if tok.isdigit():
                only_para_set.add(int(tok))

    # Build domain hint prompt from script highlights (explicitly request Simplified Chinese to prevent Traditional drift)
    hl_words = []
    for s in script.get("segments") or []:
        hl_words.extend(s.get("highlight") or [])
    global_hint = "请使用简体中文输出：" + "，".join(dict.fromkeys(["保研", "985", "211", "北航", "科研", "论文", "实习"] + hl_words[:45])) + "。"

    can_incremental = (
        bool(only_para_set)
        and not args.from_cache
        and words_cache.is_file()
        and aligned_out.is_file()
        and all((run_dir / "tts_paras" / f"{voice_meta['paragraphs'][i - 1]['para_id']}.wav").is_file() for i in only_para_set if 1 <= i <= len(voice_meta["paragraphs"]))
    )

    prev_aligned = json.loads(aligned_out.read_text(encoding="utf-8")) if can_incremental else None
    prev_words_doc = json.loads(words_cache.read_text(encoding="utf-8")) if (args.from_cache or can_incremental) and words_cache.is_file() else None

    whisper_words: list[dict] = []
    whisper_segs: list[dict] = []
    para_words_override: dict[str, list[dict]] = {}

    if can_incremental and prev_words_doc is not None:
        model = _load_whisper_model()
        existing_words = [w for seg in (prev_words_doc.get("segments") or []) for w in (seg.get("words") or [])]
        # Replace word spans only for target paragraphs, keeping other paragraphs intact
        keep_words = list(existing_words)
        for p_idx in sorted(only_para_set):
            if not (1 <= p_idx <= len(voice_meta["paragraphs"])):
                continue
            para = voice_meta["paragraphs"][p_idx - 1]
            pid = para["para_id"]
            p_start = float(para["start"])
            p_end = float(para["end"])
            p_hl = []
            for sid in para["seg_ids"]:
                p_hl.extend((script_by_id.get(sid) or {}).get("highlight") or [])
            p_hint = "请使用简体中文输出：" + "，".join(dict.fromkeys(["保研", "985", "211", "北航", "科研", "论文"] + p_hl[:24])) + "。"
            pw = run_dir / "tts_paras" / f"{pid}.wav"
            new_w, _, _, _ = _transcribe_wav(model, pw, p_hint, offset_sec=p_start)
            para_words_override[pid] = new_w
            keep_words = [w for w in keep_words if not (p_start - 0.05 <= (w["start"] + w["end"]) / 2.0 <= p_end + 0.05)]
            keep_words.extend(new_w)
        keep_words.sort(key=lambda w: (w["start"], w["end"]))
        whisper_words = keep_words
        words_cache.write_text(
            json.dumps(
                {
                    "language": prev_words_doc.get("language", "zh"),
                    "duration": float(voice_meta.get("total_duration") or prev_words_doc.get("duration") or 0.0),
                    "segments": [{"start": 0.0, "end": float(voice_meta.get("total_duration") or 0.0), "text": "", "words": whisper_words}],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"[whisper] Incrementally transcribed paras {sorted(only_para_set)} in {time.perf_counter()-t0:.2f}s", flush=True)
    elif args.from_cache and prev_words_doc is not None:
        whisper_words = [w for seg in prev_words_doc["segments"] for w in seg["words"]]
        whisper_segs = prev_words_doc["segments"]
    else:
        model = _load_whisper_model()
        whisper_words, whisper_segs, lang, dur = _transcribe_wav(model, voice_wav, global_hint, offset_sec=0.0)
        words_cache.write_text(
            json.dumps({"language": lang, "duration": dur, "segments": whisper_segs}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[whisper] Transcribed {len(whisper_words)} words in {time.perf_counter()-t0:.2f}s", flush=True)

    prev_report_by_pid = {r["para_id"]: r for r in ((prev_aligned or {}).get("report") or [])}
    prev_subs_by_seg: dict[str, list[dict]] = {}
    if can_incremental and prev_aligned:
        for s_item in prev_aligned.get("subtitles") or []:
            prev_subs_by_seg.setdefault(str(s_item.get("seg_id") or ""), []).append(s_item)

    all_subtitles = []
    seg_timings = {}
    align_report = []
    words_shifted = False

    for p_idx, para in enumerate(voice_meta["paragraphs"], start=1):
        pid = para["para_id"]
        p_start = float(para["start"])
        p_end = float(para["end"])

        # Reuse untouched paragraphs directly in incremental mode — including exact time-shift translation when upstream dur changed!
        if (
            can_incremental
            and p_idx not in only_para_set
            and pid in prev_report_by_pid
            and all(sid in prev_subs_by_seg for sid in para["seg_ids"])
        ):
            reused_items = [dict(x) for sid in para["seg_ids"] for x in prev_subs_by_seg[sid]]
            if reused_items:
                old_p_start = float(reused_items[0]["start"])
                old_p_end = float(reused_items[-1]["end"])
                old_p_dur = max(0.01, old_p_end - old_p_start)
                new_p_dur = max(0.01, p_end - p_start)
                if abs(old_p_start - p_start) <= 0.02 and abs(old_p_end - p_end) <= 0.02:
                    all_subtitles.extend(reused_items)
                    align_report.append(prev_report_by_pid[pid])
                    for sid in para["seg_ids"]:
                        items = [x for x in reused_items if x["seg_id"] == sid]
                        seg_timings[sid] = {
                            "start": items[0]["start"],
                            "end": items[-1]["end"],
                            "duration": round(items[-1]["end"] - items[0]["start"], 3),
                        }
                    continue
                if abs(new_p_dur - old_p_dur) <= 0.05:
                    delta = p_start - old_p_start
                    shifted_items = []
                    for it in reused_items:
                        s_new = round(max(p_start, float(it["start"]) + delta), 3)
                        e_new = round(min(p_end, max(s_new + 0.04, float(it["end"]) + delta)), 3)
                        shifted_items.append({**it, "start": s_new, "end": e_new})
                    shifted_items[0]["start"] = round(p_start, 3)
                    shifted_items[-1]["end"] = round(p_end, 3)
                    for i in range(1, len(shifted_items)):
                        shifted_items[i]["start"] = shifted_items[i - 1]["end"]
                    all_subtitles.extend(shifted_items)
                    align_report.append({**prev_report_by_pid[pid], "shifted_sec": round(delta, 3)})
                    for sid in para["seg_ids"]:
                        items = [x for x in shifted_items if x["seg_id"] == sid]
                        seg_timings[sid] = {
                            "start": items[0]["start"],
                            "end": items[-1]["end"],
                            "duration": round(items[-1]["end"] - items[0]["start"], 3),
                        }
                    # Also shift cached words for this untouched paragraph so whisper_words.json stays synchronized!
                    for w in whisper_words:
                        mid = (float(w["start"]) + float(w["end"])) / 2.0
                        if old_p_start - 0.05 <= mid <= old_p_end + 0.05:
                            w["start"] = round(float(w["start"]) + delta, 3)
                            w["end"] = round(float(w["end"]) + delta, 3)
                            words_shifted = True
                    continue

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

        if pid in para_words_override:
            p_words = para_words_override[pid]
        else:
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

    if words_shifted and can_incremental and prev_words_doc is not None:
        whisper_words.sort(key=lambda w: (float(w["start"]), float(w["end"])))
        tmp_wc = words_cache.with_suffix(".json.tmp")
        tmp_wc.write_text(
            json.dumps(
                {
                    "language": prev_words_doc.get("language", "zh"),
                    "duration": float(voice_meta.get("total_duration") or prev_words_doc.get("duration") or 0.0),
                    "segments": [{"start": 0.0, "end": float(voice_meta.get("total_duration") or 0.0), "text": "", "words": whisper_words}],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        tmp_wc.replace(words_cache)

    elapsed = time.perf_counter() - t0
    out = {
        "elapsed_sec": round(elapsed, 2),
        "report": align_report,
        "seg_timings": seg_timings,
        "subtitles": all_subtitles,
    }
    aligned_out.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[whisper] Saved {len(all_subtitles)} subtitles in {elapsed:.2f}s", flush=True)


if __name__ == "__main__":
    main()
