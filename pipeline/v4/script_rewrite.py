#!/usr/bin/env python3
"""Real AI Script Rewrite Engine (Full-script & Exact-offset Selection) + Strict Contract Validation."""
from __future__ import annotations

import copy
import json
import pathlib
import re
import uuid
from typing import Any

from .common import (
    atomic_write_json,
    compute_script_hash,
    read_state_readonly,
    update_state_atomic,
    utc_now_iso,
    validate_script_dict,
)
from .deepseek_client import chat_json, chat_json_provider
from .script_structure import resolve_script_structure
from .step_script_gen import _check_script_quality, _format_examples_for_prompt, _load_gold_examples, _sanitize_card_spec
from .studio_config import load_studio_settings


def recompute_script_derived_fields(script: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    """Recompute tts_text_full, prune stale highlights, enforce visual_type metadata consistency."""
    out = copy.deepcopy(script)
    segs = out.get("segments") or []
    st = resolve_script_structure(out, profile)
    cta_seg = st["cta_seg"]
    avatar_ids = set(st["avatar_segs"]) | ({cta_seg} if cta_seg else set())
    for s in segs:
        txt = str(s.get("text") or "").strip()
        s["text"] = txt
        raw_hl = s.get("highlight") or []
        s["highlight"] = [kw for kw in raw_hl if isinstance(kw, str) and kw and kw in txt]
        n_chars = len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z]", txt))
        s["est_duration_sec"] = round(max(1.5, n_chars / 5.6), 1)
        if s.get("id") == cta_seg and not s.get("guide_text"):
            s["guide_text"] = profile.get("packaging", {}).get("cta_text", "点击左下角关注")
        if s.get("visual_type") == "info_card":
            s["card_spec"] = _sanitize_card_spec(s.get("card_spec"), fallback_text=txt)
            s["broll_tags"] = []
        elif s.get("id") in avatar_ids and s.get("visual_type") != "avatar_pip":
            s.setdefault("broll_tags", [])
    out["tts_text_full"] = "".join(str(s.get("text", "")) for s in segs)
    return out


def validate_editable_script(script: dict[str, Any], profile: dict[str, Any], strict_ai_rules: bool = False) -> list[str]:
    """Validate script contract (strict_ai_rules enforces clichés + length window + structure for AI candidates)."""
    if strict_ai_rules:
        return _check_script_quality(script, profile)
    errs = validate_script_dict(script, profile)
    st = resolve_script_structure(script, profile)
    if st["is_legacy_v4"]:
        avatar_ids = set(profile["structure"]["avatar_segs"]) | {profile["structure"]["cta_seg"]}
        for s in script.get("segments") or []:
            sid = s.get("id")
            want = "avatar" if sid in avatar_ids else "broll_full"
            if s.get("visual_type") != want:
                errs.append(f"{sid} 画面类型必须保持为 '{want}'（当前为 '{s.get('visual_type')}'）")
    return errs


def format_source_quotes_text(source_quotes: dict[str, Any] | None) -> str:
    excerpts = (source_quotes or {}).get("excerpts") or []
    if not excerpts:
        return "（无关联直播原文，请严格基于当前稿件已有事实改写，严禁编造任何新数据、学校或案例）"
    lines = []
    for ex in excerpts:
        lines.append(f"[第 {ex.get('line_start')}–{ex.get('line_end')} 行] {ex.get('text', '')}")
    return "\n\n".join(lines)


