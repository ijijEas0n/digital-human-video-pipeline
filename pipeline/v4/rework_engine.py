#!/usr/bin/env python3
"""Consolidated Rework Engine: Whitelisted DeepSeek Intent Compiler + Validator + Time-Locked Orchestrator."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import uuid
from typing import Any

from .broll_manager import _render_broll_preview_grid, load_broll_index
from .common import (
    atomic_write_json,
    compute_script_hash,
    load_profile,
    read_state_readonly,
    update_state_atomic,
    utc_now_iso,
)
from .deepseek_client import chat_json
from .script_structure import resolve_script_structure
from .step_audio import run_audio_step
from .step_lipsync import run_lipsync_step
from .step_render import run_render_step
from .step_script_gen import _sanitize_card_spec
from .studio_config import load_studio_settings, normalize_audio_mix, normalize_disclaimer, normalize_subtitle_style
from .version_store import (
    apply_subtitle_overrides,
    ensure_v1_snapshot_if_missing,
    get_version_bundle,
    latest_version_num,
    snapshot_current_to_version,
)

ALLOWED_ACTIONS = {
    "swap_broll",
    "edit_subtitle",
    "edit_subtitle_style",
    "edit_audio_mix",
    "edit_disclaimer",
    "edit_title",
    "edit_info_card",
    "reroll_audio",
    "patch_lipsync",
    "realign_subtitles",
    "delete_segment",
}


class ReworkOverflowError(RuntimeError):
    """Raised when rerolled audio exceeds safe atempo limit and requires user confirmation to recompute downstream."""

    def __init__(self, message: str, overflow_details: list[dict[str, Any]], affected_anchors: list[str], est_extra_cost_cny: float):
        super().__init__(message)
        self.overflow_details = overflow_details
        self.affected_anchors = affected_anchors
        self.est_extra_cost_cny = est_extra_cost_cny


def locate_at_time(
    time_sec: float | None,
    bundle: dict[str, Any],
    profile: dict[str, Any],
) -> dict[str, Any]:
    """Deterministically map a playback timestamp to exact segment, paragraph, subtitle, and B-roll shot.

    NEVER silently falls back to seg_01 when time_sec is missing or invalid!
    """
    if time_sec is None or time_sec < 0:
        return {"valid": False, "error": "无法定位有效时间点，请先点击字幕句子或拖动播放条到具体位置"}

    subs_doc = bundle.get("subtitles_aligned") or {}
    seg_timings = subs_doc.get("seg_timings") or {}
    subtitles = subs_doc.get("subtitles") or []
    voice_meta = bundle.get("voice_meta") or {}
    broll_plan = bundle.get("broll_plan") or {}
    total_dur = float(voice_meta.get("total_duration") or 0.0)
    if total_dur <= 0 and subtitles:
        total_dur = max(float(s.get("end", 0)) for s in subtitles)
    if total_dur <= 0:
        return {"valid": False, "error": "当前版本缺少时间映射数据，无法按时间定位"}
    if time_sec > total_dur + 0.5:
        return {"valid": False, "error": f"时间点 {time_sec:.1f}s 超出视频总时长 {total_dur:.1f}s，请重新选择位置"}

    t = min(float(time_sec), max(0.0, total_dur - 0.01))

    # Locate segment: prefer exact [start, end) interior (later segment wins on touching boundaries)
    ordered_segs = sorted(
        seg_timings.items(),
        key=lambda kv: (float(kv[1].get("start", 0.0)), float(kv[1].get("end", 0.0))),
    )
    seg_id = None
    for idx_s, (sid, tm) in enumerate(ordered_segs):
        s0, s1 = float(tm["start"]), float(tm["end"])
        is_last = idx_s == len(ordered_segs) - 1
        if (s0 <= t < s1) or (is_last and s0 <= t <= s1 + 0.05):
            seg_id = sid
    if seg_id is None:
        # Fallback: tiny start tolerance (-0.02s) for browser seek rounding before trailing grace
        for sid, tm in ordered_segs:
            s0, s1 = float(tm["start"]), float(tm["end"])
            if (s0 - 0.02) <= t < s1:
                seg_id = sid
    if seg_id is None:
        for sid, tm in ordered_segs:
            s0, s1 = float(tm["start"]), float(tm["end"])
            if s0 <= t <= s1 + 0.05:
                seg_id = sid
                break
    if seg_id is None:
        # Check within small gap (<= 0.45s) between adjacent segments only
        nearest = None
        best_dist = 999.0
        for sid, tm in seg_timings.items():
            d = min(abs(t - float(tm["start"])), abs(t - float(tm["end"])))
            if d < best_dist:
                best_dist = d
                nearest = sid
        if nearest and best_dist <= 0.45:
            seg_id = nearest
    if seg_id is None:
        return {"valid": False, "error": f"在 {time_sec:.1f}s 未命中有效口播片段，请点击右侧具体句子后重试"}

    # Locate paragraph 1..N dynamically from script structure
    script_doc = bundle.get("script") or {}
    st_resolved = resolve_script_structure(script_doc, profile)
    para_idx = st_resolved["seg_to_para"].get(seg_id)
    if para_idx is None:
        para_specs = st_resolved["paragraphs"]
        for idx, ps in enumerate(para_specs, start=1):
            if seg_id in ps["seg_ids"]:
                para_idx = idx
                break

    # Locate subtitle index
    sub_idx = None
    sub_text = ""
    for i, s in enumerate(subtitles):
        if float(s["start"]) <= t <= float(s["end"]) + 0.05:
            sub_idx = i
            sub_text = str(s.get("text") or "")
            break
    if sub_idx is None:
        best_i, best_d = None, 999.0
        for i, s in enumerate(subtitles):
            d = min(abs(t - float(s["start"])), abs(t - float(s["end"])))
            if d < best_d:
                best_d, best_i = d, i
        if best_i is not None and best_d <= 0.45:
            sub_idx = best_i
            sub_text = str(subtitles[best_i].get("text") or "")

    # Locate B-roll shot index (includes broll_full and broll_pip)
    shot_idx = None
    shot_detail = None
    details = broll_plan.get("details") or []
    visuals = broll_plan.get("visuals") or []
    for i, vis in enumerate(visuals):
        if float(vis["start"]) <= t <= float(vis["end"]) + 0.05:
            shot_idx = i
            shot_detail = details[i] if i < len(details) else vis
            break

    avatar_segs = set(st_resolved["avatar_segs"])
    info_card_segs = set(st_resolved["info_card_segs"])
    cta_seg = st_resolved["cta_seg"]
    is_info_card = seg_id in info_card_segs
    is_avatar = (seg_id in avatar_segs or seg_id == cta_seg) and not is_info_card and (shot_idx is None or (shot_detail or {}).get("visual_type") == "broll_pip")
    seg_obj = next((s for s in (script_doc.get("segments") or []) if s.get("id") == seg_id), {})

    quick_actions: list[str]
    if is_info_card:
        quick_actions = ["edit_info_card", "reroll_audio", "edit_subtitle"]
    elif seg_id in avatar_segs and shot_idx is not None:
        quick_actions = ["swap_broll", "patch_lipsync", "reroll_audio", "edit_subtitle"]
    elif is_avatar and seg_id in avatar_segs:
        quick_actions = ["reroll_audio", "edit_subtitle", "patch_lipsync"]
    elif is_avatar:
        quick_actions = ["reroll_audio", "edit_subtitle"]
    else:
        quick_actions = ["swap_broll", "reroll_audio", "edit_subtitle"]
    if seg_id != cta_seg and len(script_doc.get("segments") or []) > 3:
        quick_actions.append("delete_segment")

    return {
        "valid": True,
        "time_sec": round(t, 2),
        "seg_id": seg_id,
        "seg_text": str(seg_obj.get("text") or ""),
        "para_idx": para_idx,
        "chapter_id": st_resolved["seg_to_chapter"].get(seg_id),
        "sub_idx": sub_idx,
        "sub_text": sub_text,
        "shot_idx": shot_idx,
        "shot_detail": shot_detail,
        "is_avatar": is_avatar,
        "is_info_card": is_info_card,
        "card_spec": seg_obj.get("card_spec") if is_info_card else None,
        "is_lipsync_anchor": seg_id in avatar_segs,
        "applicable_quick_actions": quick_actions,
    }


def search_broll_candidates(
    query_tags: list[str],
    profile: dict[str, Any],
    exclude_asset_ids: set[str] | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Find real preferred B-roll assets matching tags; returns [] if none match (never picks random junk)."""
    items = load_broll_index(profile)
    excl = exclude_asset_ids or set()
    tokens = [t.strip().lower() for t in query_tags if t and t.strip()]
    scored: list[tuple[int, dict[str, Any]]] = []
    for x in items:
        if x.get("type") not in ("video", "photo") or not x.get("prefer", False):
            continue
        if x.get("id") in excl:
            continue
        if not pathlib.Path(x.get("file", "")).is_file():
            continue
        hay = f"{' '.join(x.get('tags') or [])} {x.get('description','')} {x.get('school','')}".lower()
        score = 0
        for tok in tokens:
            if tok in hay:
                score += 3
            else:
                # 2-char Chinese substring match for phrases like "北京高校校园" -> "校园"/"高校"/"北京"
                for sub in re.findall(r"[\u4e00-\u9fff]{2}|[a-z0-9]{2,}", tok):
                    if sub in hay:
                        score += 1
        if not tokens or score > 0:
            scored.append((score + (1 if x["type"] == "video" else 0), x))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [x for _, x in scored[:limit]]


def _clamp_speed_tier(raw_speed: Any, settings: dict[str, Any]) -> tuple[str, float, str | None]:
    """Enforce Phase 0C catch #1: strictly map speed to allowed tier enum, NEVER raw floats like 0.9."""
    tiers = settings.get("speed_tiers") or {"slow": 1.04, "normal": 1.09, "fast": 1.13}
    if raw_speed is None or raw_speed == "":
        return "normal", float(tiers["normal"]), None
    if isinstance(raw_speed, str):
        key = raw_speed.strip().lower()
        if key in ("slow", "偏慢", "慢一点", "慢"):
            return "slow", float(tiers["slow"]), None
        if key in ("fast", "偏快", "快一点", "快"):
            return "fast", float(tiers["fast"]), None
        if key in ("normal", "标准", "正常"):
            return "normal", float(tiers["normal"]), None
    try:
        v = float(raw_speed)
        if v < 1.065:
            return "slow", float(tiers["slow"]), f"语速参数 {v} 已限制到安全档位「偏慢 ({tiers['slow']})」"
        if v > 1.11:
            return "fast", float(tiers["fast"]), f"语速参数 {v} 已限制到安全档位「偏快 ({tiers['fast']})」"
        return "normal", float(tiers["normal"]), f"语速参数 {v} 已限制到安全档位「标准 ({tiers['normal']})」"
    except Exception:
        return "normal", float(tiers["normal"]), "语速参数无效，已回退为标准语速"


VALID_TEXT_EDIT_SCOPES = ("subtitle_only", "subtitle_audio", "subtitle_audio_lipsync")


def _estimate_anchor_lipsync_cost_cny(profile: dict[str, Any], seg_dur_sec: float = 6.0) -> float:
    prov = str(profile.get("lipsync_provider") or "wavespeed").strip().lower()
    st_cfg = profile.get("structure") or {}
    fps = float(st_cfg.get("fps", 25))
    pad_frames = float(st_cfg.get("pad_frames", 8))
    padded_sec = float(seg_dur_sec) + (2.0 * pad_frames / max(1.0, fps))
    if prov == "wavespeed":
        ws = profile.get("wavespeed") or {}
        pps = float(ws.get("price_per_sec_usd", 0.01))
        rate = float(ws.get("usd_to_cny", 7.25))
        return round(max(3.0, math.ceil(padded_sec)) * pps * rate, 2)
    return round(max(0.18, padded_sec * 0.032), 2)


def _sub_indices_for_segment(
    seg_id: str,
    subs: list[dict[str, Any]],
    seg_timings: dict[str, Any],
) -> list[int]:
    """Return all subtitle card indices belonging to seg_id (by explicit seg_id or time overlap)."""
    by_tag = [i for i, s in enumerate(subs) if str(s.get("seg_id") or "") == seg_id]
    if by_tag:
        return by_tag
    tm = seg_timings.get(seg_id)
    if not isinstance(tm, dict):
        return []
    s0, s1 = float(tm.get("start", 0.0)), float(tm.get("end", 0.0))
    matched: list[int] = []
    for i, s in enumerate(subs):
        mid = 0.5 * (float(s.get("start", 0.0)) + float(s.get("end", 0.0)))
        if (s0 - 0.05) <= mid <= (s1 + 0.05):
            matched.append(i)
    return matched


