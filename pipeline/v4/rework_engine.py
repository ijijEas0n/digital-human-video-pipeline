#!/usr/bin/env python3
"""Consolidated Rework Engine: Whitelisted DeepSeek Intent Compiler + Validator + Time-Locked Orchestrator."""
from __future__ import annotations

import copy
import json
import pathlib
import re
import shutil
import uuid
from typing import Any

from .broll_manager import _render_broll_preview_grid, load_broll_index
from .common import (
    atomic_write_json,
    load_profile,
    read_state_readonly,
    update_state_atomic,
    utc_now_iso,
)
from .deepseek_client import chat_json
from .step_audio import run_audio_step
from .step_lipsync import run_lipsync_step
from .step_render import run_render_step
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
    "reroll_audio",
    "patch_lipsync",
    "realign_subtitles",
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

    # Locate segment
    seg_id = None
    for sid, tm in seg_timings.items():
        if float(tm["start"]) <= t <= float(tm["end"]) + 0.05:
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

    # Locate paragraph 1..5
    para_idx = None
    para_specs = profile["structure"]["paragraphs"]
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
        # Nearest subtitle within 0.45s
        best_i, best_d = None, 999.0
        for i, s in enumerate(subtitles):
            d = min(abs(t - float(s["start"])), abs(t - float(s["end"])))
            if d < best_d:
                best_d, best_i = d, i
        if best_i is not None and best_d <= 0.45:
            sub_idx = best_i
            sub_text = str(subtitles[best_i].get("text") or "")

    # Locate B-roll shot index (only if t falls inside a broll visual window)
    shot_idx = None
    shot_detail = None
    details = broll_plan.get("details") or []
    visuals = broll_plan.get("visuals") or []
    for i, vis in enumerate(visuals):
        if float(vis["start"]) <= t <= float(vis["end"]) + 0.05:
            shot_idx = i
            shot_detail = details[i] if i < len(details) else vis
            break

    avatar_segs = set(profile["structure"]["avatar_segs"])
    cta_seg = profile["structure"]["cta_seg"]
    is_avatar = (seg_id in avatar_segs or seg_id == cta_seg) and (shot_idx is None)
    seg_obj = next((s for s in ((bundle.get("script") or {}).get("segments") or []) if s.get("id") == seg_id), {})

    return {
        "valid": True,
        "time_sec": round(t, 2),
        "seg_id": seg_id,
        "seg_text": str(seg_obj.get("text") or ""),
        "para_idx": para_idx,
        "sub_idx": sub_idx,
        "sub_text": sub_text,
        "shot_idx": shot_idx,
        "shot_detail": shot_detail,
        "is_avatar": is_avatar,
        "is_lipsync_anchor": seg_id in avatar_segs,
        "applicable_quick_actions": (
            ["reroll_audio", "edit_subtitle", "patch_lipsync"]
            if is_avatar and seg_id in avatar_segs
            else (["reroll_audio", "edit_subtitle"] if is_avatar else ["swap_broll", "reroll_audio", "edit_subtitle"])
        ),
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

    # All other actions require valid timestamp localization (NEVER fallback to seg_01!)
    loc = locate_at_time(t_sec, bundle, profile)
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

    if action == "edit_subtitle":
        sub_idx = params.get("sub_idx")
        if sub_idx is None:
            sub_idx = loc["sub_idx"]
        subs = (bundle.get("subtitles_aligned") or {}).get("subtitles") or []
        if sub_idx is None or not (0 <= int(sub_idx) < len(subs)):
            return {
                "id": item_id,
                "kind": "need_clarification",
                "time_sec": loc["time_sec"],
                "label": "未命中字幕条",
                "question": "当前位置没有对应字幕，请点击具体字幕句子后再改",
                "options": ["重选句子"],
                "status": "need_clarification",
            }
        sub_idx = int(sub_idx)
        orig_text = str(subs[sub_idx].get("text") or "")
        find_text = str(params.get("find_text") or "").strip()
        replace_text = str(params.get("replace_text") or "").strip()
        new_text = str(params.get("new_text") or "").strip()

        # Phase 0C catch #2: verify find_text ACTUALLY exists in target subtitle!
        if find_text:
            if find_text not in orig_text:
                return {
                    "id": item_id,
                    "kind": "need_clarification",
                    "time_sec": loc["time_sec"],
                    "label": f"未在当前字幕找到「{find_text}」",
                    "question": f"该位置实际字幕为「{orig_text}」，未包含「{find_text}」，请确认想改哪几个字",
                    "options": ["直接编辑整句字幕"],
                    "status": "need_clarification",
                }
            new_text = orig_text.replace(find_text, replace_text, 1)
        if not new_text or new_text == orig_text:
            return {
                "id": item_id,
                "kind": "need_clarification",
                "time_sec": loc["time_sec"],
                "label": "字幕未填写新文字",
                "question": f"当前字幕为「{orig_text}」，请填写修正后的文字",
                "options": ["填入正确字幕"],
                "status": "need_clarification",
            }

        # Check if edit is large wording change vs small typo fix
        len_diff = abs(len(new_text) - len(orig_text))
        warns = []
        if len_diff > 4:
            warns.append("改动字数较多，可能与当前口播语音不一致；若需同步改口播声音请同时勾选「声音不对」")

        return {
            "id": item_id,
            "kind": "executable",
            "action": "edit_subtitle",
            "time_sec": loc["time_sec"],
            "seg_id": loc["seg_id"],
            "label": f"改字幕 → {new_text}",
            "params": {
                "sub_idx": sub_idx,
                "old_text": orig_text,
                "new_text": new_text,
                "find_text": find_text or None,
                "replace_text": replace_text or None,
            },
            "scope_desc": "仅修正显示字幕覆盖层（不改动已锁定的审定稿与配音）",
            "est_cost_cny": 0.0,
            "warnings": warns,
        }

    if action == "reroll_audio":
        para_idx = params.get("para_idx") or loc["para_idx"]
        if para_idx is None or not (1 <= int(para_idx) <= 5):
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
        anchor_segs = profile["structure"]["avatar_segs"]
        anchor_seg = anchor_segs[para_idx - 1]
        warns = [clamp_warn] if clamp_warn else []
        tier_zh = {"slow": "偏慢", "normal": "标准", "fast": "偏快"}.get(tier_name, "标准")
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
            },
            "scope_desc": f"仅重配第 {para_idx} 段并重做本段露脸锚点（其余段锁位保留）",
            "est_cost_cny": 0.22,
            "warnings": warns,
        }

    if action == "patch_lipsync":
        avatar_segs = set(profile["structure"]["avatar_segs"])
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
        return {
            "id": item_id,
            "kind": "executable",
            "action": "patch_lipsync",
            "time_sec": loc["time_sec"],
            "seg_id": target_seg,
            "label": f"重做露脸口型（{loc['time_sec']:.0f}s）",
            "params": {"seg_id": target_seg},
            "scope_desc": "仅重做本段人物露脸口型（保留其他片段与配音）",
            "est_cost_cny": 0.18,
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
) -> dict[str, Any]:
    """Use DeepSeek to compile natural-language feedback into whitelisted actions, then strictly validate in Python."""
    note = note.strip()
    if not note:
        raise ValueError("请输入修改意见")

    loc = locate_at_time(time_sec, bundle, profile)
    title_obj = (bundle.get("script") or {}).get("title_recommended") or {}
    subs = (bundle.get("subtitles_aligned") or {}).get("subtitles") or []
    sub_preview = "\n".join(
        f"  [{i}] {s['start']:.1f}-{s['end']:.1f}s: {s['text']}"
        for i, s in enumerate(subs[:50])
    )
    loc_summary = (
        f"当前播放位置 {loc['time_sec']}s | 句子 {loc['seg_id']}（第{loc['para_idx']}段，{'出镜' if loc['is_avatar'] else '空镜'}）"
        f" | 当前字幕[{loc['sub_idx']}]: 「{loc['sub_text']}」 | 空镜槽: {loc['shot_idx']}"
        if loc["valid"]
        else f"未提供有效播放位置（{loc['error']}）"
    )

    prompt = f"""你是短视频成片返工编译器。请把运营的【自然语言修改意见】拆解为严格的 JSON 结构化清单。

【允许的白名单动作（只能选以下 6 种，严禁自造动作）】
1. `swap_broll`: 换空镜画面。params: `{{"query_tags": ["校园","教学楼"]}}`
2. `edit_subtitle`: 修正显示字幕错字。params: `{{"find_text": "原字幕中真实存在的词", "replace_text": "替换词"}}` 或 `{{"new_text": "整句新字幕"}}`
3. `edit_title`: 修改画面顶部主副标题文字。params: `{{"line1": "新主标题", "line2": "新副标题"}}`（仅改标题文字时严禁映射到 reroll_audio！）
4. `reroll_audio`: 重配某段声音/调语速/改读音。params: `{{"speed_tier": "slow|normal|fast", "pron_overrides": {{"原词": "读法"}}}}`（语速只能填 slow/normal/fast 枚举！）
5. `patch_lipsync`: 重做当前露脸段人物口型。params: `{{}}`
6. `realign_subtitles`: 全片字幕整体不同步时重跑离线对齐。params: `{{}}`

【边界规则】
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

    raw_res, meta = chat_fn([{"role": "user", "content": prompt}], model=model, max_tokens=4096)
    raw_items = (raw_res or {}).get("items") or []
    if not raw_items:
        raw_items = [{
            "kind": "need_clarification",
            "time_sec": time_sec,
            "label": note[:24],
            "question": "没完全听懂这句要改哪里，请直接点选问题类型",
            "options": ["画面不搭", "声音不对", "字幕错字"],
        }]

    validated = []
    for it in raw_items:
        if it.get("time_sec") is None and time_sec is not None:
            it["time_sec"] = time_sec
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

    # Deduplicate & merge by target slot
    title_edit: dict[str, Any] | None = None
    subtitle_style_edit: dict[str, Any] | None = None
    audio_mix_edit: dict[str, Any] | None = None
    disclaimer_edit: dict[str, Any] | None = None
    broll_by_shot: dict[int, dict[str, Any]] = {}
    audio_by_para: dict[int, dict[str, Any]] = {}
    sub_by_idx: dict[int, dict[str, Any]] = {}
    lipsync_segs: dict[str, dict[str, Any]] = {}
    realign = False

    for x in raw_exec:
        act = x["action"]
        p = x["params"]
        if act == "edit_title":
            title_edit = x
        elif act == "edit_subtitle_style":
            subtitle_style_edit = x
        elif act == "edit_audio_mix":
            audio_mix_edit = x
        elif act == "edit_disclaimer":
            disclaimer_edit = x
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
        elif act == "edit_subtitle":
            sub_by_idx[int(p["sub_idx"])] = x
        elif act == "patch_lipsync":
            lipsync_segs[str(p["seg_id"])] = x
        elif act == "realign_subtitles":
            realign = True

    # Any rerolled audio paragraph implies patching its corresponding avatar anchor (deduped with explicit patch_lipsync!)
    anchor_segs = profile["structure"]["avatar_segs"]
    merged_lipsync_set = set(lipsync_segs.keys())
    for pidx in audio_by_para:
        merged_lipsync_set.add(anchor_segs[pidx - 1])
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
    for k in sorted(broll_by_shot):
        ordered_exec.append(broll_by_shot[k])
    for k in sorted(audio_by_para):
        ordered_exec.append(audio_by_para[k])
    for k in sorted(sub_by_idx):
        ordered_exec.append(sub_by_idx[k])
    for s in merged_lipsync_list:
        if s in lipsync_segs and all(anchor_segs[pidx - 1] != s for pidx in audio_by_para):
            ordered_exec.append(lipsync_segs[s])
    if realign and not audio_by_para:
        ordered_exec.append({
            "id": "rw_realign",
            "kind": "executable",
            "action": "realign_subtitles",
            "label": "全片重新离线对齐字幕",
            "params": {},
            "est_cost_cny": 0.0,
        })

    # Accurate merged cost estimate (no double counting of lipsync when audio + lipsync target same paragraph)
    est_tts = round(len(audio_by_para) * 0.03, 3)
    est_lipsync = round(len(merged_lipsync_list) * 0.18, 3)
    est_total = round(est_tts + est_lipsync, 3)
    confirm_thr = float((settings.get("budgets") or {}).get("rework_confirm_threshold_cny", 1.0))

    return {
        "executable_items": ordered_exec,
        "unsupported_items": unsupported,
        "clarification_items": clarifications,
        "merged_summary": {
            "edit_title": title_edit["params"] if title_edit else None,
            "edit_subtitle_style": subtitle_style_edit["params"] if subtitle_style_edit else None,
            "edit_audio_mix": audio_mix_edit["params"] if audio_mix_edit else None,
            "edit_disclaimer": disclaimer_edit["params"] if disclaimer_edit else None,
            "swap_broll_shots": sorted(broll_by_shot.keys()),
            "reroll_audio_paras": sorted(audio_by_para.keys()),
            "edit_subtitle_indices": sorted(sub_by_idx.keys()),
            "patch_lipsync_segs": merged_lipsync_list,
            "realign_subtitles": realign or bool(audio_by_para),
            "render_count": 1 if ordered_exec else 0,
        },
        "est_cost_cny": est_total,
        "needs_budget_confirm": est_total >= confirm_thr,
        "budget_confirm_threshold_cny": confirm_thr,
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
        "subtitles_aligned.json",
        "subtitle_overrides.json",
        "subtitle_style.json",
        "audio_mix.json",
        "disclaimer.json",
        "audio_qa.json",
        "avatar_synced.mp4",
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
    if (run_dir / "tts_paras").is_dir():
        shutil.copytree(run_dir / "tts_paras", rollback_dir / "tts_paras")

    def _rollback() -> None:
        for fn in mutable_files:
            bk = rollback_dir / fn
            dst = run_dir / fn
            if bk.is_file():
                shutil.copy2(bk, dst)
        if (rollback_dir / "tts_paras").is_dir():
            if (run_dir / "tts_paras").is_dir():
                shutil.rmtree(run_dir / "tts_paras")
            shutil.copytree(rollback_dir / "tts_paras", run_dir / "tts_paras")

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
                anchor_segs = profile["structure"]["avatar_segs"]
                affected_anchors = anchor_segs[min_para_num - 1 :]
                extra_anchors = [s for s in affected_anchors if s not in patch_segs]
                if not allow_overflow_recompute:
                    _rollback()
                    raise ReworkOverflowError(
                        "新配音超出原时间槽安全变速上限，需重算后续露脸口型以避免音画错位",
                        overflow_details=overflows,
                        affected_anchors=affected_anchors,
                        est_extra_cost_cny=round(len(extra_anchors) * 0.18, 2),
                    )
                for s in affected_anchors:
                    if s not in patch_segs:
                        patch_segs.append(s)

        # 4. Display-only subtitle overrides (applied AFTER whisper re-align so re-align never wipes user typo fixes!)
        sub_items = [x for x in exec_items if x["action"] == "edit_subtitle"]
        if sub_items:
            _emit("subtitle", f"正在应用 {len(sub_items)} 处字幕修正")
            ov_path = run_dir / "subtitle_overrides.json"
            ov_doc = json.loads(ov_path.read_text(encoding="utf-8")) if ov_path.is_file() else {"items": []}
            existing_by_idx = {int(i["sub_idx"]): i for i in ov_doc.get("items") or []}
            for si in sub_items:
                idx = int(si["params"]["sub_idx"])
                existing_by_idx[idx] = {
                    "sub_idx": idx,
                    "old_text": si["params"]["old_text"],
                    "new_text": si["params"]["new_text"],
                    "updated_at": utc_now_iso(),
                }
            ov_doc["items"] = [existing_by_idx[k] for k in sorted(existing_by_idx)]
            atomic_write_json(ov_path, ov_doc)

        # 5. Merged lipsync patch (single pass over all affected anchor segs)
        if patch_segs:
            _emit("lipsync", f"正在局部补做人物口型（{len(patch_segs)} 段）")
            run_lipsync_step(run_dir, profile, patch_segs=patch_segs)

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