def _heuristic_selection_suggestions(
    seg_text: str,
    actual_span: str,
    seg_idx: int,
    total_segs: int,
    visual_type: str,
    has_quotes: bool,
    exclude_labels: set[str] | None = None,
) -> list[dict[str, str]]:
    """Fast deterministic sentence-aware fallback suggestions (0ms, no LLM needed)."""
    excluded = exclude_labels or set()
    pool: list[dict[str, str]] = []
    span_len = len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z]", actual_span))
    has_num = bool(re.search(r"\d|[一二三四五六七八九十百千万两半]+[%％万千百个名所年天月]", actual_span))

    if seg_idx == 0:
        pool.extend([
            {
                "label": "改成反问开场",
                "instruction": "把选中片段改成更有代入感的口语反问或直击痛点的开头，保留原事实不夸大",
                "hint": "开篇第一句用反问更容易在前 3 秒留住刷到的人",
            },
            {
                "label": "直接抛核心结论",
                "instruction": "去掉铺垫，把选中片段改成开门见山的干脆判断，让观众一眼抓到重点",
                "hint": "开头把核心观点前置，减少前戏流失",
            },
            {
                "label": "拉近学姐口吻",
                "instruction": "把选中片段改成像跟学弟学妹当面聊天一样自然克制的口语，不端着",
                "hint": "去掉书面味，开头听起来更真实可信",
            },
        ])
    elif seg_idx >= max(0, total_segs - 1):
        pool.extend([
            {
                "label": "收尾更干脆自然",
                "instruction": "把结尾选中片段收得更干净利落，不拖沓、不带推销腔",
                "hint": "最后一句利落收口，观感更高级",
            },
            {
                "label": "加强行动提醒",
                "instruction": "在不违反平台规范的前提下，让结尾的提醒更具体有画面感、更想点关注或收藏",
                "hint": "给观众一个明确的下一步动作理由",
            },
        ])

    if visual_type == "info_card":
        pool.append({
            "label": "提炼信息卡短句",
            "instruction": "把选中片段压缩成适合信息卡画面配合播报的短促清晰判断，重点一目了然",
            "hint": "信息卡画面配短平快结论，听觉视觉更同步",
        })
    elif visual_type == "avatar" and seg_idx > 0:
        pool.append({
            "label": "突出出镜强调感",
            "instruction": "这里是出镜口播重点句，把选中片段改得更有重音和停顿节奏，像面对面划重点",
            "hint": "出镜画面适合更有重音停顿的口播表达",
        })

    if has_quotes:
        pool.append({
            "label": "补直播原话细节",
            "instruction": "对照直播原话摘录，把选中片段换成更有原话真实质感或更具体依据的表述（严禁编造原话外事实）",
            "hint": "把原话里真实的具体信息揉进这句话，更有说服力",
        })

    if has_num:
        pool.append({
            "label": "放大数字对比感",
            "instruction": "保留准确数字不变，调整语序突出数字带来的反差或直观感受，更好听懂",
            "hint": "带数字的句子强调对比，观众一下就能记住",
        })

    if span_len >= 18:
        pool.append({
            "label": "拆短句更好喘气",
            "instruction": "把这段较长的选中内容拆成节奏明快的短分句，保留全部核心信息，口播不绕口",
            "hint": "选段偏长，拆短后数字人配音断句会更顺",
        })
    else:
        pool.append({
            "label": "换更顺口的说法",
            "instruction": "保持原意与字数相近，把选中片段换成日常口播更顺口、不书面化的自然表达",
            "hint": "去掉书面词，念出来更像真人随口说",
        })

    pool.extend([
        {
            "label": "突出反差重点",
            "instruction": "在严格忠于原事实的前提下，强化选中片段里和常规认知不同的反差点，让重点更抓耳",
            "hint": "点出反差，比平铺直叙更容易让人听进去",
        },
        {
            "label": "去冗余更利落",
            "instruction": "删掉选中片段里多余的虚词和重复修饰，字字落在核心信息上",
            "hint": "压紧信息密度，口播节奏更干脆",
        },
        {
            "label": "说得更具体直白",
            "instruction": "把选中片段里偏抽象的说法换成直白好懂的大白话，不增编新事实",
            "hint": "把抽象概念落到直白表述，观众零门槛听懂",
        },
    ])

    picked: list[dict[str, str]] = []
    seen: set[str] = set(excluded)
    for item in pool:
        lbl = item["label"]
        if lbl in seen:
            continue
        seen.add(lbl)
        picked.append(item)
        if len(picked) >= 3:
            break
    # If exclude_labels exhausted most items, allow fallback from pool ignoring excluded
    if len(picked) < 3:
        for item in pool:
            if all(p["label"] != item["label"] for p in picked):
                picked.append(item)
                if len(picked) >= 3:
                    break
    return picked[:3]


