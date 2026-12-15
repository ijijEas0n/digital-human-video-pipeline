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

    orig_by_id = {s["id"]: s.get("text", "") for s in (script.get("segments") or [])}
    changed_ids = [
        s["id"]
        for s in (candidate.get("segments") or [])
        if orig_by_id.get(s["id"]) != s.get("text", "")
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
