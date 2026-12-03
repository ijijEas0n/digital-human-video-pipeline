#!/usr/bin/env python3
"""Step 1-2: DeepSeek API Topic Miner & Three-Stage Anti-AI-Smell 4:6 Copywriting Engine."""
from __future__ import annotations

import argparse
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
from .deepseek_client import chat_json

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


def mine_topics_from_transcript(
    transcript_path: pathlib.Path,
    out_dir: pathlib.Path,
    num_topics: int = 8,
    chunk_lines: int = 550,
    exclude_titles: list[str] | None = None,
) -> dict[str, Any]:
    """Two-step grounded topic mining: deepseek-flash scans chunks -> deepseek-v4-pro synthesizes ranked topic cards."""
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = transcript_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    total_lines = len(lines)
    total_cost = 0.0
    raw_findings = []

    print(f"[mine] Scanning {transcript_path.name} ({total_lines} lines) in {chunk_lines}-line chunks...", flush=True)
    for start_idx in range(0, total_lines, chunk_lines):
        end_idx = min(total_lines, start_idx + chunk_lines)
        block = "\n".join(f"L{i}: {lines[i - 1]}" for i in range(start_idx + 1, end_idx + 1) if lines[i - 1].strip())
        if len(block) < 100:
            continue
        prompt = (
            "你是教育/保研垂类短视频内容矿工。请从下面这段真实主播直播转写中，提取 **2到4个** 有反常识信息差、具体案例或痛点冲击力的干货观点。\n"
            "严格要求：\n"
            "1. 严禁编造任何原文没有的院校、数字或案例；\n"
            "2. 保留原文里的具体数据、学院名、真实案例和行号区间；\n"
            "3. 严格输出纯 JSON 数组：\n"
            '[{"claim":"一句话核心反常识观点","evidence_facts":["带数字/校名的具体事实"],"line_start":100,"line_end":180,"audience":"受众"}]\n\n'
            f"直播转写片段（L{start_idx+1}-L{end_idx}）：\n{block}"
        )
        res_json, meta = chat_json([{"role": "user", "content": prompt}], model="deepseek-flash", max_tokens=3000)
        total_cost += meta["est_cny"]
        if isinstance(res_json, list):
            raw_findings.extend(res_json)
        print(f"  chunk L{start_idx+1}-L{end_idx}: {len(res_json) if isinstance(res_json, list) else 0} findings", flush=True)

    excl_note = f"需避开已做过的选题：{exclude_titles}" if exclude_titles else ""
    synth_prompt = (
        f"你是顶级保研短视频选题策划。请根据以下从直播原片挖出的真实观点素材，合并去重并筛选出最容易爆的 **{num_topics} 个独立短视频选题**。{excl_note}\n"
        "每个选题必须：\n"
        "1. 有明确反常识冲突，适合 75 秒内讲清“3件事/3个坑”；\n"
        "2. 给出两行竖屏封面标题（主标 ≤11 字，副标 ≤12 字，犀利具体，禁止鸡汤）；\n"
        "3. 标明对应直播原话行号区间 `line_ranges`（形如 `[[1235,1331],[2429,2454]]`），方便后续写稿精准回溯原话。\n\n"
        "严格输出纯 JSON：\n"
        '{"topics":[{"topic_id":"topic_01","title_line1":"...","title_line2":"...","hook":"3秒开场冲突句","core_points":["要点1","要点2","要点3"],"line_ranges":[[100,180]],"audience":"..."}]}\n\n'
        f"真实直播观点素材：\n{json.dumps(raw_findings, ensure_ascii=False)}"
    )
    synthesized, meta2 = chat_json([{"role": "user", "content": synth_prompt}], model="deepseek-flash", max_tokens=8192)
    total_cost += meta2["est_cny"]
    synthesized["source_transcript"] = str(transcript_path.resolve())
    synthesized["est_cost_cny"] = round(total_cost, 4)

    (out_dir / "topics.json").write_text(json.dumps(synthesized, ensure_ascii=False, indent=2), encoding="utf-8")

    # Also emit human-readable Markdown checklist for quick review
    md_lines = [f"# 自动提炼选题审核表（{transcript_path.name}）\n", f"> 预估 DeepSeek 费用：¥{total_cost:.4f}\n"]
    for t in synthesized.get("topics") or []:
        md_lines.append(f"## {t['topic_id']}｜{t['title_line1']} / {t['title_line2']}")
        md_lines.append(f"- **开场钩子**：{t.get('hook','')}")
        md_lines.append(f"- **受众**：{t.get('audience','')}")
        md_lines.append(f"- **原话行号**：`{t.get('line_ranges', [])}`")
        for idx, cp in enumerate(t.get("core_points") or [], start=1):
            md_lines.append(f"  {idx}. {cp}")
        md_lines.append("")
    (out_dir / "topics_review.md").write_text("\n".join(md_lines), encoding="utf-8")
    print(f"[mine DONE] {len(synthesized.get('topics', []))} topics saved to {out_dir / 'topics.json'} (est ¥{total_cost:.4f})", flush=True)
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

    # Check AI clichés
    cliches = [w for w in AI_CLICHE_BANNED if w in full_text]
    if cliches:
        errs.append(f"Contains AI cliché words (must remove): {cliches}")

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
    model: str = "deepseek-flash",
) -> dict[str, Any]:
    """Single-pass Calm Few-Shot generation + Deterministic Python Validator (auto-repair only on violation).

    Empirical finding (2026-12-03): running a second 'make it colloquial' rewrite pass on Flash degrades quality
    by introducing telegraphic fragments and fake-colloquial fillers. Grounding directly on 2 approved gold
    examples + verbatim livestream quotes in one clean pass is ~2.5x faster, ~2.5x cheaper (~¥0.04), and matches
    the approved v4 calm spoken cadence.
    """
    t0 = time.perf_counter()
    out_run_dir = out_run_dir.resolve()
    init_or_load_state(out_run_dir, topic_id=out_run_dir.name, profile_id=profile["account_id"])
    set_step_status(out_run_dir, "script", "running")

    examples = _load_gold_examples(limit=2)
    ex_text = _format_examples_for_prompt(examples)
    total_cost = 0.0

    try:
        prompt = f"""你是工科保研短视频口播撰稿人。请严格模仿下面两篇【已验收定稿】的说话语气、句子完整度和克制感，基于【直播原话】写出一条 75 秒左右的 4:6 口播稿（精确 14 句，5 个逻辑段）。

【核心风格要求：平静、清楚、克制的正常高学历学姐说话】
1. 每一句都必须是自然完整的正常中文句子，严禁为了“装口语”故意拆成电报碎句（绝不能出现「转码的少，难。」「具身智能，行。」这种单字断句）；
2. 严禁任何表演性语气词和伪口语口头禅（绝不能出现：说白了、我跟你说、真的、挺现实、真想转、我再说一遍、别客气、咋办、其实吧、老实说）；
3. 也不要用公文连接词和营销套话（首先、其次、综上所述、值得注意的是、不仅如此、底层逻辑、赋能、最贵的坑、少走一整年弯路）；
4. 所有事实、专业、案例只取自【直播原话】，不要把直播间里的听众名字或“打公屏上 / 后台私信 / 保研辅导”等直播引流词带进短视频，不要重复讲同一个案例两遍，相邻句子逻辑自洽；
5. 严格按 14 句 4:6 排布：`seg_01, 04, 07, 10, 13, 14` 为 `avatar`，其余 8 句（`seg_02, 03, 05, 06, 08, 09, 11, 12`）为 `broll_full`（每句附 2–3 个中文画面标签 `broll_tags`）；
6. 全篇有效字数严格控制在 **375–435 字**，不要写 `<#0.14#>` 停顿标签，禁止绝对化违禁词（100%/保过/稳进/最牛）；`seg_14` 统一为自然引导点击左下角关注并预约直播（`guide_text="点击左下角关注"`）。

【已验收定稿（严格对照这种平实自然的语气与节奏）】
{ex_text}

【本次选题】
{topic_brief}

【直播原话（唯一事实依据）】
{evidence_quotes}

请严格输出纯 JSON（不要额外文字）：
{{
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

        print(f"[script] Generating calm Few-Shot 4:6 script via {model}...", flush=True)
        script, m1 = chat_json([{"role": "user", "content": prompt}], model=model, max_tokens=12288)
        total_cost += m1["est_cny"]

        # Deterministic validator + surgical auto-repair ONLY when a rule fails
        repair_rounds = 0
        for repair_round in range(1, 3):
            errs = _check_script_quality(script, profile)
            if not errs:
                break
            repair_rounds = repair_round
            print(f"[script] Auto-repair round {repair_round} for: {errs}", flush=True)
            fix_prompt = (
                "你输出的口播稿 JSON 未通过自动化质检，请仅修复以下具体问题，保持平实克制的完整正常句子（严禁改成碎句或加伪口语词），输出完整修复后的纯 JSON：\n"
                + "\n".join(f"- {e}" for e in errs)
                + "\n\n当前 JSON：\n"
                + json.dumps(script, ensure_ascii=False, indent=2)
            )
            script, m_fix = chat_json([{"role": "user", "content": fix_prompt}], model=model, max_tokens=12288)
            total_cost += m_fix["est_cny"]

        final_errs = _check_script_quality(script, profile)
        if final_errs:
            raise ValueError(f"Script still failed validation after auto-repair: {final_errs}")

        script["tts_text_full"] = "".join(s["text"] for s in script["segments"])
        script["generated_by"] = {
            "engine": "deepseek_calm_fewshot_v4",
            "model": model,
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