def suggest_selection_rewrite_options(
    script: dict[str, Any],
    seg_id: str,
    start_offset: int,
    end_offset: int,
    expected_span: str = "",
    source_quotes: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    current_seg_text: str | None = None,
    exclude_labels: list[str] | None = None,
    model: str = "deepseek-flash",
    chat_fn: Any = chat_json,
) -> dict[str, Any]:
    """Generate 3 dynamic, sentence-specific optimization chips for a highlighted script span.

    Gracefully falls back to deterministic context-aware heuristics if LLM fails.
    """
    segs = script.get("segments") or []
    seg_idx = next((i for i, s in enumerate(segs) if s.get("id") == seg_id), None)
    if seg_idx is None:
        raise ValueError(f"找不到指定句子: {seg_id}")

    seg_text = str(current_seg_text if current_seg_text is not None else (segs[seg_idx].get("text") or ""))
    if not (0 <= start_offset < end_offset <= len(seg_text)):
        raise ValueError(f"选中范围越界: [{start_offset}, {end_offset}] (句长 {len(seg_text)})")
    actual_span = seg_text[start_offset:end_offset]
    if expected_span and actual_span != expected_span:
        # Try locating expected_span gracefully if minor unsaved drift occurred
        found_at = seg_text.find(expected_span)
        if found_at >= 0:
            start_offset = found_at
            end_offset = found_at + len(expected_span)
            actual_span = expected_span
        else:
            raise ValueError("选中文字与当前句子内容不一致，请重新划选")

    total_segs = len(segs)
    visual_type = str(segs[seg_idx].get("visual_type") or "broll_full")
    prev_text = str(segs[seg_idx - 1].get("text") or "") if seg_idx > 0 else "（开篇第一句）"
    next_text = str(segs[seg_idx + 1].get("text") or "") if seg_idx + 1 < total_segs else "（结尾最后一句）"
    prefix = seg_text[:start_offset]
    suffix = seg_text[end_offset:]

    quotes_raw = format_source_quotes_text(source_quotes)
    has_quotes = bool((source_quotes or {}).get("excerpts"))
    quotes_snippet = quotes_raw[:1400] + ("…" if len(quotes_raw) > 1400 else "")
    excl_list = [str(x).strip() for x in (exclude_labels or []) if str(x).strip()]
    excl_set = set(excl_list)

    fallback_opts = _heuristic_selection_suggestions(
        seg_text=seg_text,
        actual_span=actual_span,
        seg_idx=seg_idx,
        total_segs=total_segs,
        visual_type=visual_type,
        has_quotes=has_quotes,
        exclude_labels=excl_set,
    )

    role_label = (
        "开篇第1句（抓注意力钩子）"
        if seg_idx == 0
        else ("结尾最后1句（收口与引导）" if seg_idx == total_segs - 1 else (
            "出镜口播重点句" if visual_type == "avatar" else (
                "信息卡结论句" if visual_type == "info_card" else "空镜展开句"
            )
        ))
    )

    excl_prompt = (
        f"\n注意：请避开以下已经给过的方向，换 3 个全新角度：{'、'.join(excl_list)}"
        if excl_list
        else ""
    )

    prompt = (
        "你是短视频口播审稿助手。创作者刚刚在口播稿中划中了 `[[...]]` 这一段文字，正打算优化它。\n"
        "请你站在创作者视角，紧密结合**这句话的具体意思、它在整篇中的位置角色、前后文以及直播原话**，"
        "预测他此时最可能想问/想改/想优化的 **3 个截然不同的具体方向**。\n\n"
        "严格要求：\n"
        "1. 3 个方向必须**量身定制给当前划中的这段具体内容**，一眼就能看出是针对这句话设计的；\n"
        "2. 严禁使用放哪句都能套的万金油模板词（禁用“更口语”“更精简”“更有冲击力”“优化表达”“更流畅”）；\n"
        "3. 每个方向包含：\n"
        "   - `label`: 4–8 个中文字的短按钮文案，直白有力，让人一眼看懂点了会怎么改（例如“补原话对比”“点出不卡双非”“改成痛点反问”“拆成两句好读”）；\n"
        "   - `instruction`: 20–45 字给 AI 改写引擎执行的具体修改指令（必须注明保持原事实、严禁编造直播原话外的新数字/院校/案例）；\n"
        "   - `hint`: 10–22 字说明为什么这句话适合这样改（用于悬停解释）。\n"
        "4. 3 个方向要拉开差异（比如：角度/信息依据 vs 表达节奏/口吻 vs 情绪张力/强调点）。\n"
        "5. 严格输出纯 JSON，不要任何解释文字：\n"
        '{"options":[{"label":"...","instruction":"...","hint":"..."},{"label":"...","instruction":"...","hint":"..."},{"label":"...","instruction":"...","hint":"..."}]}'
        f"{excl_prompt}\n\n"
        f"【句子位置与画面】第 {seg_idx + 1}/{total_segs} 句 · {role_label}\n"
        f"【上一句】{prev_text}\n"
        f"【当前句（划中部分在 [[...]] 内）】{prefix}[[{actual_span}]]{suffix}\n"
        f"【下一句】{next_text}\n"
        f"【直播原话参考】\n{quotes_snippet}"
    )

    generic_ban = {"更口语", "更精简", "更有冲击力", "优化表达", "更流畅", "更自然"}
    try:
        if chat_fn is chat_json:
            st_models = (load_studio_settings().get("models") or {}).get("script_selection_rewrite") or {}
            use_provider = str(st_models.get("provider") or "deepseek")
            use_model = str(st_models.get("model") or model)
            fb_provider = str(st_models.get("fallback_provider") or ("atlascloud" if use_provider == "deepseek" else "deepseek"))
            fb_model = str(st_models.get("fallback_model") or ("google/gemini-3.7-flash" if fb_provider == "atlascloud" else "deepseek-flash"))
            res_json, meta = chat_json_provider(
                [{"role": "user", "content": prompt}],
                provider=use_provider,
                model=use_model,
                max_tokens=2048,
                fallback_provider=fb_provider,
                fallback_model=fb_model,
            )
        else:
            res_json, meta = chat_fn([{"role": "user", "content": prompt}], model=model, max_tokens=2048)
        raw_opts = (res_json or {}).get("options") if isinstance(res_json, dict) else None
        cleaned: list[dict[str, str]] = []
        seen_labels: set[str] = set(excl_set)
        if isinstance(raw_opts, list):
            for item in raw_opts:
                if not isinstance(item, dict):
                    continue
                lbl = re.sub(r"^[「『\"'【\[]+|[」』\"'】\]]+$", "", str(item.get("label") or "").strip())
                instr = str(item.get("instruction") or "").strip()
                hint = str(item.get("hint") or "").strip()
                if not lbl or not instr or lbl in seen_labels or lbl in generic_ban:
                    continue
                if len(lbl) > 10:
                    lbl = lbl[:10]
                seen_labels.add(lbl)
                cleaned.append({"label": lbl, "instruction": instr, "hint": hint or instr[:24]})
                if len(cleaned) >= 3:
                    break

        if len(cleaned) >= 2:
            # Top up to 3 if model only returned 2 valid items
            for fb in fallback_opts:
                if len(cleaned) >= 3:
                    break
                if fb["label"] not in seen_labels:
                    cleaned.append(fb)
                    seen_labels.add(fb["label"])
            return {
                "ok": True,
                "seg_id": seg_id,
                "span": actual_span,
                "options": cleaned[:3],
                "source": "ai",
                "est_cost_cny": round(float((meta or {}).get("est_cny") or 0.0), 5),
            }
    except Exception:
        pass

    return {
        "ok": True,
        "seg_id": seg_id,
        "span": actual_span,
        "options": fallback_opts,
        "source": "heuristic",
        "est_cost_cny": 0.0,
    }