def _compute_spanning_sub_overrides(
    seg_sub_indices: list[int],
    subs: list[dict[str, Any]],
    find_text: str,
    replace_text: str,
) -> list[dict[str, Any]] | None:
    """Handle find_text split across 2+ adjacent short subtitle cards within the same segment."""
    if not seg_sub_indices or not find_text:
        return None
    texts = [str(subs[i].get("text") or "") for i in seg_sub_indices]
    joined = "".join(texts)
    pos = joined.find(find_text)
    if pos < 0:
        return None
    end_pos = pos + len(find_text)
    overrides: list[dict[str, Any]] = []
    cursor = 0
    inserted = False
    for local_i, sub_i in enumerate(seg_sub_indices):
        t = texts[local_i]
        c0, c1 = cursor, cursor + len(t)
        cursor = c1
        if c1 <= pos or c0 >= end_pos:
            continue
        ov_start = max(0, pos - c0)
        ov_end = min(len(t), end_pos - c0)
        if not inserted:
            new_t = t[:ov_start] + replace_text + t[ov_end:]
            inserted = True
        else:
            new_t = t[:ov_start] + t[ov_end:]
        overrides.append({
            "sub_idx": sub_i,
            "old_text": t,
            "new_text": new_t,
        })
    return overrides or None


def _locate_for_item(
    raw_item: dict[str, Any],
    t_sec: float | None,
    bundle: dict[str, Any],
    profile: dict[str, Any],
) -> dict[str, Any]:
    """Resolve localization preferring explicit @seg_id when supplied by user/UI."""
    params = raw_item.get("params") or {}
    explicit_seg = str(raw_item.get("seg_id") or params.get("seg_id") or "").strip()
    if explicit_seg:
        seg_timings = (bundle.get("subtitles_aligned") or {}).get("seg_timings") or {}
        tm = seg_timings.get(explicit_seg)
        if isinstance(tm, dict):
            s0, s1 = float(tm.get("start", 0.0)), float(tm.get("end", 0.0))
            probe_t = s0 + min(0.04, max(0.0, (s1 - s0) * 0.25))
            return locate_at_time(probe_t, bundle, profile)
    return locate_at_time(t_sec, bundle, profile)


