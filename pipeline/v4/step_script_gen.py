#!/usr/bin/env python3
"""Step 1-2: DeepSeek API Topic Miner & Three-Stage Anti-AI-Smell 4:6 Copywriting Engine."""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import time
from typing import Any

from .common import (
    REPO_ROOT,
    init_or_load_state,
    load_profile,
    set_step_status,
    validate_script_dict,
)
from .deepseek_client import (
    atlas_chat_completion_stream,
    chat_json,
    chat_json_provider,
    extract_json_object,
)
from .studio_config import load_studio_settings

EXAMPLES_PATH = REPO_ROOT / "configs/script_examples.json"

AI_CLICHE_BANNED = [
    "首先", "其次", "再者", "综上所述", "总而言之", "值得注意的是",
    "众所周知", "不仅如此", "不可否认", "换言之", "底层逻辑",
    "赋能", "抓手", "闭环", "显而易见", "毋庸置疑", "由此可见",
    "最贵的坑", "少走一整年弯路", "先说第一件", "再说第二件", "最后说第三件",
    "更有说服力",
    # Anti-fake-colloquialism ("cosplaying human" fillers that Flash overuses)
    "我跟你说", "我再说一遍", "别客气", "挺现实", "真想转", "，难。", "，行。", "打公屏",
]


def _load_gold_examples(limit: int = 2) -> list[dict[str, Any]]:
    if not EXAMPLES_PATH.is_file():
        return []
    data = json.loads(EXAMPLES_PATH.read_text(encoding="utf-8"))
    return (data.get("examples") or [])[:limit]