def rewrite_selection_candidate(
    script: dict[str, Any],
    base_script_rev: int,
    seg_id: str,
    start_offset: int,
    end_offset: int,
    expected_span: str,
    instruction: str,
    source_quotes: dict[str, Any] | None,
    profile: dict[str, Any],
    model: str = "deepseek-flash",
    chat_fn: Any = chat_json,
) -> dict[str, Any]:
    """Generate a selection-only AI rewrite candidate strictly bounded to [start_offset, end_offset].

    Never mutates disk; returns a candidate for user confirmation.
    """
    segs = script.get("segments") or []
    seg_idx = next((i for i, s in enumerate(segs) if s.get("id") == seg_id), None)
    if seg_idx is None:
        raise ValueError(f"找不到指定句子: {seg_id}")
    seg_text = str(segs[seg_idx].get("text") or "")
    if not (0 <= start_offset < end_offset <= len(seg_text)):
        raise ValueError(f"选中范围越界: [{start_offset}, {end_offset}] (句长 {len(seg_text)})")
    actual_span = seg_text[start_offset:end_offset]
    if expected_span and actual_span != expected_span:
        raise ValueError("稿件内容已变化，选中文字与当前版本不一致，请重新划选")

    prev_text = str(segs[seg_idx - 1].get("text") or "") if seg_idx > 0 else "（开篇第一句）"
    next_text = str(segs[seg_idx + 1].get("text") or "") if seg_idx + 1 < len(segs) else "（结尾最后一句）"
    prefix = seg_text[:start_offset]
    suffix = seg_text[end_offset:]
    quotes_text = format_source_quotes_text(source_quotes)

    prompt = (
        "你是工科保研短视频口播编辑。请**只改写**句子中被 `[[...]]` 标出的选中片段，其余文字一字不动，保证拼回原句后流畅自然。\n"
        "严格要求：\n"
        "1. 保持平静、克制、自然的学姐口吻，严禁电报碎句（如“，难。”“，行。”）或营销套话、绝对化违禁词；\n"
        "2. 严禁编造任何原文和直播原话中没有的院校、数字或案例；\n"
        "3. `replacement` 长度与原选中片段相近，无缝衔接前后文；\n"
        "4. 严格输出纯 JSON：\n"
        '{"replacement":"仅替换选中片段的新文字","reason":"一句话说明怎么改的"}\n\n'
        f"【上一句】{prev_text}\n"
        f"【当前句（仅改 [[...]] 内）】{prefix}[[{actual_span}]]{suffix}\n"
        f"【下一句】{next_text}\n"
        f"【修改要求】{instruction.strip() or '更自然口语化'}\n"
        f"【直播原话依据】\n{quotes_text}"
    )

    if chat_fn is chat_json:
        st_models = (load_studio_settings().get("models") or {}).get("script_selection_rewrite") or {}
        use_provider = str(st_models.get("provider") or "deepseek")
        use_model = str(st_models.get("model") or model)
        fb_provider = str(st_models.get("fallback_provider") or ("atlascloud" if use_provider == "deepseek" else "deepseek"))
        fb_model = str(st_models.get("fallback_model") or ("google/gemini-3.7-flash" if fb_provider == "atlascloud" else "deepseek-flash"))
        res_json, meta = chat_json_provider(
            [{"role": "user", "content": prompt}],
            provider=use_provider,
            model=use_model,
            max_tokens=4096,
            fallback_provider=fb_provider,
            fallback_model=fb_model,
        )
    else:
        res_json, meta = chat_fn([{"role": "user", "content": prompt}], model=model, max_tokens=4096)
    replacement = str((res_json or {}).get("replacement") or "").strip()
    if not replacement:
        raise ValueError("模型未返回有效替换文本，请重试或换个说法")

    new_seg_text = prefix + replacement + suffix
    candidate = copy.deepcopy(script)
    candidate["segments"][seg_idx]["text"] = new_seg_text
    candidate = recompute_script_derived_fields(candidate, profile)

    # Check structural validity (non-strict length tolerance for small edits, strict banned words/tags/structure)
    val_errs = validate_editable_script(candidate, profile, strict_ai_rules=False)
    return {
        "ok": len(val_errs) == 0,
        "candidate_id": f"sel_{uuid.uuid4().hex[:8]}",
        "mode": "selection",
        "base_script_rev": base_script_rev,
        "base_script_hash": compute_script_hash(script),
        "seg_id": seg_id,
        "seg_idx": seg_idx,
        "start_offset": start_offset,
        "end_offset": end_offset,
        "original_span": actual_span,
        "replacement_span": replacement,
        "full_segment_before": seg_text,
        "full_segment_after": new_seg_text,
        "reason": str((res_json or {}).get("reason") or ""),
        "candidate_script": candidate if not val_errs else None,
        "validation_errors": val_errs,
        "est_cost_cny": round(float((meta or {}).get("est_cny") or 0.0), 4),
    }