def validate_and_normalize_rework_item(
    raw_item: dict[str, Any],
    bundle: dict[str, Any],
    profile: dict[str, Any],
    settings: dict[str, Any],
) -> dict[str, Any]:
    """Deterministic backend validator enforcing whitelist, time locator, speed enum, find_text, and real B-roll assets."""
    item_id = str(raw_item.get("id") or f"rw_{uuid.uuid4().hex[:8]}")
    kind = str(raw_item.get("kind") or "executable")

    if kind == "unsupported":
        return {
            "id": item_id,
            "kind": "unsupported",
            "time_sec": raw_item.get("time_sec"),
            "label": str(raw_item.get("label") or raw_item.get("request") or "不支持的修改"),
            "reason": str(raw_item.get("reason") or "当前流水线暂不支持这项修改"),
            "alternatives": list(raw_item.get("alternatives") or [])[:2],
            "status": "unsupported",
        }

    if kind == "need_clarification":
        return {
            "id": item_id,
            "kind": "need_clarification",
            "time_sec": raw_item.get("time_sec"),
            "label": str(raw_item.get("label") or "需要进一步明确修改项"),
            "question": str(raw_item.get("question") or "请问这里具体想调整哪一项？"),
            "options": list(raw_item.get("options") or ["画面不搭", "声音不对", "字幕错字"])[:3],
            "status": "need_clarification",
        }

    action = str(raw_item.get("action") or "")
    if action not in ALLOWED_ACTIONS:
        return {
            "id": item_id,
            "kind": "unsupported",
            "time_sec": raw_item.get("time_sec"),
            "label": str(raw_item.get("label") or action or "未知操作"),
            "reason": f"动作 `{action}` 不在允许的白名单内，已拦截",
            "alternatives": [],
            "status": "unsupported",
        }

    params = dict(raw_item.get("params") or {})
    t_sec = raw_item.get("time_sec")

    # edit_disclaimer does NOT depend on playback timestamp
    if action == "edit_disclaimer":
        norm = normalize_disclaimer(params, fallback=settings.get("disclaimer"))
        label = "隐藏底部声明小字" if not norm["enabled"] else f"改底部声明 → {' / '.join(norm['lines']) or '空'}"
        return {
            "id": item_id,
            "kind": "executable",
            "action": "edit_disclaimer",
            "time_sec": 0.0,
            "label": label,
            "params": norm,
            "scope_desc": "仅重渲染画面底部声明（不重配音、不重做口型）",
            "est_cost_cny": 0.0,
            "warnings": [],
        }

    # edit_audio_mix does NOT depend on playback timestamp
    if action == "edit_audio_mix":
        norm = normalize_audio_mix(params, fallback=settings.get("audio_mix"))
        v_str = f"{norm['voice_gain_db']:+.1f}dB"
        b_str = "静音" if norm["bgm_muted"] else f"{norm['bgm_gain_db']:.1f}dB"
        return {
            "id": item_id,
            "kind": "executable",
            "action": "edit_audio_mix",
            "time_sec": 0.0,
            "label": f"调混音音量 → 人声 {v_str} · BGM {b_str}",
            "params": norm,
            "scope_desc": "仅按新音量重新混音封装（不重配音、不重做口型）",
            "est_cost_cny": 0.0,
            "warnings": [],
        }

    # edit_subtitle_style does NOT depend on playback timestamp
    if action == "edit_subtitle_style":
        norm = normalize_subtitle_style(params, fallback=settings.get("subtitle_style"))
        font_labels = {"songti_bold": "宋体粗", "songti_regular": "宋体", "bold": "黑体粗"}
        fl = font_labels.get(norm["font"], norm["font"])
        return {
            "id": item_id,
            "kind": "executable",
            "action": "edit_subtitle_style",
            "time_sec": 0.0,
            "label": f"调字幕样式 → {fl} · {norm['font_size']}px · 纵坐标 {norm['center_y']}",
            "params": norm,
            "scope_desc": "仅重渲染画面字幕样式与位置（不重配音、不重做口型）",
            "est_cost_cny": 0.0,
            "warnings": [],
        }

    # edit_title does NOT depend on playback timestamp
    if action == "edit_title":
        l1 = str(params.get("line1") or "").strip()
        l2 = str(params.get("line2") or "").strip()
        cur_t = ((bundle.get("script") or {}).get("title_recommended") or {})
        if not l1 and not l2:
            return {
                "id": item_id,
                "kind": "need_clarification",
                "time_sec": t_sec,
                "label": "修改封面/顶部标题",
                "question": "请填写想改成的新主标题或副标题",
                "options": ["改主标题", "改副标题"],
                "status": "need_clarification",
            }
        final_l1 = l1 or str(cur_t.get("line1") or "")
        final_l2 = l2 or str(cur_t.get("line2") or "")
        if len(final_l1) > 14 or len(final_l2) > 16:
            return {
                "id": item_id,
                "kind": "need_clarification",
                "time_sec": t_sec,
                "label": "标题过长",
                "question": f"标题字数偏长（主标 {len(final_l1)} 字 / 副标 {len(final_l2)} 字），请精简到 14 字内避免遮挡画面",
                "options": ["缩短标题"],
                "status": "need_clarification",
            }
        return {
            "id": item_id,
            "kind": "executable",
            "action": "edit_title",
            "time_sec": 0.0,
            "label": f"改标题 → {final_l1} / {final_l2}",
            "params": {"line1": final_l1, "line2": final_l2},
            "scope_desc": "仅重渲染画面标题（不重配音、不重做口型）",
            "est_cost_cny": 0.0,
            "warnings": [],
        }

    if action == "realign_subtitles":
        return {
            "id": item_id,
            "kind": "executable",
            "action": "realign_subtitles",
            "time_sec": t_sec,
            "label": "全片重新离线对齐字幕",
            "params": {},
            "scope_desc": "重跑离线字幕对齐并重合成（不重配音）",
            "est_cost_cny": 0.0,
            "warnings": [],
        }

    # All other actions require valid timestamp or explicit @seg_id localization (NEVER fallback to seg_01!)
    loc = _locate_for_item(raw_item, t_sec, bundle, profile)
    if not loc["valid"]:
        return {
            "id": item_id,
            "kind": "need_clarification",
            "time_sec": t_sec,
            "label": str(raw_item.get("label") or "定位失败"),
            "question": loc["error"],
            "options": ["点击右侧具体句子后重试"],
            "status": "need_clarification",
        }

    if action == "swap_broll":
        shot_idx = params.get("shot_idx")
        if shot_idx is None:
            shot_idx = loc["shot_idx"]
        if shot_idx is None:
            return {
                "id": item_id,
                "kind": "unsupported",
                "time_sec": loc["time_sec"],
                "label": f"{loc['time_sec']:.0f}s 换画面",
                "reason": "当前时间点为主播露脸出镜段，没有可替换的空镜素材",
                "alternatives": [
                    {"label": "切换到旁边空镜段再换画面", "action_hint": "seek_broll"},
                    {"label": "重做本段人物口型", "action": "patch_lipsync", "time_sec": loc["time_sec"]},
                ],
                "status": "unsupported",
            }
        details = (bundle.get("broll_plan") or {}).get("details") or []
        if not (0 <= int(shot_idx) < len(details)):
            raise ValueError(f"shot_idx 越界: {shot_idx}")
        cur_asset_id = details[int(shot_idx)].get("asset_id")
        asset_id = params.get("asset_id")
        query_tags = params.get("query_tags") or []
        if isinstance(query_tags, str):
            query_tags = [query_tags]

        all_items = load_broll_index(profile)
        chosen = None
        if asset_id:
            chosen = next((x for x in all_items if x.get("id") == asset_id and pathlib.Path(x.get("file", "")).is_file()), None)
            if not chosen:
                return {
                    "id": item_id,
                    "kind": "need_clarification",
                    "time_sec": loc["time_sec"],
                    "label": f"素材不存在: {asset_id}",
                    "question": "所选素材已不在本地素材库中，请重新选择",
                    "options": ["重新自动匹配校园/实验室实拍"],
                    "status": "need_clarification",
                }
        else:
            cands = search_broll_candidates(query_tags, profile, exclude_asset_ids={cur_asset_id} if cur_asset_id else set())
            if not cands:
                return {
                    "id": item_id,
                    "kind": "need_clarification",
                    "time_sec": loc["time_sec"],
                    "label": f"未找到匹配的素材（{'/'.join(query_tags) or '自动匹配'}）",
                    "question": "素材库暂无直接匹配该描述的画面，是否放宽关键词或先上传新素材？",
                    "options": ["换成校园/教学楼实拍", "换成实验室/科研画面"],
                    "status": "need_clarification",
                }
            chosen = cands[0]

        return {
            "id": item_id,
            "kind": "executable",
            "action": "swap_broll",
            "time_sec": loc["time_sec"],
            "seg_id": loc["seg_id"],
            "label": f"换画面 → {chosen.get('description') or chosen['id']}",
            "params": {
                "shot_idx": int(shot_idx),
                "asset_id": chosen["id"],
                "asset_desc": chosen.get("description") or chosen["id"],
                "query_tags": query_tags,
            },
            "scope_desc": f"仅替换第 {int(shot_idx) + 1} 个画面并重合成（保留其他片段）",
            "est_cost_cny": 0.0,
            "warnings": [],
        }

    script_doc = bundle.get("script") or {}
    st_resolved = resolve_script_structure(script_doc, profile)

    if action == "edit_subtitle":
        subs_doc = bundle.get("subtitles_aligned") or {}
        subs = subs_doc.get("subtitles") or []
        seg_timings = subs_doc.get("seg_timings") or {}
        explicit_seg_locked = bool(str(raw_item.get("seg_id") or params.get("seg_id") or "").strip())

        target_seg_id = str(loc["seg_id"])
        target_para_idx = loc["para_idx"]
        target_seg_text = str(loc.get("seg_text") or "")
        sub_idx = params.get("sub_idx")
        if sub_idx is None:
            sub_idx = loc["sub_idx"]

        find_text = str(params.get("find_text") or "").strip()
        replace_text = str(params.get("replace_text") or "").strip()
        new_text = str(params.get("new_text") or "").strip()
        new_seg_text_param = str(params.get("new_seg_text") or "").strip()

        sub_overrides: list[dict[str, Any]] = []
        matched_sub_idx: int | None = int(sub_idx) if (sub_idx is not None and 0 <= int(sub_idx) < len(subs)) else None
        orig_text = str(subs[matched_sub_idx].get("text") or "") if matched_sub_idx is not None else ""
        final_seg_text = new_seg_text_param or target_seg_text

        if find_text:
            # 1) Exact hit in current subtitle card
            if matched_sub_idx is not None and find_text in orig_text:
                new_text = orig_text.replace(find_text, replace_text, 1)
                sub_overrides = [{"sub_idx": matched_sub_idx, "old_text": orig_text, "new_text": new_text}]
                if find_text in target_seg_text:
                    final_seg_text = target_seg_text.replace(find_text, replace_text, 1)
            else:
                # 2) Search ALL subtitle cards within the SAME sentence (seg_id)
                seg_sub_idxs = _sub_indices_for_segment(target_seg_id, subs, seg_timings)
                found_in_seg_card = None
                for si in seg_sub_idxs:
                    if find_text in str(subs[si].get("text") or ""):
                        found_in_seg_card = si
                        break

                if found_in_seg_card is not None:
                    matched_sub_idx = found_in_seg_card
                    orig_text = str(subs[matched_sub_idx].get("text") or "")
                    new_text = orig_text.replace(find_text, replace_text, 1)
                    sub_overrides = [{"sub_idx": matched_sub_idx, "old_text": orig_text, "new_text": new_text}]
                    if find_text in target_seg_text:
                        final_seg_text = target_seg_text.replace(find_text, replace_text, 1)
                else:
                    # 3) Check if find_text spans across adjacent short cards in the SAME sentence
                    span_ovs = _compute_spanning_sub_overrides(seg_sub_idxs, subs, find_text, replace_text)
                    if span_ovs:
                        matched_sub_idx = int(span_ovs[0]["sub_idx"])
                        orig_text = find_text
                        new_text = replace_text
                        sub_overrides = span_ovs
                        if find_text in target_seg_text:
                            final_seg_text = target_seg_text.replace(find_text, replace_text, 1)
                    elif find_text in target_seg_text:
                        # Text exists in script sentence (minor punctuation/ASR diff in subtitle cards)
                        final_seg_text = target_seg_text.replace(find_text, replace_text, 1)
                        if matched_sub_idx is None and seg_sub_idxs:
                            matched_sub_idx = seg_sub_idxs[0]
                        orig_text = find_text
                        new_text = replace_text
                        if matched_sub_idx is not None:
                            sub_overrides = [{
                                "sub_idx": matched_sub_idx,
                                "old_text": str(subs[matched_sub_idx].get("text") or ""),
                                "new_text": str(subs[matched_sub_idx].get("text") or "").replace(find_text, replace_text, 1),
                            }]
                    elif not explicit_seg_locked:
                        # 4) Unique full-script fallback when user didn't @-lock a specific sentence
                        script_segs = script_doc.get("segments") or []
                        hits = [s for s in script_segs if find_text in str(s.get("text") or "")]
                        if len(hits) == 1:
                            hit_sid = str(hits[0]["id"])
                            tm_hit = seg_timings.get(hit_sid)
                            if isinstance(tm_hit, dict):
                                loc_hit = locate_at_time(
                                    float(tm_hit["start"]) + min(0.04, max(0.0, (float(tm_hit["end"]) - float(tm_hit["start"])) * 0.25)),
                                    bundle,
                                    profile,
                                )
                                if loc_hit.get("valid"):
                                    loc = loc_hit
                                    target_seg_id = str(loc["seg_id"])
                                    target_para_idx = loc["para_idx"]
                                    target_seg_text = str(loc.get("seg_text") or "")
                                    final_seg_text = target_seg_text.replace(find_text, replace_text, 1)
                                    seg_sub_idxs = _sub_indices_for_segment(target_seg_id, subs, seg_timings)
                                    hit_card = next((si for si in seg_sub_idxs if find_text in str(subs[si].get("text") or "")), None)
                                    if hit_card is not None:
                                        matched_sub_idx = hit_card
                                        orig_text = str(subs[hit_card].get("text") or "")
                                        new_text = orig_text.replace(find_text, replace_text, 1)
                                        sub_overrides = [{"sub_idx": hit_card, "old_text": orig_text, "new_text": new_text}]
                                    else:
                                        span_ovs = _compute_spanning_sub_overrides(seg_sub_idxs, subs, find_text, replace_text)
                                        if span_ovs:
                                            matched_sub_idx = int(span_ovs[0]["sub_idx"])
                                            orig_text = find_text
                                            new_text = replace_text
                                            sub_overrides = span_ovs
                        if not sub_overrides and final_seg_text == target_seg_text:
                            return {
                                "id": item_id,
                                "kind": "need_clarification",
                                "time_sec": loc["time_sec"],
                                "seg_id": target_seg_id,
                                "label": f"未在当前句子找到「{find_text}」",
                                "question": f"当前句为「{target_seg_text or orig_text}」，未包含「{find_text}」，可用 @ 选定具体句子后再改",
                                "options": ["直接编辑整句字幕"],
                                "status": "need_clarification",
                            }
                    else:
                        return {
                            "id": item_id,
                            "kind": "need_clarification",
                            "time_sec": loc["time_sec"],
                            "seg_id": target_seg_id,
                            "label": f"未在所选句子找到「{find_text}」",
                            "question": f"所选句为「{target_seg_text or orig_text}」，未包含「{find_text}」，请确认想改哪几个字",
                            "options": ["直接编辑整句字幕"],
                            "status": "need_clarification",
                        }
        else:
            if matched_sub_idx is None:
                return {
                    "id": item_id,
                    "kind": "need_clarification",
                    "time_sec": loc["time_sec"],
                    "label": "未命中字幕条",
                    "question": "当前位置没有对应字幕，请点击或 @ 选定具体句子后再改",
                    "options": ["重选句子"],
                    "status": "need_clarification",
                }
            if not new_text and not new_seg_text_param:
                return {
                    "id": item_id,
                    "kind": "need_clarification",
                    "time_sec": loc["time_sec"],
                    "label": "字幕未填写新文字",
                    "question": f"当前字幕为「{orig_text}」，请填写修正后的文字",
                    "options": ["填入正确字幕"],
                    "status": "need_clarification",
                }
            if new_text and new_text == orig_text and (not new_seg_text_param or new_seg_text_param == target_seg_text):
                return {
                    "id": item_id,
                    "kind": "need_clarification",
                    "time_sec": loc["time_sec"],
                    "label": "文字未发生变化",
                    "question": f"当前文字为「{orig_text}」，请填写修改后的文字",
                    "options": ["填入正确字幕"],
                    "status": "need_clarification",
                }
            if new_text:
                sub_overrides = [{"sub_idx": matched_sub_idx, "seg_id": target_seg_id, "old_text": orig_text, "new_text": new_text}]
                if not new_seg_text_param:
                    if orig_text and orig_text in target_seg_text:
                        final_seg_text = target_seg_text.replace(orig_text, new_text, 1)
                    else:
                        # Punctuation-insensitive span matching so multi-card segments are NEVER truncated!
                        _PUNC = set(" ，。！？!?；;、：:,.…—-\"'「」『』（）()")
                        norm_chars: list[str] = []
                        orig_positions: list[int] = []
                        for pos_i, ch in enumerate(target_seg_text):
                            if ch not in _PUNC:
                                norm_chars.append(ch)
                                orig_positions.append(pos_i)
                        norm_seg = "".join(norm_chars)
                        norm_orig = "".join(ch for ch in (orig_text or "") if ch not in _PUNC)
                        idx_norm = norm_seg.find(norm_orig) if norm_orig else -1
                        raw_sc_peek = str(params.get("edit_scope") or "").strip()
                        if idx_norm >= 0 and norm_orig:
                            s_pos = orig_positions[idx_norm]
                            e_pos = orig_positions[idx_norm + len(norm_orig) - 1] + 1
                            final_seg_text = target_seg_text[:s_pos] + new_text + target_seg_text[e_pos:]
                        elif raw_sc_peek in ("subtitle_audio", "subtitle_audio_lipsync") and len(_sub_indices_for_segment(target_seg_id, subs, seg_timings)) > 1:
                            return {
                                "id": item_id,
                                "kind": "need_clarification",
                                "time_sec": loc["time_sec"],
                                "seg_id": target_seg_id,
                                "label": "原句较长，请点选具体要改的词",
                                "question": f"本句分为多条字幕，直接替换单屏文字会误删后半句，请在右侧点选具体字词（@引用）或填写完整新句子",
                                "options": ["点选具体词修改"],
                                "status": "need_clarification",
                            }
                        else:
                            final_seg_text = target_seg_text or new_text

        raw_scope = params.get("edit_scope")
        edit_scope = str(raw_scope).strip() if raw_scope else None
        if edit_scope and edit_scope not in VALID_TEXT_EDIT_SCOPES:
            edit_scope = None
        scope_required = bool(params.get("scope_required"))

        avatar_segs = set(st_resolved["avatar_segs"])
        is_lipsync_anchor = target_seg_id in avatar_segs
        tm_cur = seg_timings.get(target_seg_id) or {}
        seg_dur_sec = max(3.0, float(tm_cur.get("end", 6.0)) - float(tm_cur.get("start", 0.0)))
        lipsync_unit_cost = _estimate_anchor_lipsync_cost_cny(profile, seg_dur_sec=seg_dur_sec)

        warns: list[str] = []
        if edit_scope == "subtitle_audio_lipsync" and not is_lipsync_anchor:
            # Non-avatar segment does not need lipsync; safely downgrade to subtitle_audio
            edit_scope = "subtitle_audio"
            warns.append("该句为非出镜画面，无需重做口型，已自动按「改字+重配音」处理")

        scope_missing = bool(scope_required and not edit_scope)
        effective_scope = edit_scope or ("subtitle_only" if not scope_required else None)

        if scope_missing:
            est_cost = 0.0
            scope_desc = "请必选改动类型：仅改字幕 / 改字+重配音 / 改字+重配音+改口型"
        elif effective_scope == "subtitle_audio_lipsync":
            est_cost = round(0.03 + lipsync_unit_cost, 2)
            scope_desc = f"改文稿 + 重配第 {target_para_idx} 段声音并重对齐 + 重做本句露脸口型"
        elif effective_scope == "subtitle_audio":
            est_cost = 0.03
            scope_desc = f"改文稿 + 仅重配第 {target_para_idx} 段声音并重对齐字幕（不重做口型）"
            if is_lipsync_anchor:
                warns.append("本句为主播正脸出镜，仅重配音不重做口型可能出现嘴型与新词轻微不同步，如变动较大建议改选「改字+重配音+改口型」")
        else:
            est_cost = 0.0
            scope_desc = "仅修正画面显示字幕（不重配音、不重做口型）"
            len_diff = abs(len(new_text) - len(orig_text))
            if len_diff > 4:
                warns.append("改动字数较多，若语音读法不同建议切换为「改字+重配音」")

        if find_text and not replace_text and not final_seg_text.strip(" ，。！？!?；;、"):
            return {
                "id": item_id,
                "kind": "need_clarification",
                "time_sec": loc["time_sec"],
                "seg_id": target_seg_id,
                "label": "不支持通过改字把整句删空",
                "question": "当前选中了整句话的全部文字；成片内改字仅支持删减句内部分字词，如需把整句从时间轴彻底裁掉请先确认",
                "options": ["改选句内部分字词"],
                "status": "need_clarification",
            }

        label_text = (
            f"删文字：「{find_text}」"
            if (find_text and not replace_text)
            else f"改文字：「{find_text}」→「{replace_text}」"
            if find_text
            else f"改文字 → {(new_text or final_seg_text)[:22]}"
        )

        return {
            "id": item_id,
            "kind": "executable",
            "action": "edit_subtitle",
            "time_sec": float(subs[matched_sub_idx]["start"]) if matched_sub_idx is not None else loc["time_sec"],
            "seg_id": target_seg_id,
            "scope_missing": scope_missing,
            "label": label_text,
            "params": {
                "sub_idx": matched_sub_idx,
                "sub_overrides": sub_overrides,
                "seg_id": target_seg_id,
                "para_idx": target_para_idx,
                "old_text": orig_text,
                "new_text": new_text if (find_text and not replace_text) else (new_text or final_seg_text),
                "old_seg_text": target_seg_text,
                "new_seg_text": final_seg_text,
                "find_text": find_text or None,
                "replace_text": replace_text if find_text else None,
                "edit_scope": effective_scope,
                "scope_required": scope_required,
                "is_avatar": is_lipsync_anchor,
                "lipsync_est_cost_cny": lipsync_unit_cost,
            },
            "scope_desc": scope_desc,
            "est_cost_cny": est_cost,
            "warnings": warns,
        }

    if action == "edit_info_card":
        target_seg = str(params.get("seg_id") or loc["seg_id"])
        if target_seg not in set(st_resolved["info_card_segs"]):
            return {
                "id": item_id,
                "kind": "unsupported",
                "time_sec": loc["time_sec"],
                "label": f"{loc['time_sec']:.0f}s 修改信息卡",
                "reason": "当前时间点不是信息卡画面，无法编辑卡片内容",
                "alternatives": [
                    {"label": "替换当前空镜画面", "action": "swap_broll", "time_sec": loc["time_sec"]},
                    {"label": "修改当前字幕文字", "action": "edit_subtitle", "time_sec": loc["time_sec"]},
                ],
                "status": "unsupported",
            }
        raw_spec = params.get("card_spec") if isinstance(params.get("card_spec"), dict) else params
        clean_spec = _sanitize_card_spec(raw_spec, fallback_text=loc.get("seg_text", ""))
        return {
            "id": item_id,
            "kind": "executable",
            "action": "edit_info_card",
            "time_sec": loc["time_sec"],
            "seg_id": target_seg,
            "label": f"改信息卡 → {clean_spec.get('heading') or clean_spec['template']}",
            "params": {"seg_id": target_seg, "card_spec": clean_spec},
            "scope_desc": "仅重渲本段信息卡画面（命中缓存秒级出新片，不重配音、不重做口型）",
            "est_cost_cny": 0.0,
            "warnings": [],
        }

    if action == "reroll_audio":
        n_paras = max(1, len(st_resolved["paragraphs"]))
        para_idx = params.get("para_idx") or loc["para_idx"]
        if para_idx is None or not (1 <= int(para_idx) <= n_paras):
            return {
                "id": item_id,
                "kind": "need_clarification",
                "time_sec": loc["time_sec"],
                "label": "无法定位配音段落",
                "question": "请点击右侧具体句子后再标记配音问题",
                "options": ["重选句子"],
                "status": "need_clarification",
            }
        para_idx = int(para_idx)
        tier_name, speed_val, clamp_warn = _clamp_speed_tier(params.get("speed_tier") or params.get("speed"), settings)
        pron_overrides = params.get("pron_overrides") or {}
        if not isinstance(pron_overrides, dict):
            pron_overrides = {}
        para_anchors = list(st_resolved["para_to_anchors"].get(para_idx) or [])
        anchor_seg = para_anchors[0] if para_anchors else None
        warns = [clamp_warn] if clamp_warn else []
        tier_zh = {"slow": "偏慢", "normal": "标准", "fast": "偏快"}.get(tier_name, "标准")
        seg_timings_ra = (bundle.get("subtitles_aligned") or {}).get("seg_timings") or {}
        anchor_ls_sum = sum(
            _estimate_anchor_lipsync_cost_cny(
                profile,
                seg_dur_sec=max(
                    3.0,
                    float((seg_timings_ra.get(asid) or {}).get("end", 6.0))
                    - float((seg_timings_ra.get(asid) or {}).get("start", 0.0)),
                ),
            )
            for asid in para_anchors
        )
        est_c = round(0.03 + anchor_ls_sum, 2)
        scope_d = (
            f"仅重配第 {para_idx} 段并重做本段 {len(para_anchors)} 个露脸锚点（其余段锁位保留）"
            if para_anchors
            else f"仅重配第 {para_idx} 段（本段无露脸，无需重做口型，其余段锁位保留）"
        )
        return {
            "id": item_id,
            "kind": "executable",
            "action": "reroll_audio",
            "time_sec": loc["time_sec"],
            "seg_id": loc["seg_id"],
            "label": f"重配第 {para_idx} 段配音（语速：{tier_zh}）",
            "params": {
                "para_idx": para_idx,
                "speed_tier": tier_name,
                "speed": speed_val,
                "pron_overrides": pron_overrides,
                "anchor_seg": anchor_seg,
                "anchor_segs": para_anchors,
            },
            "scope_desc": scope_d,
            "est_cost_cny": est_c,
            "warnings": warns,
        }

    if action == "patch_lipsync":
        avatar_segs = set(st_resolved["avatar_segs"])
        target_seg = params.get("seg_id") or loc["seg_id"]
        if target_seg not in avatar_segs:
            return {
                "id": item_id,
                "kind": "unsupported",
                "time_sec": loc["time_sec"],
                "label": f"{loc['time_sec']:.0f}s 补做口型",
                "reason": "当前时间点不是主播露脸出镜段，无需也不能补做人物口型",
                "alternatives": [
                    {"label": "替换当前空镜画面", "action": "swap_broll", "time_sec": loc["time_sec"]},
                    {"label": "重配本段声音", "action": "reroll_audio", "time_sec": loc["time_sec"]},
                ],
                "status": "unsupported",
            }
        seg_timings_pl = (bundle.get("subtitles_aligned") or {}).get("seg_timings") or {}
        tm_pl = seg_timings_pl.get(target_seg) or {}
        pl_dur = max(3.0, float(tm_pl.get("end", 6.0)) - float(tm_pl.get("start", 0.0)))
        pl_cost = _estimate_anchor_lipsync_cost_cny(profile, seg_dur_sec=pl_dur)
        return {
            "id": item_id,
            "kind": "executable",
            "action": "patch_lipsync",
            "time_sec": loc["time_sec"],
            "seg_id": target_seg,
            "label": f"重做露脸口型（{loc['time_sec']:.0f}s）",
            "params": {"seg_id": target_seg},
            "scope_desc": "仅重做本段人物露脸口型（保留其他片段与配音）",
            "est_cost_cny": pl_cost,
            "warnings": [],
        }

    if action == "delete_segment":
        target_seg = str(params.get("seg_id") or loc["seg_id"])
        cta_seg = st_resolved["cta_seg"]
        all_segs = list(script_doc.get("segments") or [])
        if target_seg == cta_seg:
            return {
                "id": item_id,
                "kind": "unsupported",
                "time_sec": loc["time_sec"],
                "seg_id": target_seg,
                "label": "删除结尾关注页",
                "reason": "片尾关注引导句用于承接结尾头像页，不支持直接整句删除；如需调整可修改该句文字",
                "alternatives": [
                    {"label": "修改该句文字", "action": "edit_subtitle", "time_sec": loc["time_sec"]},
                ],
                "status": "unsupported",
            }
        if len(all_segs) <= 3:
            return {
                "id": item_id,
                "kind": "unsupported",
                "time_sec": loc["time_sec"],
                "seg_id": target_seg,
                "label": "删除整句",
                "reason": "当前成片剩余句子过少（≤3 句），为保证成片完整不支持继续删整句",
                "alternatives": [],
                "status": "unsupported",
            }
        seg_timings = (bundle.get("subtitles_aligned") or {}).get("seg_timings") or {}
        tm = seg_timings.get(target_seg)
        if not isinstance(tm, dict) or float(tm.get("end", 0.0)) <= float(tm.get("start", 0.0)) + 0.1:
            return {
                "id": item_id,
                "kind": "need_clarification",
                "time_sec": loc["time_sec"],
                "seg_id": target_seg,
                "label": "缺少该句时间区间",
                "question": "未找到该句的有效时间区间，无法执行整句裁剪",
                "options": ["重选其他句子"],
                "status": "need_clarification",
            }
        seg_txt = str(loc.get("seg_text") or "")
        s0, s1 = round(float(tm["start"]), 3), round(float(tm["end"]), 3)
        dur = round(max(0.0, s1 - s0), 1)
        snippet = seg_txt[:18] + ("…" if len(seg_txt) > 18 else "")
        return {
            "id": item_id,
            "kind": "executable",
            "action": "delete_segment",
            "time_sec": s0,
            "seg_id": target_seg,
            "label": f"删整句：「{snippet}」（-{dur:.1f}s）",
            "params": {
                "seg_id": target_seg,
                "seg_text": seg_txt,
                "start_sec": s0,
                "end_sec": s1,
            },
            "scope_desc": f"从成片裁掉本句（缩短 {dur:.1f}s）并自动前移后续时间轴，¥0 不重做后面口型",
            "est_cost_cny": 0.0,
            "warnings": [],
        }

    raise ValueError(f"Unhandled action: {action}")