def _format_examples_for_prompt(examples: list[dict[str, Any]]) -> str:
    blocks = []
    for ex in examples:
        t = ex.get("title") or {}
        lines = [f"【标杆范文：{t.get('line1','')} / {t.get('line2','')}】"]
        for s in ex.get("segments") or []:
            tag = "露脸" if s.get("visual_type") == "avatar" else "空镜"
            lines.append(f"  {s['id']} [{tag}] {s['text']}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _extract_transcript_excerpt(transcript_path: pathlib.Path, line_ranges: list[tuple[int, int]]) -> str:
    lines = transcript_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    chunks = []
    for a, b in line_ranges:
        s = max(1, a)
        e = min(len(lines), b)
        snippet = "\n".join(f"L{idx}: {lines[idx - 1]}" for idx in range(s, e + 1) if lines[idx - 1].strip())
        chunks.append(snippet)
    return "\n\n---\n\n".join(chunks)


class _IncrementalTopicsParser:
    """Incrementally extracts completed topic dicts from a streaming JSON payload like {"topics":[{...},{...}]}."""

    def __init__(self) -> None:
        self.buf = ""
        self._array_start: int | None = None
        self._scan_pos = 0
        self._in_str = False
        self._escape = False
        self._depth = 0
        self._obj_start: int | None = None
        self._array_done = False

    def feed(self, delta: str) -> list[dict[str, Any]]:
        if not delta:
            return []
        self.buf += delta
        if self._array_done:
            return []
        out: list[dict[str, Any]] = []
        if self._array_start is None:
            m = re.search(r'"topics"\s*:\s*\[', self.buf)
            if not m:
                return []
            self._array_start = m.end()
            self._scan_pos = self._array_start

        i = self._scan_pos
        n = len(self.buf)
        while i < n:
            ch = self.buf[i]
            if self._in_str:
                if self._escape:
                    self._escape = False
                elif ch == "\\":
                    self._escape = True
                elif ch == '"':
                    self._in_str = False
            else:
                if ch == '"':
                    self._in_str = True
                elif ch == "{":
                    if self._depth == 0:
                        self._obj_start = i
                    self._depth += 1
                elif ch == "}":
                    if self._depth > 0:
                        self._depth -= 1
                        if self._depth == 0 and self._obj_start is not None:
                            raw_obj = self.buf[self._obj_start : i + 1]
                            self._obj_start = None
                            try:
                                parsed = json.loads(raw_obj)
                                if isinstance(parsed, dict):
                                    out.append(parsed)
                            except Exception:
                                pass
                elif ch == "]" and self._depth == 0:
                    self._array_done = True
                    i += 1
                    break
            i += 1
        self._scan_pos = i
        return out


def _normalize_mother_topic(
    t: dict[str, Any],
    transcript_path: pathlib.Path,
    total_lines: int,
    seq_idx: int,
) -> dict[str, Any] | None:
    if not isinstance(t, dict):
        return None
    raw_ranges = t.get("line_ranges") or []
    valid_pairs: list[tuple[int, int]] = []
    for pair in raw_ranges:
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            try:
                a, b = int(pair[0]), int(pair[1])
                if a > b:
                    a, b = b, a
                a = max(1, min(total_lines, a))
                b = max(a, min(total_lines, b))
                valid_pairs.append((a, b))
            except Exception:
                continue
    excerpt = _extract_transcript_excerpt(transcript_path, valid_pairs) if valid_pairs else ""
    if len(excerpt.strip()) < 30:
        return None
    plain_preview = re.sub(r"^L\d+:\s*", "", excerpt, flags=re.MULTILINE).replace("\n---\n", " … ").replace("\n", " ").strip()
    line_count = sum(b - a + 1 for a, b in valid_pairs)
    t1 = str(t.get("title_line1") or "").strip()
    t2 = str(t.get("title_line2") or "").strip()
    topic_name = str(t.get("topic_name") or "").strip() or (f"{t1}：{t2}" if t1 and t2 and len(t1) <= 8 else (t1 or t2))
    return {
        "topic_id": f"topic_{seq_idx:02d}",
        "topic_name": topic_name,
        "title_line1": t1,
        "title_line2": t2,
        "hook": str(t.get("hook") or "").strip(),
        "evidence_summary": str(t.get("evidence_summary") or "").strip(),
        "core_points": [str(x).strip() for x in (t.get("core_points") or []) if str(x).strip()][:5],
        "audience": str(t.get("audience") or "").strip(),
        "line_ranges": [list(p) for p in valid_pairs],
        "source_line_count": line_count,
        "evidence_preview": plain_preview[:220] + ("…" if len(plain_preview) > 220 else ""),
    }


def mine_topics_from_transcript(
    transcript_path: pathlib.Path,
    out_dir: pathlib.Path,
    num_topics: int | None = None,
    chunk_lines: int = 550,
    exclude_titles: list[str] | None = None,
    progress_cb: Any | None = None,
    on_partial_topic: Any | None = None,
) -> dict[str, Any]:
    """Grounded mother-topic mining: prefers streaming full-context single-pass Gemini 3.7 Flash
    so each discovered mother topic appears live in the UI as soon as Gemini finishes writing it."""
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = transcript_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    total_lines = len(lines)
    total_cost = 0.0

    settings = load_studio_settings()
    m_cfg = (settings.get("models") or {}).get("topic_miner") or {}
    miner_provider = str(m_cfg.get("provider") or "atlascloud")
    miner_model = str(m_cfg.get("model") or "google/gemini-3.7-flash")
    fb_provider = str(m_cfg.get("fallback_provider") or "deepseek")
    fb_model = str(m_cfg.get("fallback_model") or "deepseek-flash")

    excl_note = f"\n需避开以下已做过的选题（若无全新增量请跳过）：{exclude_titles}" if exclude_titles else ""
    if num_topics is None or int(num_topics) <= 0:
        count_rule = (
            "请根据整场直播里**真实存在的独立干货密度**自适应决定母料数量（不设固定条数，有几条真实独立母料就拆几条，建议上限 15 条）：\n"
            "- 跳过开场寒暄、点赞/加群互动、设备调试、重复口播广告和没有事实支撑的泛泛空话；\n"
            "- 同一个底层话题如果在不同时间点被反复提到或补充案例，必须**合并成 1 个母料**并把所有对应区间合并进 `line_ranges`；\n"
            "- **严禁为了凑数把单薄观点硬拆成多条**，也不要遗漏有独立爆款潜力的硬核案例/规则母料。"
        )
    else:
        count_rule = (
            f"请合并去重后，按爆款潜力与事实密度从高到低，筛选出最值得拍的 **至多 {int(num_topics)} 个独立原始母料**（宁缺毋滥，素材不足时不硬凑）。"
        )

    numbered_full = "\n".join(f"L{i}: {lines[i - 1]}" for i in range(1, total_lines + 1) if lines[i - 1].strip())
    use_full_context = (
        miner_provider == "atlascloud"
        and total_lines <= 5000
        and len(numbered_full) <= 180_000
    )

    synthesized: dict[str, Any] | None = None
    streamed_clean_topics: list[dict[str, Any]] = []
    actual_provider = miner_provider
    actual_model = miner_model
    mining_mode = "full_context"

    if use_full_context:
        if callable(progress_cb):
            progress_cb(8, 100, f"正在将整场直播（{total_lines} 行）送入 Gemini 通读…")
        print(f"[mine] Full-context streaming via {miner_provider}:{miner_model} on {transcript_path.name} ({total_lines} lines, {len(numbered_full)} chars)...", flush=True)
        full_prompt = (
            "你是教育/保研垂类顶级短视频内容总监。下面是一场真实主播直播的**完整带行号转写**（从头到尾未截断）。\n"
            "请你从全局视角通读整场直播，把它拆解成一份高质量、可供后续一创/二创/三创的「原始话题母料池」。\n"
            f"{count_rule}{excl_note}\n\n"
            "每个原始母料必须满足：\n"
            "1. **绝不编造**：所有学校、学院、数字、案例、机制必须 100% 来自下方原话，严禁补充原话没有的事实；\n"
            "2. **精准边界与合并**：完整覆盖主播讨论该话题的所有起止行号区间 `line_ranges`（形如 `[[120,210],[1840,1890]]`），如果主播把一个完整案例分几段讲，请完整包进来，不要截半截；\n"
            "3. **说人话的母题名与封面标题（极重要）**：\n"
            "   - `topic_name`：10~20 字的一句自然通顺的大白话，给工作台一眼看懂这个母题在讲什么（如「北航保研复试怎么考：机试、抽题与科研门槛」「工科研究生想提前实习，为什么不能等导师点头」）；\n"
            "   - `title_line1`（主标 ≤11 字）和 `title_line2`（副标 ≤12 字）：两行合起来必须是**一句通顺、一口气读得明白的正常中文短句**（主标抛话题/悬念，副标接出反差或结论），每行只讲 1 个清晰意思。\n"
            "   - **严禁电报体词串堆砌**（绝不允许把 3 个卖点无标点硬挤进一行，如 ❌「抽题考打机试严卡科研」、❌「出差涉密薪资天花板低」、❌「六级不卡但带笔试学院需防」），**严禁错别字**（如「考打」应为「拷打」），少用「底层逻辑/红黑榜/避坑指南/免死牌」等生硬套词；\n"
            "   - ✅ 示范：`双非保研北航的路径` / `早就和你想的不一样`；`保研简历堆满大厂实习` / `导师怕你是来混文凭的`；`北航保研复试怎么刷人` / `机考不过连面试都进不去`。\n"
            "4. **高密度母料摘要**：给出 `evidence_summary`（35~70 字概括原话中的真实案例/数字/规则依据）和 `core_points`（2~4 条核心干货要点），并按爆款潜力与信息密度从高到低排序。\n\n"
            "严格输出纯 JSON（不要额外解释）：\n"
            '{"topics":[{"topic_id":"topic_01","topic_name":"一句通顺大白话母题名","title_line1":"...","title_line2":"...","hook":"3秒开场冲突句","evidence_summary":"原话关键案例/数据/规则概括","core_points":["要点1","要点2"],"line_ranges":[[100,180]],"audience":"精准受众"}]}\n\n'
            f"完整直播转写（共 {total_lines} 行）：\n{numbered_full}"
        )
        try:
            parser = _IncrementalTopicsParser()
            last_report_ts = 0.0

            def _on_chunk(c_delta: str, r_delta: str, c_chars: int, r_chars: int) -> None:
                nonlocal last_report_ts
                new_objs = parser.feed(c_delta) if c_delta else []
                for raw_obj in new_objs:
                    clean_t = _normalize_mother_topic(raw_obj, transcript_path, total_lines, len(streamed_clean_topics) + 1)
                    if clean_t is not None:
                        streamed_clean_topics.append(clean_t)
                        if callable(on_partial_topic):
                            on_partial_topic(clean_t, list(streamed_clean_topics), c_chars)
                now = time.monotonic()
                if new_objs or (now - last_report_ts >= 0.35):
                    last_report_ts = now
                    if callable(progress_cb):
                        if len(streamed_clean_topics) > 0:
                            pct = min(94, 30 + len(streamed_clean_topics) * 7 + int(c_chars / 350))
                            progress_cb(
                                pct,
                                100,
                                f"已实时拆出 {len(streamed_clean_topics)} 个原始母料，继续分析中…",
                            )
                        elif c_chars > 0:
                            pct = min(34, 24 + int(c_chars / 120))
                            progress_cb(pct, 100, "Gemini 已读完全文，正在生成第 1 个原始母料…")
                        elif r_chars > 0:
                            pct = min(24, 12 + int(r_chars / 250))
                            progress_cb(pct, 100, "Gemini 正在通读并梳理整场直播结构…")

            meta_full = atlas_chat_completion_stream(
                [{"role": "user", "content": full_prompt}],
                model=miner_model,
                max_tokens=12288,
                timeout=180,
                on_chunk=_on_chunk,
            )
            synthesized = extract_json_object(meta_full["content"])
            total_cost += float(meta_full.get("est_cny") or 0.0)
            actual_provider = str(meta_full.get("provider") or miner_provider)
            actual_model = str(meta_full.get("model") or miner_model)
            mining_mode = "full_context_stream"
        except Exception as e:
            print(f"[mine] Full-context Gemini failed ({e}), falling back to overlapped chunked mode via {fb_provider}:{fb_model}", flush=True)
            synthesized = None
            streamed_clean_topics = []
            miner_provider = fb_provider
            miner_model = fb_model

    if synthesized is None:
        # Overlapped chunked mode (for ultra-long >5000-line streams or fallback model)
        mining_mode = "chunked_overlap"
        eff_chunk = 3200 if miner_provider == "atlascloud" else chunk_lines
        overlap = 60
        step = max(200, eff_chunk - overlap)
        chunk_ranges: list[tuple[int, int]] = []
        s_idx = 0
        while s_idx < total_lines:
            e_idx = min(total_lines, s_idx + eff_chunk)
            chunk_ranges.append((s_idx, e_idx))
            if e_idx >= total_lines:
                break
            s_idx += step
        total_chunks = max(1, len(chunk_ranges))
        raw_findings: list[Any] = []
        print(f"[mine] Overlapped chunked scan via {miner_provider}:{miner_model} on {transcript_path.name} ({total_lines} lines in {total_chunks} chunks)...", flush=True)
        for chunk_idx, (start_idx, end_idx) in enumerate(chunk_ranges, start=1):
            if callable(progress_cb):
                pct = int(10 + ((chunk_idx - 1) / total_chunks) * 70)
                progress_cb(pct, 100, f"AI 正在通读直播（第 {chunk_idx}/{total_chunks} 段）…")
            block = "\n".join(f"L{i}: {lines[i - 1]}" for i in range(start_idx + 1, end_idx + 1) if lines[i - 1].strip())
            if len(block) < 100:
                continue
            prompt = (
                "你是教育/保研垂类短视频内容矿工。请从下面这段真实主播直播转写中，提取所有有反常识信息差、具体案例、真实数据或强烈痛点的独立干货观点（通常 1~5 个；若本段纯属闲聊/互动/口水，可返回空数组 []，绝不硬凑）。\n"
                "严格要求：\n"
                "1. 严禁编造任何原文没有的院校、数字或案例；\n"
                "2. 保留原文里的具体数据、学院名、真实案例和准确行号区间；\n"
                "3. 严格输出纯 JSON 对象：\n"
                '{"findings":[{"claim":"一句话核心反常识观点","evidence_facts":["带数字/校名的具体事实"],"line_start":100,"line_end":180,"audience":"受众"}]}\n\n'
                f"直播转写片段（L{start_idx+1}-L{end_idx}）：\n{block}"
            )
            res_json, meta = chat_json_provider(
                [{"role": "user", "content": prompt}],
                provider=miner_provider,
                model=miner_model,
                max_tokens=8192,
                timeout=150,
                fallback_provider=fb_provider,
                fallback_model=fb_model,
            )
            total_cost += float(meta.get("est_cny") or 0.0)
            chunk_items = res_json.get("findings") if isinstance(res_json, dict) else (res_json if isinstance(res_json, list) else [])
            if isinstance(chunk_items, list):
                raw_findings.extend(chunk_items)
            print(f"  chunk L{start_idx+1}-L{end_idx}: {len(chunk_items) if isinstance(chunk_items, list) else 0} findings", flush=True)

        if callable(progress_cb):
            progress_cb(85, 100, "AI 正在合并去重并提炼独立原始母料…")

        synth_prompt = (
            f"你是顶级保研短视频选题策划。请把以下从直播原片挖出的真实观点素材，提炼成可供后续一创/二创/三创的「原始话题母料池」。\n"
            f"{count_rule}{excl_note}\n"
            "每个原始母料必须满足：\n"
            "1. 主题边界清晰独立，包含真实学校/数据/案例/规则等硬核依据（不硬套三件事模板）；\n"
            "2. 给出说人话的 `topic_name`（10~20 字自然通顺的母题名）及两行竖屏封面参考标题（主标 ≤11 字，副标 ≤12 字）：两行合起来必须是一句自然顺口的正常中文话，每行只讲 1 个清晰意思，**严禁电报体词串硬挤**（❌「抽题考打机试严卡科研」「出差涉密薪资天花板低」）、严禁错别字与 AI 套词；\n"
            "3. 给出 `evidence_summary`（35~70 字概括原话中的真实案例/数字/机制依据）和 `core_points`（2~4 条核心干货要点）；\n"
            "4. 标明对应直播原话行号区间 `line_ranges`（形如 `[[1235,1331],[2429,2454]]`），方便后续写稿和二创精准回溯原话。\n\n"
            "严格输出纯 JSON：\n"
            '{"topics":[{"topic_id":"topic_01","topic_name":"一句通顺大白话母题名","title_line1":"...","title_line2":"...","hook":"3秒开场冲突句","evidence_summary":"原话关键案例/数据概括","core_points":["要点1","要点2"],"line_ranges":[[100,180]],"audience":"精准受众"}]}\n\n'
            f"真实直播观点素材：\n{json.dumps(raw_findings, ensure_ascii=False)}"
        )
        synthesized, meta2 = chat_json_provider(
            [{"role": "user", "content": synth_prompt}],
            provider=miner_provider,
            model=miner_model,
            max_tokens=12288,
            timeout=150,
            fallback_provider=fb_provider,
            fallback_model=fb_model,
        )
        total_cost += float(meta2.get("est_cny") or 0.0)
        actual_provider = str(meta2.get("provider") or miner_provider)
        actual_model = str(meta2.get("model") or miner_model)

    if not isinstance(synthesized, dict):
        synthesized = {"topics": synthesized if isinstance(synthesized, list) else []}

    # Validate & enrich every mother topic with grounded verbatim excerpt preview
    clean_topics: list[dict[str, Any]] = []
    for t in synthesized.get("topics") or []:
        clean_t = _normalize_mother_topic(t, transcript_path, total_lines, len(clean_topics) + 1)
        if clean_t is not None:
            clean_topics.append(clean_t)
    if not clean_topics and streamed_clean_topics:
        clean_topics = streamed_clean_topics

    synthesized["topics"] = clean_topics
    synthesized["source_transcript"] = str(transcript_path.resolve())
    synthesized["transcript_lines"] = total_lines
    synthesized["est_cost_cny"] = round(total_cost, 4)
    synthesized["mined_by"] = {
        "provider": actual_provider,
        "model": actual_model,
        "mode": mining_mode,
    }

    (out_dir / "topics.json").write_text(json.dumps(synthesized, ensure_ascii=False, indent=2), encoding="utf-8")

    # Also emit human-readable Markdown checklist for quick review
    md_lines = [
        f"# 自动提炼原始母料表（{transcript_path.name}）\n",
        f"> 模型：`{actual_provider}:{actual_model}`（`{mining_mode}`）· 共拆出 {len(clean_topics)} 个独立母料 · 预估费用：¥{total_cost:.4f}\n",
    ]
    for t in clean_topics:
        md_lines.append(f"## {t['topic_id']}｜{t['title_line1']} / {t['title_line2']}")
        md_lines.append(f"- **开场钩子**：{t.get('hook','')}")
        if t.get("evidence_summary"):
            md_lines.append(f"- **事实依据**：{t.get('evidence_summary','')}")
        md_lines.append(f"- **受众**：{t.get('audience','')}")
        md_lines.append(f"- **原话行号**：`{t.get('line_ranges', [])}`（约 {t.get('source_line_count', 0)} 行）")
        for idx, cp in enumerate(t.get("core_points") or [], start=1):
            md_lines.append(f"  {idx}. {cp}")
        md_lines.append("")
    (out_dir / "topics_review.md").write_text("\n".join(md_lines), encoding="utf-8")
    print(f"[mine DONE] {len(clean_topics)} mother topics saved to {out_dir / 'topics.json'} via {actual_provider}:{actual_model} ({mining_mode}, est ¥{total_cost:.4f})", flush=True)
    return synthesized


def _check_script_quality(script: dict[str, Any], profile: dict[str, Any]) -> list[str]:
    errs = validate_script_dict(script, profile)
    segs = script.get("segments") or []
    full_text = "".join(str(s.get("text", "")) for s in segs)

    # Enforce strict 4:6 visual_type pattern
    avatar_ids = set(profile["structure"]["avatar_segs"]) | {profile["structure"]["cta_seg"]}
    for s in segs:
        sid = s.get("id")
        want = "avatar" if sid in avatar_ids else "broll_full"
        if s.get("visual_type") != want:
            errs.append(f"{sid} visual_type should be '{want}', got '{s.get('visual_type')}'")

    # Check AI clichés in spoken text & title
    tr = script.get("title_recommended") or {}
    title_joined = f"{tr.get('line1', '')}{tr.get('line2', '')}"
    cliches = [w for w in AI_CLICHE_BANNED if w in full_text]
    if cliches:
        errs.append(f"Contains AI cliché words (must remove): {cliches}")
    title_bad = [w for w in ("考打", "底层逻辑", "天花板低", "免死牌", "一文不值", "四部曲") if w in title_joined]
    if title_bad:
        errs.append(f"Title contains typo or stiff/AI cliché words (rewrite into natural plain Chinese): {title_bad}")

    # Enforce tight 70-82s target length (360-470 spoken chars)
    zh_chars = len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z]", full_text))
    if zh_chars < 340 or zh_chars > 475:
        errs.append(f"Spoken length {zh_chars} chars outside ideal 75s window [340, 475]")

    # Check hard-sell / traffic diversion words that trigger short-video throttling
    diversion_hits = [w for w in ("后台私信", "私信我", "保研辅导", "加微信", "加我", "打公屏", "公屏上") if w in full_text]
    if diversion_hits:
        errs.append(f"Contains public-feed throttling/livestream words (remove): {diversion_hits}")

    return errs