def rewrite_full_script_candidate(
    script: dict[str, Any],
    base_script_rev: int,
    instruction: str,
    source_quotes: dict[str, Any] | None,
    profile: dict[str, Any],
    model: str | None = None,
    chat_fn: Any = None,
) -> dict[str, Any]:
    """Generate a full-script AI rewrite candidate preserving 14-segment 4:6 contract & grounding."""
    if not instruction.strip():
        raise ValueError("请输入全文修改方向")

    settings = load_studio_settings()
    rw_cfg = (settings.get("models") or {}).get("script_full_rewrite") or {}
    use_provider = rw_cfg.get("provider", "atlascloud")
    use_model = model or rw_cfg.get("model", "google/gemini-3.7-flash")
    fb_provider = rw_cfg.get("fallback_provider", "deepseek")
    fb_model = rw_cfg.get("fallback_model", "deepseek-flash")

    def _call(msgs: list[dict[str, Any]]) -> tuple[Any, dict[str, Any]]:
        if chat_fn is not None:
            return chat_fn(msgs, model=use_model, max_tokens=12288)
        return chat_json_provider(
            msgs,
            provider=use_provider,
            model=use_model,
            max_tokens=12288,
            fallback_provider=fb_provider,
            fallback_model=fb_model,
        )

    examples = _load_gold_examples(limit=4)
    ex_text = _format_examples_for_prompt(examples)
    quotes_text = format_source_quotes_text(source_quotes)
    total_cost = 0.0

    st = resolve_script_structure(script, profile)
    tier_spec = st["tier_spec"]
    n_segs = len(script.get("segments") or [])
    s_min, s_max = tier_spec["strict_chars_range"]
    cta_id = st["cta_seg"] or f"seg_{n_segs:02d}"

    prompt = f"""你是工科保研短视频/中长视频口播编辑。请按用户的【修改要求】改写下面这篇 {n_segs} 句（{tier_spec['label']}）口播稿。

【硬性规范（必须 100% 满足）】
1. 必须保留精确 {n_segs} 句（`seg_01` 到 `seg_{n_segs:02d}`），并保留原有的 `paragraphs`、`chapters`（如有）及每句原有的 `visual_type`；
2. 保持平静、克制、高信息密度的学姐口播感，绝不车轱辘重复、不硬套模板，严禁电报碎句、伪口语口头禅、公文套话、直播引流词（保研辅导/后台私信/打公屏）及绝对化违禁词；
3. 全篇有效字数严格控制在 {s_min}–{s_max} 字，**严禁编造或补充【直播原话】与【当前稿件】之外的时间阶段、院校层级、数字或案例**；
4. 同步更新 `title_recommended`、`highlight`、`broll_tags`、`card_spec`（如为信息卡句）与 `guide_text`（`{cta_id}` 保持引导关注）；
5. 严格输出完整纯 JSON（不要额外解释）。

【标杆范文语气参考】
{ex_text}

【直播原话依据】
{quotes_text}

【当前稿件 JSON】
{json.dumps(script, ensure_ascii=False, indent=2)}

【用户修改要求】
{instruction.strip()}
"""
    candidate, meta1 = _call([{"role": "user", "content": prompt}])
    total_cost += float((meta1 or {}).get("est_cny") or 0.0)
    candidate = recompute_script_derived_fields(candidate, profile)

    val_errs = validate_editable_script(candidate, profile, strict_ai_rules=True)
    if val_errs:
        fix_prompt = (
            "你改写的口播稿未通过结构与规范校验，请仅修复以下具体问题并输出完整纯 JSON：\n"
            + "\n".join(f"- {e}" for e in val_errs)
            + "\n\n当前候选 JSON：\n"
            + json.dumps(candidate, ensure_ascii=False, indent=2)
        )
        candidate, meta2 = _call([{"role": "user", "content": fix_prompt}])
        total_cost += float((meta2 or {}).get("est_cny") or 0.0)
        candidate = recompute_script_derived_fields(candidate, profile)
        val_errs = validate_editable_script(candidate, profile, strict_ai_rules=True)

    if val_errs:
        return {
            "ok": False,
            "candidate_id": f"full_{uuid.uuid4().hex[:8]}",
            "mode": "full",
            "base_script_rev": base_script_rev,
            "base_script_hash": compute_script_hash(script),
            "candidate_script": None,
            "changed_seg_ids": [],
            "validation_errors": val_errs,
            "kept_original": True,
            "est_cost_cny": round(total_cost, 4),
        }

    orig_by_id = {s["id"]: str(s.get("text") or "").strip() for s in (script.get("segments") or [])}
    changed_ids = [
        s["id"]
        for s in (candidate.get("segments") or [])
        if orig_by_id.get(s["id"], "") != str(s.get("text") or "").strip()
    ]
    return {
        "ok": True,
        "candidate_id": f"full_{uuid.uuid4().hex[:8]}",
        "mode": "full",
        "base_script_rev": base_script_rev,
        "base_script_hash": compute_script_hash(script),
        "candidate_script": candidate,
        "changed_seg_ids": changed_ids,
        "title_changed": candidate.get("title_recommended") != script.get("title_recommended"),
        "validation_errors": [],
        "kept_original": False,
        "est_cost_cny": round(total_cost, 4),
    }