def compile_natural_language_rework(
    note: str,
    time_sec: float | None,
    bundle: dict[str, Any],
    profile: dict[str, Any],
    settings: dict[str, Any],
    model: str = "deepseek-flash",
    chat_fn: Any = chat_json,
    seg_id: str | None = None,
    require_scope: bool = False,
    locked_mentions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Use DeepSeek to compile natural-language feedback into whitelisted actions, then strictly validate in Python."""
    note = note.strip()
    if not note:
        raise ValueError("请输入修改意见")

    explicit_seg = (seg_id or "").strip() or None
    loc = _locate_for_item({"seg_id": explicit_seg} if explicit_seg else {}, time_sec, bundle, profile)
    effective_time = loc["time_sec"] if loc.get("valid") else time_sec
    title_obj = (bundle.get("script") or {}).get("title_recommended") or {}
    subs = (bundle.get("subtitles_aligned") or {}).get("subtitles") or []
    # Dynamic window around current timestamp + ALWAYS include any @locked_mentions segs so long videos (>200s) never drop mentions!
    if len(subs) <= 60:
        sub_slice = list(enumerate(subs))
    else:
        center_i = loc["sub_idx"] if (loc.get("valid") and loc.get("sub_idx") is not None) else 0
        lo = max(0, int(center_i) - 25)
        hi = min(len(subs), lo + 55)
        lo = max(0, hi - 55)
        keep_indices = set(range(lo, hi))
        mention_sids = {
            str(m.get("seg_id") or "").strip()
            for m in (locked_mentions or [])
            if isinstance(m, dict) and str(m.get("seg_id") or "").strip()
        }
        if mention_sids:
            for si_idx, s_obj in enumerate(subs):
                if str(s_obj.get("seg_id") or "").strip() in mention_sids:
                    for pad_j in range(max(0, si_idx - 1), min(len(subs), si_idx + 2)):
                        keep_indices.add(pad_j)
        sub_slice = [(i, subs[i]) for i in sorted(keep_indices)]
    sub_preview = "\n".join(
        f"  [{i}] {s['start']:.1f}-{s['end']:.1f}s: {s['text']}"
        for i, s in sub_slice
    )
    loc_kind = "信息卡" if loc.get("is_info_card") else ("出镜" if loc.get("is_avatar") else "空镜")
    loc_summary = (
        f"当前目标位置 {loc['time_sec']}s | 完整句子 {loc['seg_id']}（第{loc['para_idx']}段，{loc_kind}）：「{loc.get('seg_text', '')}」"
        f" | 当前屏字幕[{loc['sub_idx']}]: 「{loc['sub_text']}」 | 空镜槽: {loc['shot_idx']}"
        if loc["valid"]
        else f"未提供有效播放位置（{loc['error']}）"
    )

    prompt = f"""你是短视频成片返工编译器。请把运营的【自然语言修改意见】拆解为严格的 JSON 结构化清单。

【允许的白名单动作（只能选以下 8 种，严禁自造动作）】
1. `swap_broll`: 换空镜/画中画素材。params: `{{"query_tags": ["校园","教学楼"]}}`
2. `edit_subtitle`: 修改某句的文字/字幕/措辞（含改错字或改词，后续由用户亲自勾选仅改字幕/连带重配音/连带改口型）。params: `{{"find_text": "原句中真实存在的词", "replace_text": "替换词"}}` 或 `{{"new_text": "整句新文字"}}`
3. `edit_title`: 修改画面顶部主副标题文字。params: `{{"line1": "新主标题", "line2": "新副标题"}}`（仅改标题文字时严禁映射到 reroll_audio！）
4. `edit_info_card`: 修改当前信息卡文字或模板（仅当前为信息卡段可用）。params: `{{"template": "bullet_points|compare_table|metric_callout|timeline_steps", "heading": "...", "items": [...]}}`
5. `reroll_audio`: 不改文案文字，只重配某段声音/调语速/改多音字读音。params: `{{"speed_tier": "slow|normal|fast", "pron_overrides": {{"原词": "读法"}}}}`（语速只能填 slow/normal/fast 枚举！）
6. `patch_lipsync`: 重做当前露脸段人物口型。params: `{{}}`
7. `realign_subtitles`: 全片字幕整体不同步时重跑离线对齐。params: `{{}}`
8. `delete_segment`: 把当前整句话从成片里彻底删掉并缩短总时长（如“这句不要了”“删掉这一整句”）。params: `{{}}`

【边界规则】
- 如果用户要把句子里的词 A 改成词 B（如「把高校考核改制后改成高校考核结束后」），统一输出 `edit_subtitle` 并精确填写 `find_text` 和 `replace_text`（注意不要同时拆出多余的 `reroll_audio` 或 `patch_lipsync`，联动层级会由前端强制让用户选择）；
- 如果用户说得太模糊（如“这里怪怪的”“不太自然”没说清楚是画面/声音/字幕），输出 `kind="need_clarification"`，给出简短追问和 2–3 个大白话选项；
- 如果用户提出不支持的需求（如换衣服、改主播表情/情绪、调字幕字号字体、换背景音乐、加花字特效、裁剪成片结构），输出 `kind="unsupported"`，必须用一句话大白话说明为什么干不了（`reason`），并给 1–2 个可执行替代方案（`alternatives`）；
- 一句话包含多个需求时（如同时改画面 + 不支持的换衣服），拆成多条分别输出，可执行项正常保留。

【当前视频上下文】
标题：{title_obj.get('line1', '')} / {title_obj.get('line2', '')}
{loc_summary}
字幕时间表：
{sub_preview}

【用户修改意见】
{note}

严格输出纯 JSON：
{{
  "items": [
    {{
      "kind": "executable | need_clarification | unsupported",
      "time_sec": 27.0,
      "action": "swap_broll",
      "label": "简短大白话摘要",
      "params": {{}},
      "question": "仅 need_clarification 填",
      "options": ["选项1", "选项2"],
      "reason": "仅 unsupported 填一句话原因",
      "alternatives": [{{"label": "替代方案按钮文案", "action": "swap_broll", "params": {{}}}}]
    }}
  ]
}}"""

    if chat_fn is chat_json:
        from .deepseek_client import chat_json_provider
        from .studio_config import load_studio_settings

        st_models = (load_studio_settings().get("models") or {}).get("rework_compiler") or {}
        use_provider = str(st_models.get("provider") or "deepseek")
        use_model = str(st_models.get("model") or model)
        fb_provider = str(st_models.get("fallback_provider") or ("atlascloud" if use_provider == "deepseek" else "deepseek"))
        fb_model = str(st_models.get("fallback_model") or ("google/gemini-3.7-flash" if fb_provider == "atlascloud" else "deepseek-flash"))
        raw_res, meta = chat_json_provider(
            [{"role": "user", "content": prompt}],
            provider=use_provider,
            model=use_model,
            max_tokens=4096,
            fallback_provider=fb_provider,
            fallback_model=fb_model,
        )
    else:
        raw_res, meta = chat_fn([{"role": "user", "content": prompt}], model=model, max_tokens=4096)
    raw_items = (raw_res or {}).get("items") or []
    if not raw_items:
        raw_items = [{
            "kind": "need_clarification",
            "time_sec": effective_time,
            "label": note[:24],
            "question": "没完全听懂这句要改哪里，请直接点选问题类型",
            "options": ["画面不搭", "声音不对", "字幕错字"],
        }]

    validated = []
    mentions_list = [m for m in (locked_mentions or []) if isinstance(m, dict) and str(m.get("text") or "").strip()]
    consumed_mention_idxs: set[int] = set()
    seg_timings_cmp = (bundle.get("subtitles_aligned") or {}).get("seg_timings") or {}
    for it in raw_items:
        it = copy.deepcopy(it) if isinstance(it, dict) else {}
        matched_m = None
        matched_m_idx: int | None = None
        if str(it.get("action") or "") == "edit_subtitle":
            p = dict(it.get("params") or {})
            ft = str(p.get("find_text") or "").strip()
            it_sid = str(it.get("seg_id") or p.get("seg_id") or "").strip()
            it_time = it.get("time_sec")
            if mentions_list:
                # Score candidate mentions: exact seg_id > closest time_sec > unused order, preventing repeated words in long videos from hijacking earlier segs!
                cands: list[tuple[int, int, float, int, dict[str, Any]]] = []
                for m_i, m in enumerate(mentions_list):
                    mt = str(m.get("text") or "").strip()
                    text_match = (not ft) or (mt == ft) or (mt in ft) or (ft in mt)
                    if not text_match:
                        continue
                    m_sid = str(m.get("seg_id") or "").strip()
                    exact_sid_pen = 0 if (it_sid and m_sid and it_sid == m_sid) else 1
                    used_pen = 1 if m_i in consumed_mention_idxs else 0
                    time_dist = 1e9
                    if it_time is not None:
                        try:
                            t_it = float(it_time)
                            tm_m = seg_timings_cmp.get(m_sid) if m_sid else None
                            if isinstance(tm_m, dict):
                                m_mid = 0.5 * (float(tm_m.get("start", 0.0)) + float(tm_m.get("end", 0.0)))
                                time_dist = abs(t_it - m_mid)
                            elif m.get("time_sec") is not None:
                                time_dist = abs(t_it - float(m["time_sec"]))
                        except (TypeError, ValueError):
                            time_dist = 1e9
                    exact_text_pen = 0 if (ft and mt == ft) else 1
                    cands.append((exact_sid_pen, used_pen, time_dist, exact_text_pen, m))
                if cands:
                    cands.sort(key=lambda tup: (tup[0], tup[1], tup[2], tup[3]))
                    matched_m = cands[0][4]
                    matched_m_idx = mentions_list.index(matched_m)
                    consumed_mention_idxs.add(matched_m_idx)
            if matched_m is None and len(mentions_list) == 1:
                matched_m = mentions_list[0]
            if matched_m is not None:
                # Honor the matched @mention's own seg_id so multi-@ cross-segment edits NEVER collide onto seg #1!
                m_sid = str(matched_m.get("seg_id") or "").strip()
                if m_sid:
                    it["seg_id"] = m_sid
                    tm_m = seg_timings_cmp.get(m_sid)
                    if isinstance(tm_m, dict):
                        it["time_sec"] = float(tm_m.get("start", 0.0)) + 0.05
                if not ft:
                    p["find_text"] = str(matched_m.get("text") or "").strip()
                if matched_m.get("edit_scope"):
                    p["edit_scope"] = str(matched_m["edit_scope"]).strip()
            if require_scope:
                p["scope_required"] = True
                if not p.get("edit_scope"):
                    p["edit_scope"] = None
            it["params"] = p
        if explicit_seg and not it.get("seg_id"):
            it["seg_id"] = explicit_seg
        if it.get("time_sec") is None and effective_time is not None:
            it["time_sec"] = effective_time
        validated.append(validate_and_normalize_rework_item(it, bundle, profile, settings))

    return {
        "items": validated,
        "est_cost_cny": round(float((meta or {}).get("est_cny") or 0.0), 4),
    }


def build_consolidated_rework_plan(
    items: list[dict[str, Any]],
    bundle: dict[str, Any],
    profile: dict[str, Any],
    settings: dict[str, Any],
) -> dict[str, Any]:
    """Validate, deduplicate, resolve conflicts, and order multiple feedback items into a single-render plan."""
    normalized = [validate_and_normalize_rework_item(it, bundle, profile, settings) for it in items]
    unsupported = [x for x in normalized if x["kind"] == "unsupported"]
    clarifications = [x for x in normalized if x["kind"] == "need_clarification"]
    raw_exec = [x for x in normalized if x["kind"] == "executable"]
    missing_scope_items = [
        x
        for x in raw_exec
        if x.get("scope_missing")
        or (x.get("action") == "edit_subtitle" and (x.get("params") or {}).get("scope_required") and not (x.get("params") or {}).get("edit_scope"))
    ]
    missing_scope_ids = [x["id"] for x in missing_scope_items]

    # Deduplicate & merge by target slot
    title_edit: dict[str, Any] | None = None
    subtitle_style_edit: dict[str, Any] | None = None
    audio_mix_edit: dict[str, Any] | None = None
    disclaimer_edit: dict[str, Any] | None = None
    broll_by_shot: dict[int, dict[str, Any]] = {}
    card_by_seg: dict[str, dict[str, Any]] = {}
    audio_by_para: dict[int, dict[str, Any]] = {}
    audio_para_requires_lipsync: dict[int, bool] = {}
    script_text_edits: dict[str, dict[str, Any]] = {}
    sub_by_idx: dict[int, dict[str, Any]] = {}
    lipsync_segs: dict[str, dict[str, Any]] = {}
    deleted_segs: dict[str, dict[str, Any]] = {}
    realign = False

    st_resolved = resolve_script_structure(bundle.get("script") or {}, profile)
    anchor_segs = list(st_resolved["avatar_segs"])
    para_to_anchors = st_resolved["para_to_anchors"]

    # First pass: collect explicit whole-segment deletions (keeping >= 3 segments remaining)
    max_deletable = max(0, len((bundle.get("script") or {}).get("segments") or []) - 3)
    for x in raw_exec:
        if x["action"] == "delete_segment":
            sid = str((x.get("params") or {}).get("seg_id") or x.get("seg_id") or "")
            if sid and (sid in deleted_segs or len(deleted_segs) < max_deletable):
                deleted_segs[sid] = x
            elif sid:
                unsupported.append({
                    **x,
                    "kind": "unsupported",
                    "reason": "单次最多删到保留 3 句，超出上限的删句已自动跳过",
                    "alternatives": [],
                })
    deleted_seg_set = set(deleted_segs.keys())

    for x in raw_exec:
        act = x["action"]
        p = x["params"]
        if act == "delete_segment":
            continue
        if act in ("edit_info_card", "edit_subtitle", "patch_lipsync"):
            target_sid = str(p.get("seg_id") or x.get("seg_id") or "")
            if target_sid and target_sid in deleted_seg_set:
                continue
        if act == "edit_title":
            title_edit = x
        elif act == "edit_subtitle_style":
            subtitle_style_edit = x
        elif act == "edit_audio_mix":
            audio_mix_edit = x
        elif act == "edit_disclaimer":
            disclaimer_edit = x
        elif act == "edit_info_card":
            card_by_seg[str(p["seg_id"])] = x
        elif act == "swap_broll":
            broll_by_shot[int(p["shot_idx"])] = x
        elif act == "reroll_audio":
            pidx = int(p["para_idx"])
            prev = audio_by_para.get(pidx)
            if prev:
                merged_pron = {**(prev["params"].get("pron_overrides") or {}), **(p.get("pron_overrides") or {})}
                x = copy.deepcopy(x)
                x["params"]["pron_overrides"] = merged_pron
            audio_by_para[pidx] = x
            audio_para_requires_lipsync[pidx] = True
        elif act == "edit_subtitle":
            scope = p.get("edit_scope")
            if x.get("scope_missing") or not scope:
                # Pending user choice; keep visible in exec list only as incomplete blocker
                continue
            if scope == "subtitle_only":
                ovs = p.get("sub_overrides") or (
                    [{"sub_idx": int(p["sub_idx"]), "old_text": p["old_text"], "new_text": p["new_text"]}]
                    if p.get("sub_idx") is not None
                    else []
                )
                for ov in ovs:
                    sidx = int(ov["sub_idx"])
                    prev_sub = sub_by_idx.get(sidx)
                    merged_new_text = str(ov["new_text"])
                    merged_label = str(x.get("label") or "")
                    base_old_text = (prev_sub.get("params") or {}).get("old_text", ov["old_text"]) if prev_sub else ov["old_text"]
                    seg_tag = str(ov.get("seg_id") or p.get("seg_id") or x.get("seg_id") or "")
                    if prev_sub:
                        prev_new = str((prev_sub.get("params") or {}).get("new_text") or "")
                        ft_cur = str(p.get("find_text") or "")
                        rt_cur = str(p.get("replace_text") or "")
                        if ft_cur and ft_cur in prev_new:
                            merged_new_text = prev_new.replace(ft_cur, rt_cur, 1)
                        merged_label = f"{prev_sub.get('label', '')}；{merged_label}".strip("；")
                    sub_by_idx[sidx] = {
                        **x,
                        "label": merged_label,
                        "params": {
                            **p,
                            "seg_id": seg_tag,
                            "sub_idx": sidx,
                            "old_text": base_old_text,
                            "new_text": merged_new_text,
                            "sub_overrides": [
                                {
                                    "sub_idx": sidx,
                                    "seg_id": seg_tag,
                                    "old_text": base_old_text,
                                    "new_text": merged_new_text,
                                }
                            ],
                        },
                    }
            else:
                # subtitle_audio or subtitle_audio_lipsync: update script.json + reroll target paragraph
                sid = str(p.get("seg_id") or x.get("seg_id") or "")
                pidx = int(p.get("para_idx") or st_resolved["seg_to_para"].get(sid) or 1)
                if sid:
                    prev_ste = script_text_edits.get(sid)
                    if prev_ste:
                        # Chain multiple edits targeting the same sentence so earlier edits are NEVER silently overwritten!
                        chained_text = str(prev_ste["new_seg_text"])
                        ft_cur = str(p.get("find_text") or "")
                        rt_cur = str(p.get("replace_text") or "")
                        if ft_cur and ft_cur in chained_text:
                            chained_text = chained_text.replace(ft_cur, rt_cur, 1)
                        else:
                            chained_text = str(p.get("new_seg_text") or p.get("new_text") or chained_text)
                        merged_scope = (
                            "subtitle_audio_lipsync"
                            if "subtitle_audio_lipsync" in (prev_ste["edit_scope"], scope)
                            else scope
                        )
                        merged_item = copy.deepcopy(prev_ste["item"])
                        merged_item["label"] = f"{prev_ste['item'].get('label', '')}；{x.get('label', '')}".strip("；")
                        merged_item["params"]["new_seg_text"] = chained_text
                        merged_item["params"]["edit_scope"] = merged_scope
                        script_text_edits[sid] = {
                            "seg_id": sid,
                            "para_idx": pidx,
                            "old_seg_text": prev_ste["old_seg_text"],
                            "new_seg_text": chained_text,
                            "edit_scope": merged_scope,
                            "item": merged_item,
                        }
                    else:
                        script_text_edits[sid] = {
                            "seg_id": sid,
                            "para_idx": pidx,
                            "old_seg_text": str(p.get("old_seg_text") or ""),
                            "new_seg_text": str(p.get("new_seg_text") or p.get("new_text") or ""),
                            "edit_scope": scope,
                            "item": x,
                        }
                if pidx not in audio_by_para:
                    tiers = settings.get("speed_tiers") or {"normal": 1.09}
                    audio_by_para[pidx] = {
                        "id": f"rw_audio_from_{x['id']}",
                        "kind": "executable",
                        "action": "reroll_audio",
                        "time_sec": x.get("time_sec", 0.0),
                        "seg_id": sid,
                        "label": f"重配第 {pidx} 段配音（同步文字修改）",
                        "params": {
                            "para_idx": pidx,
                            "speed_tier": "normal",
                            "speed": float(tiers.get("normal", 1.09)),
                            "pron_overrides": {},
                            "from_text_edit": True,
                        },
                        "scope_desc": f"同步重配第 {pidx} 段配音并重对齐字幕",
                        "est_cost_cny": 0.03,
                        "warnings": [],
                    }
                    audio_para_requires_lipsync.setdefault(pidx, False)
                if scope == "subtitle_audio_lipsync" and sid in set(anchor_segs):
                    lipsync_segs[sid] = {
                        "id": f"rw_ls_from_{x['id']}",
                        "kind": "executable",
                        "action": "patch_lipsync",
                        "time_sec": x.get("time_sec", 0.0),
                        "seg_id": sid,
                        "label": f"重做露脸口型（{sid}）",
                        "params": {"seg_id": sid, "from_text_edit": True},
                        "scope_desc": "同步重做本句露脸口型",
                        "est_cost_cny": float(p.get("lipsync_est_cost_cny") or _estimate_anchor_lipsync_cost_cny(profile)),
                        "warnings": [],
                    }
        elif act == "patch_lipsync":
            lipsync_segs[str(p["seg_id"])] = x
        elif act == "realign_subtitles":
            realign = True

    # Explicit reroll_audio implies patching all avatar anchors in that paragraph;
    # text-edit with `subtitle_audio` deliberately skips lipsync unless explicitly requested.
    audio_implied_anchors: set[str] = set()
    merged_lipsync_set = set(lipsync_segs.keys())
    for pidx in audio_by_para:
        if audio_para_requires_lipsync.get(pidx, True):
            for a_sid in (para_to_anchors.get(pidx) or []):
                merged_lipsync_set.add(a_sid)
                audio_implied_anchors.add(a_sid)
    merged_lipsync_list = [s for s in anchor_segs if s in merged_lipsync_set]

    ordered_exec: list[dict[str, Any]] = []
    if title_edit:
        ordered_exec.append(title_edit)
    if subtitle_style_edit:
        ordered_exec.append(subtitle_style_edit)
    if audio_mix_edit:
        ordered_exec.append(audio_mix_edit)
    if disclaimer_edit:
        ordered_exec.append(disclaimer_edit)
    for k in sorted(card_by_seg):
        ordered_exec.append(card_by_seg[k])
    for k in sorted(broll_by_shot):
        ordered_exec.append(broll_by_shot[k])
    for k in sorted(script_text_edits):
        ordered_exec.append(script_text_edits[k]["item"])
    for k in sorted(audio_by_para):
        if not audio_by_para[k].get("params", {}).get("from_text_edit"):
            ordered_exec.append(audio_by_para[k])
        else:
            # Keep synthetic audio item so execute_rework_plan runs run_audio_step
            ordered_exec.append(audio_by_para[k])
    for k in sorted(sub_by_idx):
        ordered_exec.append(sub_by_idx[k])
    for s in merged_lipsync_list:
        if s in lipsync_segs and s not in audio_implied_anchors:
            ordered_exec.append(lipsync_segs[s])
    for sid in sorted(deleted_segs):
        ordered_exec.append(deleted_segs[sid])
    if realign and not audio_by_para:
        ordered_exec.append({
            "id": "rw_realign",
            "kind": "executable",
            "action": "realign_subtitles",
            "label": "全片重新离线对齐字幕",
            "params": {},
            "est_cost_cny": 0.0,
        })

    # Accurate merged cost estimate (no double counting; uses exact per-anchor durations and active provider rate)
    est_tts = round(len(audio_by_para) * 0.03, 3)
    seg_timings_plan = (bundle.get("subtitles_aligned") or {}).get("seg_timings") or {}
    est_lipsync = round(
        sum(
            _estimate_anchor_lipsync_cost_cny(
                profile,
                seg_dur_sec=max(
                    3.0,
                    float((seg_timings_plan.get(s) or {}).get("end", 6.0))
                    - float((seg_timings_plan.get(s) or {}).get("start", 0.0)),
                ),
            )
            for s in merged_lipsync_list
        ),
        3,
    )
    est_total = round(est_tts + est_lipsync, 3)
    confirm_thr = float((settings.get("budgets") or {}).get("rework_confirm_threshold_cny", 1.0))

    return {
        "executable_items": ordered_exec,
        "pending_scope_items": missing_scope_items,
        "unsupported_items": unsupported,
        "clarification_items": clarifications,
        "missing_scope_count": len(missing_scope_ids),
        "missing_scope_ids": missing_scope_ids,
        "merged_summary": {
            "edit_title": title_edit["params"] if title_edit else None,
            "edit_subtitle_style": subtitle_style_edit["params"] if subtitle_style_edit else None,
            "edit_audio_mix": audio_mix_edit["params"] if audio_mix_edit else None,
            "edit_disclaimer": disclaimer_edit["params"] if disclaimer_edit else None,
            "edit_info_cards": sorted(card_by_seg.keys()),
            "swap_broll_shots": sorted(broll_by_shot.keys()),
            "edit_script_segs": [
                {
                    "seg_id": v["seg_id"],
                    "para_idx": v["para_idx"],
                    "old_seg_text": v["old_seg_text"],
                    "new_seg_text": v["new_seg_text"],
                    "edit_scope": v["edit_scope"],
                }
                for _, v in sorted(script_text_edits.items())
            ],
            "reroll_audio_paras": sorted(audio_by_para.keys()),
            "edit_subtitle_indices": sorted(sub_by_idx.keys()),
            "patch_lipsync_segs": merged_lipsync_list,
            "delete_segs": sorted(deleted_segs.keys()),
            "realign_subtitles": realign or bool(audio_by_para),
            "render_count": 1 if ordered_exec else 0,
        },
        "est_cost_cny": est_total,
        "needs_budget_confirm": est_total >= confirm_thr,
        "budget_confirm_threshold_cny": confirm_thr,
    }


def probe_duration(path: pathlib.Path) -> float:
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        val = (res.stdout or "").strip()
        return max(0.0, float(val)) if val else 0.0
    except Exception:
        return 0.0


def _apply_delete_segments(
    run_dir: pathlib.Path,
    delete_seg_ids: list[str],
    profile: dict[str, Any],
) -> dict[str, Any]:
    """Deterministically snip out deleted segments from voice.wav and shift all downstream timelines at ¥0."""
    del_set = {str(s) for s in delete_seg_ids if s}
    if not del_set:
        return {"deleted": [], "removed_sec": 0.0}

    fps = int((profile.get("video") or {}).get("fps") or 25)
    script_path = run_dir / "script.json"
    subs_path = run_dir / "subtitles_aligned.json"
    voice_path = run_dir / "voice.wav"
    vmeta_path = run_dir / "voice_meta.json"
    broll_path = run_dir / "broll_plan.json"
    ov_path = run_dir / "subtitle_overrides.json"
    manifest_path = run_dir / "avatar_chunks_manifest.json"
    av_synced_path = run_dir / "avatar_synced.mp4"

    script = json.loads(script_path.read_text(encoding="utf-8"))
    subs_doc = json.loads(subs_path.read_text(encoding="utf-8"))
    vmeta = json.loads(vmeta_path.read_text(encoding="utf-8")) if vmeta_path.is_file() else {}

    st_before = resolve_script_structure(script, profile)
    seg_timings = dict(subs_doc.get("seg_timings") or {})
    orig_dur = float(vmeta.get("total_duration") or 0.0)
    if voice_path.is_file():
        probed = probe_duration(voice_path)
        if probed > 0:
            orig_dur = probed
    if orig_dur <= 0:
        raise RuntimeError("无法获取原音频时长，无法执行整句裁剪")

    # Build sorted, merged cut intervals snapped cleanly to 25fps frame boundaries
    raw_cuts: list[tuple[float, float]] = []
    for sid in del_set:
        tm = seg_timings.get(sid)
        if not isinstance(tm, dict):
            continue
        c0 = max(0.0, round(float(tm["start"]) * fps) / fps)
        c1 = min(orig_dur, round(float(tm["end"]) * fps) / fps)
        if c1 > c0 + 0.05:
            raw_cuts.append((c0, c1))
    if not raw_cuts:
        return {"deleted": [], "removed_sec": 0.0}

    raw_cuts.sort()
    cuts: list[tuple[float, float]] = []
    for c0, c1 in raw_cuts:
        if cuts and c0 <= cuts[-1][1] + 0.06:
            cuts[-1] = (cuts[-1][0], max(cuts[-1][1], c1))
        else:
            cuts.append((c0, c1))

    keep_intervals: list[tuple[float, float]] = []
    cur = 0.0
    for c0, c1 in cuts:
        if c0 - cur > 0.04:
            keep_intervals.append((cur, c0))
        cur = max(cur, c1)
    if orig_dur - cur > 0.04:
        keep_intervals.append((cur, orig_dur))
    if not keep_intervals:
        raise RuntimeError("裁剪后无剩余有效音频，已中止删整句")

    def _map_t(t: float) -> float:
        removed = 0.0
        for c0, c1 in cuts:
            if t <= c0:
                break
            removed += min(t, c1) - c0
        return max(0.0, t - removed)

    def _in_cut(t: float) -> bool:
        return any(c0 <= t <= c1 for c0, c1 in cuts)

    # 1. Trim voice.wav with 15ms micro-fade at interior splice boundaries (zero pop, exact duration)
    if voice_path.is_file():
        filter_parts: list[str] = []
        concat_labels: list[str] = []
        fade_d = 0.015
        for idx_k, (k0, k1) in enumerate(keep_intervals):
            k_dur = max(0.04, k1 - k0)
            chain = [f"[0:a]atrim=start={k0:.4f}:end={k1:.4f}", "asetpts=PTS-STARTPTS"]
            if idx_k > 0 and k_dur > fade_d * 3:
                chain.append(f"afade=t=in:st=0:d={fade_d:.3f}")
            if idx_k < len(keep_intervals) - 1 and k_dur > fade_d * 3:
                chain.append(f"afade=t=out:st={max(0.0, k_dur - fade_d):.4f}:d={fade_d:.3f}")
            lbl = f"[a{idx_k}]"
            filter_parts.append(",".join(chain) + lbl)
            concat_labels.append(lbl)
        if len(concat_labels) == 1:
            fc = ";".join(filter_parts)
            out_map = concat_labels[0]
        else:
            fc = ";".join(filter_parts) + f";{''.join(concat_labels)}concat=n={len(concat_labels)}:v=0:a=1[aout]"
            out_map = "[aout]"
        with tempfile.TemporaryDirectory(prefix="dsh_delseg_") as td:
            tmp_wav = pathlib.Path(td) / "voice_cut.wav"
            cmd = [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(voice_path),
                "-filter_complex",
                fc,
                "-map",
                out_map,
                "-c:a",
                "pcm_s16le",
                str(tmp_wav),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode != 0 or not tmp_wav.is_file():
                raise RuntimeError(f"裁剪音轨失败: {(proc.stderr or '')[:200]}")
            shutil.copy2(tmp_wav, voice_path)

    new_total_dur = probe_duration(voice_path) if voice_path.is_file() else round(_map_t(orig_dur), 3)
    if new_total_dur <= 0:
        new_total_dur = round(_map_t(orig_dur), 3)

    # 2. Update script.json (materialize explicit paragraphs so dynamic segment counts always resolve cleanly)
    mat_paras = []
    for p in st_before["paragraphs"]:
        kept_sids = [sid for sid in (p.get("seg_ids") or []) if sid not in del_set]
        if kept_sids:
            mat_paras.append({
                "para_id": p["para_id"],
                "chapter_id": p.get("chapter_id"),
                "seg_ids": kept_sids,
                "speed": float(p.get("speed") or 1.09),
            })
    kept_para_ids = {p["para_id"] for p in mat_paras}
    script["schema_version"] = "v5.0"
    script["duration_tier"] = st_before["duration_tier"]
    prev_del = list(script.get("rework_deleted_segments") or [])
    for sid_d in sorted(del_set):
        if sid_d not in prev_del:
            prev_del.append(sid_d)
    script["rework_deleted_segments"] = prev_del
    script["segments"] = [s for s in (script.get("segments") or []) if str(s.get("id") or "") not in del_set]
    script["paragraphs"] = mat_paras
    if isinstance(script.get("chapters"), list):
        new_chapters = []
        for ch in script["chapters"]:
            if not isinstance(ch, dict):
                continue
            pids = [pid for pid in (ch.get("para_ids") or []) if pid in kept_para_ids]
            if pids:
                new_chapters.append({**ch, "para_ids": pids})
        script["chapters"] = new_chapters
    atomic_write_json(script_path, script)
    new_script_hash = compute_script_hash(script)

    # 3. Update subtitles_aligned.json & remap surviving subtitle_overrides.json
    old_subs = list(subs_doc.get("subtitles") or [])
    new_subs: list[dict[str, Any]] = []
    old_to_new_sub_idx: dict[int, int] = {}
    for old_i, sub in enumerate(old_subs):
        sid = str(sub.get("seg_id") or "")
        mid = 0.5 * (float(sub.get("start", 0.0)) + float(sub.get("end", 0.0)))
        if (sid and sid in del_set) or _in_cut(mid):
            continue
        ns = round(_map_t(float(sub.get("start", 0.0))), 3)
        ne = round(min(new_total_dur, _map_t(float(sub.get("end", 0.0)))), 3)
        if ne <= ns + 0.02:
            continue
        old_to_new_sub_idx[old_i] = len(new_subs)
        new_subs.append({**sub, "start": ns, "end": ne})

    new_seg_timings: dict[str, dict[str, float]] = {}
    for sid, tm in seg_timings.items():
        if sid in del_set or not isinstance(tm, dict):
            continue
        ns = round(_map_t(float(tm["start"])), 3)
        ne = round(min(new_total_dur, _map_t(float(tm["end"]))), 3)
        if ne > ns + 0.02:
            new_seg_timings[sid] = {"start": ns, "end": ne}
    subs_doc["subtitles"] = new_subs
    subs_doc["seg_timings"] = new_seg_timings
    atomic_write_json(subs_path, subs_doc)

    if ov_path.is_file():
        try:
            ov_doc = json.loads(ov_path.read_text(encoding="utf-8"))
            remapped = []
            for ov in ov_doc.get("items") or []:
                oi = int(ov.get("sub_idx", -1))
                if oi in old_to_new_sub_idx:
                    remapped.append({**ov, "sub_idx": old_to_new_sub_idx[oi]})
            ov_doc["items"] = remapped
            atomic_write_json(ov_path, ov_doc)
        except Exception:
            pass

    # 4. Update voice_meta.json
    if vmeta:
        vmeta["total_duration"] = round(new_total_dur, 4)
        vmeta["script_hash"] = new_script_hash
        new_vm_paras = []
        for p in mat_paras:
            sids = p["seg_ids"]
            starts = [new_seg_timings[s]["start"] for s in sids if s in new_seg_timings]
            ends = [new_seg_timings[s]["end"] for s in sids if s in new_seg_timings]
            ps = min(starts) if starts else 0.0
            pe = max(ends) if ends else ps
            new_vm_paras.append({
                "para_id": p["para_id"],
                "chapter_id": p.get("chapter_id"),
                "seg_ids": sids,
                "speed": p["speed"],
                "start": round(ps, 4),
                "end": round(pe, 4),
                "duration": round(max(0.0, pe - ps), 4),
            })
        vmeta["paragraphs"] = new_vm_paras
        atomic_write_json(vmeta_path, vmeta)

        # Synchronize tts_paras/{para_id}.wav from trimmed voice.wav so subsequent audio rerolls NEVER reuse stale pre-delete audio!
        tts_dir = run_dir / "tts_paras"
        if voice_path.is_file() and tts_dir.is_dir():
            for vp_item in new_vm_paras:
                pid_w = str(vp_item["para_id"])
                p_s = float(vp_item["start"])
                p_e = float(vp_item["end"])
                if p_e <= p_s + 0.04:
                    continue
                dst_pw = tts_dir / f"{pid_w}.wav"
                tmp_pw = tts_dir / f".{pid_w}.cut.wav"
                proc_pw = subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-v", "error",
                        "-i", str(voice_path),
                        "-ss", f"{p_s:.4f}", "-to", f"{p_e:.4f}",
                        "-c:a", "pcm_s16le", str(tmp_pw),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if proc_pw.returncode == 0 and tmp_pw.is_file() and tmp_pw.stat().st_size > 1000:
                    os.replace(tmp_pw, dst_pw)
                else:
                    tmp_pw.unlink(missing_ok=True)

    # 5. Update broll_plan.json (shift all surviving visuals & details)
    if broll_path.is_file():
        bp = json.loads(broll_path.read_text(encoding="utf-8"))
        old_vis = list(bp.get("visuals") or [])
        old_det = list(bp.get("details") or [])
        new_vis: list[dict[str, Any]] = []
        new_det: list[dict[str, Any]] = []
        for i, vis in enumerate(old_vis):
            det = old_det[i] if i < len(old_det) else {}
            sid = str(det.get("seg_id") or vis.get("seg_id") or "")
            mid = 0.5 * (float(vis.get("start", 0.0)) + float(vis.get("end", 0.0)))
            if (sid and sid in del_set) or _in_cut(mid):
                continue
            ns = round(_map_t(float(vis.get("start", 0.0))), 3)
            ne = round(min(new_total_dur, _map_t(float(vis.get("end", 0.0)))), 3)
            if ne <= ns + 0.05:
                continue
            new_vis.append({**vis, "start": ns, "end": ne})
            if det:
                new_det.append({**det, "start": ns, "end": ne})
        bp["visuals"] = new_vis
        bp["details"] = new_det
        bp["video_shots"] = sum(1 for d in new_det if d.get("asset_type") == "video")
        bp["photo_shots"] = len(new_det) - bp["video_shots"]
        atomic_write_json(broll_path, bp)
        if new_det:
            try:
                _render_broll_preview_grid(new_det, run_dir / "broll_preview.jpg")
            except Exception:
                pass

    # 6. Shift avatar_chunks_manifest.json at ¥0 while preserving exact lip-sync anchor alignment!
    voice_sha = hashlib.sha256(voice_path.read_bytes()).hexdigest()[:16] if voice_path.is_file() else ""
    # Also keep whisper_words.json shifted in sync with trimmed voice.wav
    words_path = run_dir / "whisper_words.json"
    if words_path.is_file():
        try:
            wdoc = json.loads(words_path.read_text(encoding="utf-8"))
            new_w_list = []
            for seg_w in (wdoc.get("segments") or []):
                for w in (seg_w.get("words") or []):
                    mid_w = 0.5 * (float(w.get("start", 0.0)) + float(w.get("end", 0.0)))
                    if _in_cut(mid_w):
                        continue
                    ws_n = round(_map_t(float(w.get("start", 0.0))), 3)
                    we_n = round(min(new_total_dur, max(ws_n + 0.02, _map_t(float(w.get("end", 0.0))))), 3)
                    new_w_list.append({**w, "start": ws_n, "end": we_n})
            wdoc["duration"] = round(new_total_dur, 4)
            wdoc["segments"] = [{"start": 0.0, "end": round(new_total_dur, 4), "text": "", "words": new_w_list}]
            atomic_write_json(words_path, wdoc)
        except Exception:
            pass

    if manifest_path.is_file():
        man = json.loads(manifest_path.read_text(encoding="utf-8"))
        man_fps = int(man.get("fps") or fps)
        new_chunks = []
        for ch in man.get("chunks") or []:
            sid = str(ch.get("seg_id") or "")
            if sid in del_set:
                continue
            nf = int(ch.get("nf") or max(1, round(float(ch.get("dur", 0.0)) * man_fps)))
            # Compute chunk start relative to the anchor segment's TRUE speech start so deleting the segment
            # immediately preceding an anchor NEVER shifts lip-sync late by pad_frames (4–8 frames)!
            old_ch_start = float(ch.get("start_sec", 0.0))
            old_seg_tm = seg_timings.get(sid)
            new_seg_tm = new_seg_timings.get(sid)
            if isinstance(old_seg_tm, dict) and isinstance(new_seg_tm, dict):
                old_pad_sec = max(0.0, float(old_seg_tm["start"]) - old_ch_start)
                target_start = float(new_seg_tm["start"]) - old_pad_sec
                if target_start < 0.0:
                    # Anchor became the very first segment at t=0: trim leading pad frames from the chunk if possible
                    trim_sec = -target_start
                    src_p = pathlib.Path(str(ch.get("src_mp4") or ""))
                    trim_frames = int(round(trim_sec * man_fps))
                    if src_p.is_file() and 0 < trim_frames < nf - 2:
                        tmp_trim = src_p.with_suffix(".trim.mp4")
                        pr = subprocess.run(
                            [
                                "ffmpeg", "-nostdin", "-y", "-v", "error",
                                "-ss", f"{trim_frames / float(man_fps):.4f}",
                                "-i", str(src_p),
                                "-c:v", "libx264", "-crf", "16", "-preset", "fast", "-pix_fmt", "yuv420p",
                                str(tmp_trim),
                            ],
                            capture_output=True, text=True, check=False,
                        )
                        if pr.returncode == 0 and tmp_trim.is_file() and tmp_trim.stat().st_size > 5000:
                            os.replace(tmp_trim, src_p)
                            nf = max(2, nf - trim_frames)
                        else:
                            tmp_trim.unlink(missing_ok=True)
                    target_start = 0.0
                f0 = int(round(target_start * man_fps))
            else:
                f0 = int(round(_map_t(old_ch_start) * man_fps))
            f1 = f0 + nf
            ns = round(f0 / man_fps, 3)
            ne = round(f1 / man_fps, 3)
            new_chunks.append({
                **ch,
                "f0": f0,
                "f1": f1,
                "start_sec": ns,
                "end_sec": ne,
                "nf": nf,
                "dur": round(nf / man_fps, 3),
            })
        man["chunks"] = new_chunks
        if voice_sha:
            man["voice_sha256"] = voice_sha
        man["updated_at"] = utc_now_iso()
        atomic_write_json(manifest_path, man)
    elif av_synced_path.is_file():
        # Legacy v4.2 single-file avatar_synced.mp4 fallback trim
        v_parts: list[str] = []
        v_labels: list[str] = []
        for idx_k, (k0, k1) in enumerate(keep_intervals):
            lbl = f"[v{idx_k}]"
            v_parts.append(f"[0:v]trim=start={k0:.4f}:end={k1:.4f},setpts=PTS-STARTPTS{lbl}")
            v_labels.append(lbl)
        if len(v_labels) == 1:
            v_fc = ";".join(v_parts)
            v_map = v_labels[0]
        else:
            v_fc = ";".join(v_parts) + f";{''.join(v_labels)}concat=n={len(v_labels)}:v=1:a=0[vout]"
            v_map = "[vout]"
        with tempfile.TemporaryDirectory(prefix="dsh_delav_") as td:
            tmp_mp4 = pathlib.Path(td) / "avatar_cut.mp4"
            cmd = [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(av_synced_path),
                "-filter_complex",
                v_fc,
                "-map",
                v_map,
                "-c:v",
                "libx264",
                "-crf",
                "18",
                "-preset",
                "fast",
                "-pix_fmt",
                "yuv420p",
                str(tmp_mp4),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode == 0 and tmp_mp4.is_file():
                shutil.copy2(tmp_mp4, av_synced_path)

    return {
        "deleted": sorted(del_set),
        "removed_sec": round(sum(c1 - c0 for c0, c1 in cuts), 3),
        "new_total_duration": round(new_total_dur, 3),
    }


def execute_rework_plan(
    run_dir: pathlib.Path,
    plan: dict[str, Any],
    profile: dict[str, Any],
    allow_overflow_recompute: bool = False,
    dry_run: bool = False,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Execute a consolidated rework plan atomically with single render, time-lock guard, and rollback on failure."""
    run_dir = run_dir.resolve()
    if int(plan.get("missing_scope_count") or 0) > 0:
        raise ValueError(
            f"还有 {int(plan['missing_scope_count'])} 处文字改动未选择改动类型（仅改字幕 / 改字+重配音 / 改字+重配音+改口型），请先逐一选择后再提交"
        )
    exec_items = plan.get("executable_items") or []
    if not exec_items:
        raise ValueError("当前清单中没有可执行返工项")

    if dry_run:
        return {
            "dry_run": True,
            "would_execute": plan["merged_summary"],
            "est_cost_cny": plan["est_cost_cny"],
            "render_count": 1,
        }

    # Ensure previous version is safely snapshotted BEFORE mutating anything
    ensure_v1_snapshot_if_missing(run_dir)
    prev_ver = latest_version_num(run_dir)
    next_ver = prev_ver + 1

    # Snapshot working files to rollback dir so any failure leaves previous version 100% intact
    rollback_dir = run_dir / f".rework_backup_v{prev_ver}"
    if rollback_dir.exists():
        shutil.rmtree(rollback_dir)
    rollback_dir.mkdir(parents=True, exist_ok=True)
    mutable_files = [
        "script.json",
        "broll_plan.json",
        "broll_preview.jpg",
        "voice.wav",
        "voice_meta.json",
        "whisper_words.json",
        "subtitles_aligned.json",
        "subtitle_overrides.json",
        "subtitle_style.json",
        "audio_mix.json",
        "disclaimer.json",
        "audio_qa.json",
        "avatar_synced.mp4",
        "avatar_chunks_manifest.json",
        "rh_summary.json",
        "timeline.json",
        "final.mp4",
        "verify_result.json",
        "contact.jpg",
    ]
    for fn in mutable_files:
        src = run_dir / fn
        if src.is_file():
            shutil.copy2(src, rollback_dir / fn)
    for dname in ("tts_paras", "avatar_chunks"):
        if (run_dir / dname).is_dir():
            shutil.copytree(run_dir / dname, rollback_dir / dname)

    def _rollback() -> None:
        for fn in mutable_files:
            bk = rollback_dir / fn
            dst = run_dir / fn
            if bk.is_file():
                shutil.copy2(bk, dst)
            elif dst.is_file():
                # File did not exist before rework (e.g. newly written disclaimer.json): remove residue cleanly!
                dst.unlink(missing_ok=True)
        for dname in ("tts_paras", "avatar_chunks"):
            if (rollback_dir / dname).is_dir():
                if (run_dir / dname).is_dir():
                    shutil.rmtree(run_dir / dname)
                shutil.copytree(rollback_dir / dname, run_dir / dname)

    def _emit(stage: str, label: str) -> None:
        if progress_cb:
            progress_cb(stage, label)

    try:
        ms = plan["merged_summary"]
        # 1. Title update (display title only, preserves segment spoken text)
        if ms.get("edit_title"):
            _emit("title", "正在更新画面标题")
            script = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
            script["title_recommended"]["line1"] = ms["edit_title"]["line1"]
            script["title_recommended"]["line2"] = ms["edit_title"]["line2"]
            atomic_write_json(run_dir / "script.json", script)

        if ms.get("edit_subtitle_style"):
            _emit("subtitle_style", "正在更新字幕样式与位置")
            atomic_write_json(
                run_dir / "subtitle_style.json",
                normalize_subtitle_style(ms["edit_subtitle_style"], fallback=load_studio_settings().get("subtitle_style")),
            )

        if ms.get("edit_audio_mix"):
            _emit("audio_mix", "正在更新人声与 BGM 混音音量")
            atomic_write_json(
                run_dir / "audio_mix.json",
                normalize_audio_mix(ms["edit_audio_mix"], fallback=load_studio_settings().get("audio_mix")),
            )

        if ms.get("edit_disclaimer"):
            _emit("disclaimer", "正在更新底部声明小字")
            atomic_write_json(
                run_dir / "disclaimer.json",
                normalize_disclaimer(ms["edit_disclaimer"], fallback=load_studio_settings().get("disclaimer")),
            )

        # 1.5 Info card edits (display card only, zero API cost, hits chunk cache!)
        card_items = [x for x in exec_items if x["action"] == "edit_info_card"]
        if card_items:
            _emit("info_card", f"正在更新 {len(card_items)} 处信息卡内容")
            script = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
            by_sid = {s["id"]: s for s in (script.get("segments") or [])}
            for ci in card_items:
                sid = str(ci["params"]["seg_id"])
                if sid in by_sid:
                    by_sid[sid]["card_spec"] = ci["params"]["card_spec"]
            atomic_write_json(run_dir / "script.json", script)

        # 1.6 Script text edits (for subtitle_audio / subtitle_audio_lipsync scopes — applied BEFORE audio reroll!)
        script_text_edits = ms.get("edit_script_segs") or []
        if script_text_edits:
            _emit("script_text", f"正在同步更新 {len(script_text_edits)} 处口播文案")
            script = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
            by_sid = {s["id"]: s for s in (script.get("segments") or [])}
            for ste in script_text_edits:
                sid = str(ste.get("seg_id") or "")
                new_t = str(ste.get("new_seg_text") or "").strip()
                if sid in by_sid and new_t:
                    by_sid[sid]["text"] = new_t
            atomic_write_json(run_dir / "script.json", script)

        # 2. B-roll swaps
        broll_items = [x for x in exec_items if x["action"] == "swap_broll"]
        if broll_items:
            _emit("broll", f"正在替换 {len(broll_items)} 处画面素材")
            bp_path = run_dir / "broll_plan.json"
            bp = json.loads(bp_path.read_text(encoding="utf-8"))
            all_assets = {a["id"]: a for a in load_broll_index(profile)}
            for bi in broll_items:
                sidx = int(bi["params"]["shot_idx"])
                aid = bi["params"]["asset_id"]
                asset = all_assets.get(aid)
                if not asset:
                    raise FileNotFoundError(f"素材不存在: {aid}")
                motion = "none" if asset["type"] == "video" else "kenburns_in"
                bp["visuals"][sidx]["src"] = asset["file"]
                bp["visuals"][sidx]["motion"] = motion
                bp["details"][sidx].update({
                    "asset_id": asset["id"],
                    "asset_type": asset["type"],
                    "src": asset["file"],
                    "motion": motion,
                    "tags": asset.get("tags") or [],
                    "description": asset.get("description", ""),
                })
            bp["video_shots"] = sum(1 for d in bp["details"] if d["asset_type"] == "video")
            bp["photo_shots"] = len(bp["details"]) - bp["video_shots"]
            atomic_write_json(bp_path, bp)
            _render_broll_preview_grid(bp["details"], run_dir / "broll_preview.jpg")

        # 3. Audio rerolls (with time-lock check & overflow guard!)
        audio_items = [x for x in exec_items if x["action"] == "reroll_audio"]
        patch_segs = list(ms.get("patch_lipsync_segs") or [])
        time_lock_caveats: list[str] = []
        if audio_items:
            reroll_paras = [int(x["params"]["para_idx"]) for x in audio_items]
            speed_ov = {int(x["params"]["para_idx"]): float(x["params"]["speed"]) for x in audio_items}
            pron_ov: dict[str, str] = {}
            for x in audio_items:
                pron_ov.update(x["params"].get("pron_overrides") or {})
            _emit("audio", f"正在重配第 {','.join(str(p) for p in reroll_paras)} 段声音并校时")
            qa = run_audio_step(
                run_dir,
                profile,
                reroll_paras=reroll_paras,
                lock_downstream=True,
                allow_atempo=True,
                speed_overrides=speed_ov,
                pron_overrides=pron_ov,
                auto_heal=True,
            )
            tl_reports = qa.get("time_lock_reports") or {}
            overflows = [
                {"para_id": pid, **rep}
                for pid, rep in tl_reports.items()
                if rep.get("needs_downstream_recompute")
            ]
            for pid, rep in tl_reports.items():
                if rep.get("quality_caveat") and not rep.get("needs_downstream_recompute"):
                    time_lock_caveats.append(f"{pid}: {rep['quality_caveat']}")

            if overflows:
                min_para_num = min(int(o["para_id"].split("_")[-1]) for o in overflows)
                script_now = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
                st_now = resolve_script_structure(script_now, profile)
                affected_anchors: list[str] = []
                for p_i in range(min_para_num, len(st_now["paragraphs"]) + 1):
                    for a_sid in (st_now["para_to_anchors"].get(p_i) or []):
                        if a_sid not in affected_anchors:
                            affected_anchors.append(a_sid)
                extra_anchors = [s for s in affected_anchors if s not in patch_segs]
                if not allow_overflow_recompute:
                    _rollback()
                    raise ReworkOverflowError(
                        "新配音超出原时间槽安全变速上限，需重算后续露脸口型以避免音画错位",
                        overflow_details=overflows,
                        affected_anchors=affected_anchors,
                        est_extra_cost_cny=round(len(extra_anchors) * _estimate_anchor_lipsync_cost_cny(profile), 2),
                    )
                for s in affected_anchors:
                    if s not in patch_segs:
                        patch_segs.append(s)

        # 3.5 Standalone full-film offline Whisper subtitle realignment (when user requested realign_subtitles without audio reroll)
        if ms.get("realign_subtitles") and not audio_items:
            _emit("realign", "正在重新运行离线 Whisper 全片字幕对齐")
            from .runtime_paths import get_hf_cache_dir, strip_broken_socks_proxy_env

            whisper_py = profile["paths"]["venv_audio_python"]
            wh_script = pathlib.Path(__file__).resolve().parent / "whisper_align.py"
            env_wh = strip_broken_socks_proxy_env()
            hf_dir = get_hf_cache_dir()
            if hf_dir is not None:
                env_wh["HF_HOME"] = str(hf_dir)
            env_wh.setdefault("HF_HUB_OFFLINE", "1")
            env_wh.setdefault("CT2_VERBOSE", "0")
            subprocess.run([whisper_py, "-u", str(wh_script), "--run-dir", str(run_dir)], check=True, env=env_wh)

        # 4. Display-only subtitle overrides (ONLY for subtitle_only items; applied AFTER whisper re-align!)
        # Re-anchor sub_idx against latest subtitles_aligned.json so concurrent audio reroll NEVER shifts overrides onto wrong subtitles!
        latest_subs_path = run_dir / "subtitles_aligned.json"
        latest_subs = (
            (json.loads(latest_subs_path.read_text(encoding="utf-8")).get("subtitles") or [])
            if latest_subs_path.is_file()
            else []
        )

        def _relocate_sub_idx(orig_idx: int, seg_id_hint: str, old_text_hint: str) -> int | None:
            if not latest_subs:
                return orig_idx
            # Fast path: index still points to exact same card
            if 0 <= orig_idx < len(latest_subs):
                cur_c = latest_subs[orig_idx]
                if (not seg_id_hint or str(cur_c.get("seg_id") or "") == seg_id_hint) and (
                    not old_text_hint or str(cur_c.get("text") or "") == old_text_hint
                ):
                    return orig_idx
            # Search within target seg_id first
            if seg_id_hint:
                for cand_i, cand_c in enumerate(latest_subs):
                    if str(cand_c.get("seg_id") or "") == seg_id_hint and old_text_hint and str(cand_c.get("text") or "") == old_text_hint:
                        return cand_i
            # Fallback: exact old_text anywhere (preferring closest to orig_idx)
            if old_text_hint:
                matches = [cand_i for cand_i, cand_c in enumerate(latest_subs) if str(cand_c.get("text") or "") == old_text_hint]
                if matches:
                    matches.sort(key=lambda ci: abs(ci - orig_idx))
                    return matches[0]
            return None if (audio_items or ms.get("realign_subtitles")) else orig_idx

        ov_path = run_dir / "subtitle_overrides.json"
        sub_items = [
            x
            for x in exec_items
            if x["action"] == "edit_subtitle"
            and ((x.get("params") or {}).get("edit_scope") in (None, "subtitle_only"))
        ]
        # Also remap pre-existing subtitle_overrides.json whenever subtitles_aligned.json changed length
        if ov_path.is_file() and (audio_items or ms.get("realign_subtitles")):
            try:
                old_ov_doc = json.loads(ov_path.read_text(encoding="utf-8"))
                remapped_old: dict[int, dict[str, Any]] = {}
                for it_ov in old_ov_doc.get("items") or []:
                    new_i = _relocate_sub_idx(
                        int(it_ov.get("sub_idx", -1)),
                        str(it_ov.get("seg_id") or ""),
                        str(it_ov.get("old_text") or ""),
                    )
                    if new_i is not None:
                        remapped_old[new_i] = {**it_ov, "sub_idx": new_i}
                old_ov_doc["items"] = [remapped_old[k] for k in sorted(remapped_old)]
                atomic_write_json(ov_path, old_ov_doc)
            except Exception:
                pass

        if sub_items:
            _emit("subtitle", f"正在应用 {len(sub_items)} 处字幕修正")
            ov_doc = json.loads(ov_path.read_text(encoding="utf-8")) if ov_path.is_file() else {"items": []}
            existing_by_idx = {int(i["sub_idx"]): i for i in ov_doc.get("items") or []}
            for si in sub_items:
                p = si["params"]
                ovs = p.get("sub_overrides") or (
                    [{"sub_idx": int(p["sub_idx"]), "seg_id": p.get("seg_id") or si.get("seg_id"), "old_text": p["old_text"], "new_text": p["new_text"]}]
                    if p.get("sub_idx") is not None
                    else []
                )
                for ov in ovs:
                    orig_i = int(ov["sub_idx"])
                    seg_hint = str(ov.get("seg_id") or p.get("seg_id") or si.get("seg_id") or "")
                    reloc_i = _relocate_sub_idx(orig_i, seg_hint, str(ov.get("old_text") or ""))
                    if reloc_i is None:
                        continue
                    existing_by_idx[reloc_i] = {
                        "sub_idx": reloc_i,
                        "seg_id": seg_hint or (str(latest_subs[reloc_i].get("seg_id") or "") if 0 <= reloc_i < len(latest_subs) else ""),
                        "old_text": ov["old_text"],
                        "new_text": ov["new_text"],
                        "updated_at": utc_now_iso(),
                    }
            ov_doc["items"] = [existing_by_idx[k] for k in sorted(existing_by_idx)]
            atomic_write_json(ov_path, ov_doc)

        # 5. Merged lipsync patch (single pass over all affected anchor segs)
        if patch_segs:
            _emit("lipsync", f"正在局部补做人物口型（{len(patch_segs)} 段）")
            run_lipsync_step(run_dir, profile, patch_segs=patch_segs)

        # 5.5 Whole-segment deletions (¥0 audio/timeline snip + downstream shift; zero lipsync recompute!)
        delete_segs = list(ms.get("delete_segs") or [])
        if delete_segs:
            _emit("delete_segment", f"正在裁剪 {len(delete_segs)} 处整句并前移时间轴")
            _apply_delete_segments(run_dir, delete_segs, profile)

        # 6. SINGLE render + full-film QA (NEVER auto-export to Desktop!)
        _emit("render", "正在合成新版本并进行全片质检")
        verify = run_render_step(run_dir, profile, export_dir=None, force=True)
        if not verify.get("pass"):
            raise RuntimeError(f"新版本全片质检未通过，已自动保留上一版本 v{prev_ver}：{'; '.join(verify.get('hard_warnings') or [])}")

        # 7. Promote to versions/v(N+1) ONLY after verify pass!
        rework_meta = {
            "version": f"v{next_ver}",
            "items": exec_items,
            "unsupported_items": plan.get("unsupported_items") or [],
            "time_lock_caveats": time_lock_caveats,
            "est_cost_cny": plan.get("est_cost_cny", 0.0),
            "created_at": utc_now_iso(),
        }
        snapshot_current_to_version(run_dir, next_ver, rework_summary=rework_meta, overwrite=True)

        def _mut(st: dict[str, Any]) -> None:
            st["video_version"] = next_ver
            st["review_status"] = "video_pending"
            st["approved_video_version"] = None
            st["approved_at"] = None
            st["active_job"] = None
            st["error_info"] = None
            st.setdefault("rework_history", []).append(rework_meta)

        update_state_atomic(run_dir, _mut)
        shutil.rmtree(rollback_dir, ignore_errors=True)
        return {
            "ok": True,
            "new_version": f"v{next_ver}",
            "version_num": next_ver,
            "verify": verify,
            "time_lock_caveats": time_lock_caveats,
        }
    except ReworkOverflowError:
        shutil.rmtree(rollback_dir, ignore_errors=True)
        raise
    except Exception:
        _rollback()
        shutil.rmtree(rollback_dir, ignore_errors=True)
        raise