def generate_script_three_stage(
    topic_brief: str,
    evidence_quotes: str,
    out_run_dir: pathlib.Path,
    profile: dict[str, Any],
    model: str | None = None,
    provider: str | None = None,
    variation_directive: str | None = None,
    existing_angles: list[str] | None = None,
) -> dict[str, Any]:
    """Fact-Anchored Adaptive-Structure 4:6 Copywriting Engine (defaults to configured Atlas Gemini 3.7 Flash).

    Extracts concrete facts from verbatim livestream quotes first, chooses the natural skeleton matching
    the material (case_mechanism / compare_math / multi_angle — never forcing '3 points' when unnatural),
    eliminates paraphrased repetition & hallucinated stages/tiers, and validates strictly in Python.
    """
    t0 = time.perf_counter()
    out_run_dir = out_run_dir.resolve()
    init_or_load_state(out_run_dir, topic_id=out_run_dir.name, profile_id=profile["account_id"])
    set_step_status(out_run_dir, "script", "running")

    settings = load_studio_settings()
    w_cfg = (settings.get("models") or {}).get("script_writer") or {}
    use_provider = provider or w_cfg.get("provider", "atlascloud")
    use_model = model or w_cfg.get("model", "google/gemini-3.7-flash")
    fb_provider = w_cfg.get("fallback_provider", "deepseek")
    fb_model = w_cfg.get("fallback_model", "deepseek-flash")

    examples = _load_gold_examples(limit=4)
    ex_text = _format_examples_for_prompt(examples)
    total_cost = 0.0

    variation_block = ""
    if variation_directive or existing_angles:
        lines_v = ["\n【多角度二创/三创硬约束（同一原始母料衍生，严禁撞稿）】"]
        if variation_directive:
            lines_v.append(f"- 本条指定切入角度：{variation_directive}")
        if existing_angles:
            lines_v.append("- 该母料已有以下版本，本条**必须更换全新的标题结构、开场 3 秒钩子与叙事切口**，严禁复述或照搬前作开头：")
            for ea in existing_angles[-6:]:
                lines_v.append(f"  · {ea}")
        lines_v.append("- 事实仍 100% 锚定【直播原话】，只换受众视角/冲突切口/论证顺序，严禁编造原文没有的案例或数字。")
        variation_block = "\n".join(lines_v) + "\n"

    try:
        prompt = f"""你是顶级工科保研短视频口播撰稿人。请严格参考【标杆范文】的说话口吻、克制感与高信息密度，基于【直播原话】写出一条 75 秒左右的 4:6 口播稿（精确 14 句，5 个自然段）。

【去水铁律（违反任何一条即不合格）】
1. **绝不硬套“第一件事/第二件事/第三件事”模板**：按直播素材本身选择最自然的结构（并在 `structure_type` 中注明）：
   - `case_mechanism`（真实痛点/案例开场 → 拆解背后的高校/导师真实规则 → 给出判断与实操路径）
   - `compare_math`（算清两条路径的时间成本、加分权重与结局差距 → 讲透为什么算错账 → 给出可执行顺序）
   - `multi_angle`（仅当直播原话确实包含 3 个互不重复的独立维度时，才分三点展开）
2. **零车轱辘同义反复**：14 句里禁止任何两句换个说法重复同一个观点！5 个段落必须层层推进全新的信息增量。
3. **硬事实锚定、严禁编造**：把【直播原话】里真实的学校/学院名、具体数字、时间周期、分区、专业或真实案例原汁原味写进正文（至少 4 处具体事实锚点）；**严禁编造或顺手补充直播原话未提及的时间阶段、院校层级（如原话没说“九推”或“985”绝不能自己加）或数据**；严禁写出不看原话也能编的 AI 空心道理！
4. **平静克制的正常高学历学姐口吻**：每句都是自然完整的正常中文句子，严禁电报碎句（如“转码的少，难。”），严禁伪口语口头禅（说白了/我跟你说/真的/挺现实/真想转），严禁公文套话（首先/其次/综上所述/底层逻辑/赋能）、违禁词（100%/保过/稳进/最牛）以及直播引流词（后台私信/私信我/保研辅导/加微信/打公屏/公屏上）。
5. **格式硬规范**：精确 14 句 `seg_01..seg_14`；`seg_01,04,07,10,13,14` 为 `avatar`，其余 8 句为 `broll_full`（每句附 2–3 个中文画面标签 `broll_tags`）；全篇有效字数严格控制在 **375–435 字**，不要写 `<#...#>` 停顿标签；`seg_14` 自然引导点击左下角关注并预约直播（`guide_text="点击左下角关注"`）。
6. **封面标题说人话铁律**：`title_recommended.line1`（8–11字）和 `line2`（8–12字）合起来必须是**一句通顺、一口气读得懂的正常中文短句**（主标抛话题/悬念，副标自然接出反差或结论，宁可只讲透 1 个点，绝不贪多）。**严禁电报体词串硬挤**（❌「抽题考打机试严卡科研」、❌「出差涉密薪资天花板低」）、严禁错别字（如「考打」应为「拷打」），严禁硬凑「四部曲/免死牌/底层逻辑」。✅ 好例子：`双非保研北航的路径` / `早就和你想的不一样`；`保研简历堆满大厂实习` / `导师怕你是来混文凭的`；`北航保研复试怎么刷人` / `机考不过连面试都进不去`。

【标杆范文（感受其高信息密度、具体事实锚点与不废话的节奏，不必照抄三件事句式）】
{ex_text}

【本次选题】
{topic_brief}
{variation_block}
【直播原话（唯一事实依据）】
{evidence_quotes}

先在 JSON 的 `extracted_facts` 中列出你从直播原话抓出的 5–8 条硬事实，再据此写出 14 句高密度口播稿。严格输出纯 JSON（不要额外文字）：
{{
  "structure_type": "case_mechanism | compare_math | multi_angle",
  "extracted_facts": ["硬事实1", "硬事实2"],
  "title_recommended": {{"id": "opt_1", "line1": "主标(8-11字)", "line2": "副标(8-12字)"}},
  "tagline": "4个英文关键词用 / 分隔，如 Baoyan / AI / Research / Paper",
  "segments": [
    {{
      "id": "seg_01",
      "text": "...",
      "guide_text": null,
      "visual_type": "avatar",
      "broll_tags": [],
      "highlight": ["关键词1", "关键词2"],
      "est_duration_sec": 5.5
    }}
  ]
}}"""

        print(f"[script] Generating anti-water 4:6 script via {use_provider}:{use_model}...", flush=True)
        script, m1 = chat_json_provider(
            [{"role": "user", "content": prompt}],
            provider=use_provider,
            model=use_model,
            max_tokens=12288,
            fallback_provider=fb_provider,
            fallback_model=fb_model,
        )
        total_cost += float(m1.get("est_cny") or 0.0)
        actual_model = m1.get("model", use_model)
        actual_provider = m1.get("provider", use_provider)

        # Deterministic validator + surgical auto-repair ONLY when a rule fails
        repair_rounds = 0
        for repair_round in range(1, 3):
            errs = _check_script_quality(script, profile)
            if not errs:
                break
            repair_rounds = repair_round
            print(f"[script] Auto-repair round {repair_round} for: {errs}", flush=True)
            fix_prompt = (
                "你输出的口播稿 JSON 未通过自动化质检，请仅修复以下具体问题，保持高信息密度、忠于原话、平实克制的完整正常句子（严禁改水、编造事实或加伪口语词），输出完整修复后的纯 JSON：\n"
                + "\n".join(f"- {e}" for e in errs)
                + "\n\n当前 JSON：\n"
                + json.dumps(script, ensure_ascii=False, indent=2)
            )
            script, m_fix = chat_json_provider(
                [{"role": "user", "content": fix_prompt}],
                provider=actual_provider,
                model=actual_model,
                max_tokens=12288,
                fallback_provider=fb_provider,
                fallback_model=fb_model,
            )
            total_cost += float(m_fix.get("est_cny") or 0.0)

        final_errs = _check_script_quality(script, profile)
        if final_errs:
            raise ValueError(f"Script still failed validation after auto-repair: {final_errs}")

        script["tts_text_full"] = "".join(s["text"] for s in script["segments"])
        script["generated_by"] = {
            "engine": "anti_water_fact_adaptive_v4_2",
            "provider": actual_provider,
            "model": actual_model,
            "structure_type": script.get("structure_type"),
            "repair_rounds": repair_rounds,
            "elapsed_sec": round(time.perf_counter() - t0, 2),
            "est_cost_cny": round(total_cost, 4),
        }

        out_path = out_run_dir / "script.json"
        out_path.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
        zh_chars = len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z]", script["tts_text_full"]))
        set_step_status(
            out_run_dir,
            "script",
            "waiting_review",
            summary={
                "title": script["title_recommended"],
                "spoken_chars": zh_chars,
                "elapsed_sec": script["generated_by"]["elapsed_sec"],
            },
            cost_update={"deepseek_est": round(total_cost, 4)},
        )
        print(
            f"[script DONE] {out_path} ({zh_chars} chars, {script['generated_by']['elapsed_sec']}s, est ¥{total_cost:.4f})",
            flush=True,
        )
        return script
    except Exception as e:
        set_step_status(out_run_dir, "script", "failed", error=str(e))
        raise