def save_script_with_rev_guard(
    run_dir: pathlib.Path,
    new_script: dict[str, Any],
    profile: dict[str, Any],
    expected_rev: int | None = None,
    expected_hash: str | None = None,
    change_note: str = "手动编辑",
    allow_locked: bool = False,
) -> dict[str, Any]:
    """Atomically save script.json with optimistic rev/hash concurrency guard and lock protection."""
    state = read_state_readonly(run_dir) or {}
    if state.get("is_archived") or not state.get("review_status"):
        raise PermissionError("历史归档任务为只读保护状态，不允许直接覆盖原稿")
    if state.get("script_locked") and not allow_locked:
        raise PermissionError("文案已锁定进入制作或成片阶段，不能直接覆盖已审定稿")
    if state.get("review_status") in ("producing", "reworking", "approved") and not allow_locked:
        raise PermissionError(f"当前状态（{state.get('review_status')}）不允许修改文案")

    cur_rev = int(state.get("script_rev") or 1)
    script_path = run_dir / "script.json"
    cur_script = json.loads(script_path.read_text(encoding="utf-8")) if script_path.is_file() else None
    cur_hash = compute_script_hash(cur_script) if cur_script else None

    if expected_rev is not None and int(expected_rev) != cur_rev:
        raise RuntimeError(f"CONFLICT: 稿件版本已更新（当前 rev={cur_rev}，提交 rev={expected_rev}），已拦截旧覆盖")
    if expected_hash and cur_hash and expected_hash != cur_hash:
        raise RuntimeError("CONFLICT: 稿件正文已发生新修改，已拦截过期覆盖")

    cleaned = recompute_script_derived_fields(new_script, profile)
    errs = validate_editable_script(cleaned, profile, strict_ai_rules=False)
    if errs:
        raise ValueError("; ".join(errs))

    new_rev = cur_rev + 1
    new_hash = compute_script_hash(cleaned)
    atomic_write_json(script_path, cleaned)

    # Append lightweight revision audit trail
    rev_log_path = run_dir / "script_revisions.json"
    rev_log = json.loads(rev_log_path.read_text(encoding="utf-8")) if rev_log_path.is_file() else {"revisions": []}
    rev_log["revisions"].append({
        "rev": new_rev,
        "script_hash": new_hash,
        "note": change_note,
        "saved_at": utc_now_iso(),
        "title": cleaned.get("title_recommended"),
    })
    rev_log["revisions"] = rev_log["revisions"][-30:]
    atomic_write_json(rev_log_path, rev_log)

    def _mut(st: dict[str, Any]) -> None:
        st["script_rev"] = new_rev
        st["script_hash"] = new_hash
        steps = st.setdefault("steps", {})
        entry = steps.setdefault("script", {"status": "waiting_review", "updated_at": None, "summary": {}, "error": None})
        entry["status"] = "waiting_review"
        entry["updated_at"] = utc_now_iso()
        entry["summary"] = {
            "title": cleaned.get("title_recommended"),
            "spoken_chars": len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z]", cleaned.get("tts_text_full", ""))),
            "script_rev": new_rev,
            "script_hash": new_hash,
        }
        entry["error"] = None

    update_state_atomic(run_dir, _mut)
    return {
        "ok": True,
        "script_rev": new_rev,
        "script_hash": new_hash,
        "script": cleaned,
    }