def suggest_derivative_angles(
    topic_title: str,
    core_points: list[str],
    audience: str,
    evidence_quotes: str,
    existing_branches: list[dict[str, Any]] | None = None,
    exclude_angle_names: list[str] | None = None,
    target_count: int = 6,
) -> dict[str, Any]:
    """Generate 4-6 grounded, non-overlapping derivative angles tailored to a specific mother topic's verbatim quotes."""
    settings = load_studio_settings()
    w_cfg = (settings.get("models") or {}).get("script_writer") or {}
    use_provider = w_cfg.get("provider", "atlascloud")
    use_model = w_cfg.get("model", "google/gemini-3.7-flash")
    fb_provider = w_cfg.get("fallback_provider", "deepseek")
    fb_model = w_cfg.get("fallback_model", "deepseek-flash")

    existing_lines: list[str] = []
    for b in existing_branches or []:
        vi = b.get("variant_index") or 1
        va = str(b.get("variant_angle") or ("主线直击" if vi == 1 else "")).strip()
        bt = str(b.get("title") or "").strip()
        bo = str(b.get("opening") or "").strip()
        existing_lines.append(
            f"- v{vi}（角度：{va or '主线'}）｜标题：《{bt}》" + (f"｜开头：{bo}" if bo else "")
        )
    existing_block = "\n".join(existing_lines) if existing_lines else "（暂无已生成分档）"

    excl_clean = [str(x).strip() for x in (exclude_angle_names or []) if str(x).strip()]
    excl_block = "、".join(excl_clean) if excl_clean else "（无）"

    points_text = "；".join(str(p).strip() for p in (core_points or []) if str(p).strip()) or "（见下方原话）"
    trimmed_quotes = evidence_quotes[:7000]

    prompt = f"""你是工科保研/升学/求职短视频策划总监。现在创作者要把【同一个母题】基于【同一段直播原话】拆出多个差异化口播角度，请你给出还能继续拍的、彼此明显区分的候选切入角度，供创作者逐个勾选。

【母题信息】
- 母题标题：{topic_title}
- 核心要点：{points_text}
- 原始受众：{audience or '工科大学生/保研及求职群体'}

【已有分档（严禁与这些标题/开头/角度重复）】
{existing_block}

【已推荐过、本次不要重复的角度名】
{excl_block}

【直播原话（唯一事实依据，严禁脱离原话硬套不相关的通用标签）】
{trimmed_quotes}

【策划硬要求】
1. 必须 **100% 贴合上面这段直播原话真实讲到的内容**：原话讲的是复试机试就切复试机试的细分痛点，原话讲的是研究生实习就切实习决策/导师放人/转正逻辑——**绝不要机械硬套和本篇内容无关的标签**（比如原话讲研究生实习，绝不要给“大三急救”或“低年级保研布局”）。
2. 给出 **{max(3, min(8, target_count))} 个** 真正有实质差异的角度（若原话素材本身只够支撑 3–5 个不注水的真角度，就给 3–5 个，宁缺毋滥，不要为了凑数硬编）。
3. 每个角度之间必须在「受众细分 / 冲突切口 / 论证视角 / 情绪张力」上形成肉眼可见的差别，让创作者一眼看懂“拍这条和拍上一条有什么不同”。
4. 每个角度包含 4 个字段：
   - `name`：4–8 字精炼角度名（直白好懂，如「机试踩坑预警」「导师放人博弈」「双非简历硬门槛」）
   - `target_audience`：4–8 字精准适用人群（如「准备北航复试同学」「研一想实习同学」）
   - `hook_preview`：16–30 字开场切口预览，必须锚定直播原话里的具体事实或反常识点
   - `description`：45–85 字给撰稿人的具体写稿指令，写清要放大原话里的哪部分事实、用什么反差展开、如何避免和已有版本撞稿

严格输出纯 JSON（不要额外说明文字）：
{{
  "angles": [
    {{
      "name": "...",
      "target_audience": "...",
      "hook_preview": "...",
      "description": "..."
    }}
  ]
}}"""

    raw, meta = chat_json_provider(
        [{"role": "user", "content": prompt}],
        provider=use_provider,
        model=use_model,
        max_tokens=4096,
        timeout=60,
        fallback_provider=fb_provider,
        fallback_model=fb_model,
    )

    items = raw.get("angles") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    seen_names: set[str] = {x.lower() for x in excl_clean}
    for b in existing_branches or []:
        va = str(b.get("variant_angle") or "").strip()
        if va:
            seen_names.add(va.lower())

    clean_angles: list[dict[str, Any]] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()[:20]
        if not name or name.lower() in seen_names:
            continue
        seen_names.add(name.lower())
        desc = str(it.get("description") or "").strip()
        hook = str(it.get("hook_preview") or "").strip()
        aud = str(it.get("target_audience") or "").strip()[:18]
        aid = "ang_" + hashlib.sha256(f"{topic_title}:{name}".encode("utf-8")).hexdigest()[:8]
        clean_angles.append({
            "id": aid,
            "name": name,
            "target_audience": aud,
            "hook_preview": hook,
            "description": desc or f"围绕「{name}」切入并展开直播原话事实，更换全新标题与开场钩子。",
            "source": "ai",
        })

    return {
        "angles": clean_angles,
        "provider": str(meta.get("provider") or use_provider),
        "model": str(meta.get("model") or use_model),
        "est_cost_cny": round(float(meta.get("est_cny") or 0.0), 4),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="DeepSeek Topic Miner & 3-Stage Anti-AI-Smell Script Generator")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_mine = sub.add_parser("mine-topics", help="Mine grounded topics from raw livestream transcript")
    p_mine.add_argument("--transcript", required=True)
    p_mine.add_argument("--out-dir", required=True)
    p_mine.add_argument("--num-topics", type=int, default=8)
    p_mine.add_argument("--chunk-lines", type=int, default=550)

    p_wr = sub.add_parser("write-script", help="Generate a 4:6 script.json via 3-stage DeepSeek pipeline")
    p_wr.add_argument("--out-run-dir", required=True)
    p_wr.add_argument("--topic-brief", required=True, help="Topic title/angle/points summary")
    p_wr.add_argument("--transcript", default=None, help="Path to normalized.txt")
    p_wr.add_argument("--line-ranges", default=None, help='JSON line ranges e.g. "[[1235,1331],[2429,2454]]"')
    p_wr.add_argument("--evidence-file", default=None, help="Optional direct text file of transcript quotes")
    p_wr.add_argument("--model", default="deepseek-flash")
    p_wr.add_argument("--profile", default=None)

    args = ap.parse_args()
    if args.cmd == "mine-topics":
        mine_topics_from_transcript(
            pathlib.Path(args.transcript),
            pathlib.Path(args.out_dir),
            num_topics=args.num_topics,
            chunk_lines=args.chunk_lines,
        )
    elif args.cmd == "write-script":
        profile = load_profile(args.profile)
        if args.evidence_file:
            evidence = pathlib.Path(args.evidence_file).read_text(encoding="utf-8")
        elif args.transcript and args.line_ranges:
            ranges = [tuple(pair) for pair in json.loads(args.line_ranges)]
            evidence = _extract_transcript_excerpt(pathlib.Path(args.transcript), ranges)
        else:
            raise ValueError("Provide either --evidence-file or (--transcript + --line-ranges)")
        generate_script_three_stage(
            topic_brief=args.topic_brief,
            evidence_quotes=evidence,
            out_run_dir=pathlib.Path(args.out_run_dir),
            profile=profile,
            model=args.model,
        )


if __name__ == "__main__":
    main()
