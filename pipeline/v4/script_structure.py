#!/usr/bin/env python3
"""Unified dynamic script structure & duration-tier contract (100% backward compatible with v4.2 14-seg runs)."""
from __future__ import annotations

import math
import re
from typing import Any

VALID_VISUAL_TYPES = ("avatar", "avatar_pip", "broll_full", "info_card", "cta")
LIPSYNC_VISUAL_TYPES = ("avatar", "avatar_pip")
VALID_CARD_TEMPLATES = ("bullet_points", "compare_table", "metric_callout", "timeline_steps")

DEFAULT_DURATION_TIERS: dict[str, dict[str, Any]] = {
    "short": {
        "id": "short",
        "label": "短片 (~75秒)",
        "target_duration_sec": 75,
        "duration_range_sec": [60, 95],
        "prompt_chars_range": [375, 435],
        "strict_chars_range": [340, 475],
        "safe_chars_range": [260, 620],
        "seg_count_range": [14, 14],
        "para_count_range": [5, 5],
        "chapter_count_range": [0, 0],
        "target_avatar_ratio": 0.38,
        "avatar_ratio_range": [0.28, 0.50],
        "max_consecutive_lipsync_segs": 2,
        "max_pip_segs": 0,
        "info_card_ratio_range": [0.0, 0.15],
        "shots_per_broll_seg": 2,
        "min_source_chars": 500,
        "recommended_source_chars": 750,
        "title_hold_sec": None,
        "enable_chapter_bar": False,
        "default_speed_cycle": [1.09, 1.10, 1.09, 1.10, 1.08],
    },
    "medium": {
        "id": "medium",
        "label": "中视频 (2–3分钟)",
        "target_duration_sec": 150,
        "duration_range_sec": [115, 195],
        "prompt_chars_range": [720, 980],
        "strict_chars_range": [600, 1120],
        "safe_chars_range": [520, 1280],
        "seg_count_range": [20, 34],
        "para_count_range": [7, 12],
        "chapter_count_range": [3, 4],
        "target_avatar_ratio": 0.30,
        "avatar_ratio_range": [0.22, 0.40],
        "max_consecutive_lipsync_segs": 2,
        "max_pip_segs": 2,
        "info_card_ratio_range": [0.12, 0.32],
        "shots_per_broll_seg": 2,
        "min_source_chars": 1000,
        "recommended_source_chars": 1500,
        "title_hold_sec": 9.0,
        "enable_chapter_bar": True,
        "default_speed_cycle": [1.09, 1.10, 1.09, 1.10, 1.09, 1.08],
    },
    "long": {
        "id": "long",
        "label": "长口播 (4–6分钟)",
        "target_duration_sec": 300,
        "duration_range_sec": [230, 380],
        "prompt_chars_range": [1400, 1900],
        "strict_chars_range": [1200, 2150],
        "safe_chars_range": [1050, 2400],
        "seg_count_range": [38, 62],
        "para_count_range": [13, 21],
        "chapter_count_range": [4, 6],
        "target_avatar_ratio": 0.25,
        "avatar_ratio_range": [0.18, 0.34],
        "max_consecutive_lipsync_segs": 2,
        "max_pip_segs": 4,
        "info_card_ratio_range": [0.18, 0.36],
        "shots_per_broll_seg": 2,
        "min_source_chars": 2100,
        "recommended_source_chars": 3000,
        "title_hold_sec": 9.0,
        "enable_chapter_bar": True,
        "default_speed_cycle": [1.09, 1.10, 1.09, 1.10, 1.09, 1.08],
    },
}


def normalize_duration_tier(raw: str | None) -> str:
    val = str(raw or "").strip().lower()
    if val in ("short", "短", "短片", "75s"):
        return "short"
    if val in ("medium", "mid", "中", "中视频", "2-3min", "150s"):
        return "medium"
    if val in ("long", "长", "长口播", "深度", "4-6min", "300s"):
        return "long"
    return "short"


def get_tier_spec(tier: str | None, profile: dict[str, Any] | None = None) -> dict[str, Any]:
    tid = normalize_duration_tier(tier)
    spec = dict(DEFAULT_DURATION_TIERS[tid])
    prof_tiers = (profile or {}).get("duration_tiers") or {}
    if isinstance(prof_tiers.get(tid), dict):
        spec.update(prof_tiers[tid])
    return spec


def count_spoken_chars(text: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z]", text or ""))


def _is_legacy_v4_script(script: dict[str, Any]) -> bool:
    """Detect whether script.json is a legacy 14-segment v4.2 script without embedded paragraphs."""
    segs = script.get("segments") or []
    if script.get("paragraphs") or script.get("chapters"):
        return False
    tier = script.get("duration_tier")
    if tier and normalize_duration_tier(tier) != "short":
        return False
    return len(segs) == 14 and all(s.get("id") == f"seg_{i:02d}" for i, s in enumerate(segs, start=1))


def _auto_group_paragraphs(
    segs: list[dict[str, Any]],
    speed_cycle: list[float],
    cta_seg: str | None,
) -> list[dict[str, Any]]:
    """Deterministically group dynamic segments into ~3-segment paragraphs (ending CTA grouped with last para)."""
    n = len(segs)
    if n == 0:
        return []
    seg_ids = [str(s["id"]) for s in segs]
    paras: list[dict[str, Any]] = []
    idx = 0
    p_num = 1
    while idx < n:
        rem = n - idx
        if rem <= 4 and (cta_seg and seg_ids[-1] == cta_seg):
            if rem == 4:
                take = 2
            else:
                take = rem
        elif rem == 4:
            take = 2
        else:
            take = min(3, rem)
        chunk = seg_ids[idx : idx + take]
        sp = speed_cycle[(p_num - 1) % len(speed_cycle)]
        if idx + take >= n:
            sp = min(sp, 1.08)
        paras.append({
            "para_id": f"para_{p_num:02d}",
            "chapter_id": None,
            "seg_ids": chunk,
            "speed": float(sp),
        })
        idx += take
        p_num += 1
    return paras


def resolve_script_structure(
    script: dict[str, Any],
    profile: dict[str, Any],
) -> dict[str, Any]:
    """Resolve authoritative segments, paragraphs, chapters, anchors, and visual buckets for v4.2 & v5.0 scripts."""
    segs = list(script.get("segments") or [])
    seg_ids = [str(s.get("id") or f"seg_{i:02d}") for i, s in enumerate(segs, start=1)]
    seg_by_id = {str(s.get("id") or f"seg_{i:02d}"): s for i, s in enumerate(segs, start=1)}

    legacy_v4 = _is_legacy_v4_script(script)
    tier = "short" if legacy_v4 else normalize_duration_tier(script.get("duration_tier") or _infer_tier_from_seg_count(len(segs)))
    tier_spec = get_tier_spec(tier, profile)
    prof_struct = profile.get("structure") or {}

    # 1. Identify CTA segment (always last segment if marked cta, or legacy seg_14)
    cta_seg: str | None = None
    if legacy_v4:
        cta_seg = str(prof_struct.get("cta_seg") or "seg_14")
    else:
        for s in reversed(segs):
            if s.get("visual_type") == "cta":
                cta_seg = str(s.get("id"))
                break
        if cta_seg is None and seg_ids:
            last_s = seg_by_id[seg_ids[-1]]
            if last_s.get("guide_text") or last_s.get("visual_type") == "avatar":
                cta_seg = seg_ids[-1]

    # 2. Classify segments by visual_type (strictly preserving v4.2 behavior on legacy runs)
    avatar_segs: list[str] = []
    pip_segs: list[str] = []
    broll_segs: list[str] = []
    info_card_segs: list[str] = []

    if legacy_v4:
        avatar_segs = list(prof_struct.get("avatar_segs") or ["seg_01", "seg_04", "seg_07", "seg_10", "seg_13"])
        broll_segs = list(prof_struct.get("broll_segs") or [
            "seg_02", "seg_03", "seg_05", "seg_06", "seg_08", "seg_09", "seg_11", "seg_12"
        ])
        for sid in seg_ids:
            vt = str(seg_by_id[sid].get("visual_type") or "")
            if vt == "info_card" and sid not in info_card_segs:
                info_card_segs.append(sid)
                if sid in broll_segs:
                    broll_segs.remove(sid)
            elif vt == "avatar_pip":
                pip_segs.append(sid)
                if sid not in avatar_segs and sid != cta_seg:
                    avatar_segs.append(sid)
    else:
        for sid in seg_ids:
            if sid == cta_seg:
                continue
            vt = str(seg_by_id[sid].get("visual_type") or "broll_full")
            if vt == "avatar":
                avatar_segs.append(sid)
            elif vt == "avatar_pip":
                avatar_segs.append(sid)
                pip_segs.append(sid)
            elif vt == "info_card":
                info_card_segs.append(sid)
            else:
                broll_segs.append(sid)

    # 3. Resolve paragraphs
    speed_cycle = list(tier_spec.get("default_speed_cycle") or [1.09, 1.10, 1.09, 1.10, 1.08])
    raw_paras = script.get("paragraphs")
    if legacy_v4 and prof_struct.get("paragraphs"):
        paragraphs = [
            {
                "para_id": str(p["para_id"]),
                "para_idx": idx,
                "chapter_id": None,
                "seg_ids": list(p["seg_ids"]),
                "speed": float(p.get("speed", 1.09)),
            }
            for idx, p in enumerate(prof_struct["paragraphs"], start=1)
        ]
    elif isinstance(raw_paras, list) and len(raw_paras) > 0:
        paragraphs = []
        for idx, p in enumerate(raw_paras, start=1):
            p_sids = [str(x) for x in (p.get("seg_ids") or []) if str(x) in seg_by_id]
            if not p_sids:
                continue
            paragraphs.append({
                "para_id": str(p.get("para_id") or f"para_{idx:02d}"),
                "para_idx": len(paragraphs) + 1,
                "chapter_id": p.get("chapter_id"),
                "seg_ids": p_sids,
                "speed": float(p.get("speed") or speed_cycle[(idx - 1) % len(speed_cycle)]),
            })
        if not paragraphs:
            paragraphs = [
                {**p, "para_idx": i}
                for i, p in enumerate(_auto_group_paragraphs(segs, speed_cycle, cta_seg), start=1)
            ]
    else:
        paragraphs = [
            {**p, "para_idx": i}
            for i, p in enumerate(_auto_group_paragraphs(segs, speed_cycle, cta_seg), start=1)
        ]

    # 4. Resolve chapters
    raw_chapters = script.get("chapters") or []
    para_by_id = {p["para_id"]: p for p in paragraphs}
    chapters: list[dict[str, Any]] = []
    if isinstance(raw_chapters, list) and len(raw_chapters) > 0:
        for idx, ch in enumerate(raw_chapters, start=1):
            if not isinstance(ch, dict):
                continue
            cid = str(ch.get("chapter_id") or f"ch_{idx:02d}")
            c_pids = [str(pid) for pid in (ch.get("para_ids") or []) if str(pid) in para_by_id]
            if not c_pids:
                c_pids = [p["para_id"] for p in paragraphs if p.get("chapter_id") == cid]
            c_sids: list[str] = []
            for pid in c_pids:
                para_by_id[pid]["chapter_id"] = cid
                c_sids.extend(para_by_id[pid]["seg_ids"])
            if not c_sids:
                continue
            label = str(ch.get("label") or ch.get("short_label") or ch.get("title") or f"部分{idx}").strip()[:10]
            title = str(ch.get("title") or label).strip()[:32]
            chapters.append({
                "chapter_id": cid,
                "chapter_idx": len(chapters) + 1,
                "label": label,
                "title": title,
                "para_ids": c_pids,
                "seg_ids": c_sids,
            })

    # 5. Build fast reverse lookup maps
    seg_to_para: dict[str, int] = {}
    seg_to_chapter: dict[str, str | None] = {}
    para_to_anchors: dict[int, list[str]] = {}
    avatar_set = set(avatar_segs)
    for p in paragraphs:
        pidx = int(p["para_idx"])
        p_anchors = [sid for sid in p["seg_ids"] if sid in avatar_set]
        para_to_anchors[pidx] = p_anchors
        for sid in p["seg_ids"]:
            seg_to_para[sid] = pidx
            seg_to_chapter[sid] = p.get("chapter_id")

    # 6. Dynamic title hold sec (None = keep title visible entire video, e.g. short tier)
    raw_hold = script.get("title_hold_sec")
    enable_chapter_bar = bool(tier_spec.get("enable_chapter_bar")) and len(chapters) >= 2
    if raw_hold is not None:
        title_hold_sec: float | None = float(raw_hold) if float(raw_hold) > 0 else None
    elif enable_chapter_bar:
        title_hold_sec = float(tier_spec.get("title_hold_sec") or 9.0)
    else:
        title_hold_sec = None

    return {
        "schema_version": "v4.2" if legacy_v4 else str(script.get("schema_version") or "v5.0"),
        "is_legacy_v4": legacy_v4,
        "duration_tier": tier,
        "tier_spec": tier_spec,
        "seg_ids": seg_ids,
        "paragraphs": paragraphs,
        "chapters": chapters,
        "avatar_segs": avatar_segs,
        "pip_segs": pip_segs,
        "broll_segs": broll_segs,
        "info_card_segs": info_card_segs,
        "cta_seg": cta_seg,
        "para_to_anchors": para_to_anchors,
        "seg_to_para": seg_to_para,
        "seg_to_chapter": seg_to_chapter,
        "enable_chapter_bar": enable_chapter_bar,
        "title_hold_sec": title_hold_sec,
    }


def _infer_tier_from_seg_count(n_segs: int) -> str:
    if n_segs >= 36:
        return "long"
    if n_segs >= 18:
        return "medium"
    return "short"


def estimate_material_capacity(
    evidence_chars: int,
    core_points_count: int = 0,
    target_tier: str = "short",
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assess whether raw livestream verbatim quotes are thick enough for target duration tier without padding."""
    tid = normalize_duration_tier(target_tier)
    spec = get_tier_spec(tid, profile)
    min_c = int(spec.get("min_source_chars", 500))
    rec_c = int(spec.get("recommended_source_chars", 750))

    # Determine highest comfortably supported tier
    long_spec = get_tier_spec("long", profile)
    med_spec = get_tier_spec("medium", profile)
    if evidence_chars >= int(long_spec["recommended_source_chars"]):
        recommended_tier = "long"
    elif evidence_chars >= int(med_spec["recommended_source_chars"]):
        recommended_tier = "medium"
    else:
        recommended_tier = "short"

    if evidence_chars >= rec_c:
        status = "sufficient"
        message = f"原话共 {evidence_chars} 字，内容厚度充足，可直接生成「{spec['label']}」且不注水。"
    elif evidence_chars >= min_c:
        status = "tight"
        if tid == "long":
            message = f"原话共 {evidence_chars} 字，做「{spec['label']}」偏紧凑（建议 ≥{rec_c} 字）；建议再勾 1–2 个相关母料合并，或改选「中视频 (2–3分钟)」。"
        elif tid == "medium":
            message = f"原话共 {evidence_chars} 字，做「{spec['label']}」略紧（建议 ≥{rec_c} 字）；可正常生成，或再合并 1 个相近母料让案例更厚。"
        else:
            message = f"原话共 {evidence_chars} 字，适合生成「{spec['label']}」。"
    else:
        status = "insufficient"
        if tid == "long":
            message = f"原话仅 {evidence_chars} 字，硬写 4–6 分钟（需 ≥{min_c} 字）会注水或偏离原话；强烈建议合并 2–3 个相关母料，或改选「{get_tier_spec(recommended_tier, profile)['label']}」。"
        elif tid == "medium":
            message = f"原话仅 {evidence_chars} 字，硬写 2–3 分钟（需 ≥{min_c} 字）偏单薄；建议勾选多个母料合写，或降档为「短片 (~75秒)」。"
        else:
            message = f"原话仅 {evidence_chars} 字，素材偏少，建议补充更多原话或合并母料。"

    return {
        "target_tier": tid,
        "target_label": spec["label"],
        "evidence_chars": int(evidence_chars),
        "core_points_count": int(core_points_count),
        "min_source_chars": min_c,
        "recommended_source_chars": rec_c,
        "status": status,
        "recommended_tier": recommended_tier,
        "recommended_label": get_tier_spec(recommended_tier, profile)["label"],
        "message": message,
    }


def estimate_production_metrics(
    script: dict[str, Any],
    profile: dict[str, Any],
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Predict duration, lipsync seconds, API cost, and wall-clock runtime before spending money."""
    st = resolve_script_structure(script, profile)
    segs = script.get("segments") or []
    seg_by_id = {str(s["id"]): s for s in segs}
    fps = int((profile.get("structure") or {}).get("fps", 25))
    pad_frames = int((profile.get("structure") or {}).get("pad_frames", 8))
    lipsync_provider = str(profile.get("lipsync_provider") or "wavespeed").strip().lower()
    if lipsync_provider == "wavespeed":
        ws_cfg = profile.get("wavespeed") or {}
        max_conc = max(1, int(ws_cfg.get("max_concurrent", 3)))
        usd_to_cny = float(ws_cfg.get("usd_to_cny", 7.25))
        ws_price_per_sec = float(ws_cfg.get("price_per_sec_usd", 0.01))
    else:
        max_conc = max(1, int((profile.get("runninghub") or {}).get("max_concurrent", 2)))
        usd_to_cny = 7.25
        ws_price_per_sec = 0.01

    total_chars = 0
    total_dur = 0.0
    lipsync_sec = 0.0
    ws_billed_sec = 0.0
    avatar_set = set(st["avatar_segs"])

    for s in segs:
        sid = str(s.get("id") or "")
        c = count_spoken_chars(str(s.get("text") or ""))
        total_chars += c
        dur = float(s.get("est_duration_sec") or max(1.8, round(c / 5.6, 2)))
        total_dur += dur
        if sid in avatar_set:
            seg_ls = dur + (2.0 * pad_frames / float(fps))
            lipsync_sec += seg_ls
            ws_billed_sec += max(3.0, math.ceil(seg_ls))

    # Add inter-paragraph silence gaps
    n_paras = len(st["paragraphs"])
    total_dur += max(0, n_paras - 1) * 0.16

    # MiniMax speech-2.8-hd bills ~2 usage_characters per Chinese character (~1.95x total_chars)
    est_tts_cny = round(total_chars * 1.95 / 1000.0 * 0.20, 4)
    if lipsync_provider == "wavespeed":
        est_lipsync_cny = round(ws_billed_sec * ws_price_per_sec * usd_to_cny, 4)
        ls_sec_per_vid_sec = 32.0
    else:
        est_lipsync_cny = round(lipsync_sec * 0.032, 4)
        ls_sec_per_vid_sec = 18.0
    est_total_cny = round(est_tts_cny + est_lipsync_cny, 3)

    # Wall clock estimate: audio + whisper + cloud lipsync(parallel chunks) + parallel render
    audio_min = max(0.3, (n_paras * 2.5 + total_dur * 0.13) / 60.0)
    rh_min = (lipsync_sec * ls_sec_per_vid_sec / float(max_conc)) / 60.0
    render_min = max(0.3, (total_dur * 0.28) / 60.0)
    est_wall_min = round(audio_min + rh_min + render_min, 1)

    budgets = (settings or {}).get("budgets") or {}
    single_cap = float(budgets.get("single_video_cap_cny", 5.0))
    exceeds_cap = est_total_cny > single_cap

    body_dur = max(1.0, total_dur - (float(seg_by_id.get(st["cta_seg"] or "", {}).get("est_duration_sec") or 5.0)))
    raw_avatar_sec = sum(
        float(seg_by_id[sid].get("est_duration_sec") or max(1.8, count_spoken_chars(seg_by_id[sid].get("text", "")) / 5.6))
        for sid in st["avatar_segs"]
        if sid in seg_by_id
    )

    return {
        "duration_tier": st["duration_tier"],
        "tier_label": st["tier_spec"]["label"],
        "spoken_chars": total_chars,
        "seg_count": len(segs),
        "para_count": n_paras,
        "chapter_count": len(st["chapters"]),
        "anchor_count": len(st["avatar_segs"]),
        "pip_count": len(st["pip_segs"]),
        "info_card_count": len(st["info_card_segs"]),
        "broll_seg_count": len(st["broll_segs"]),
        "est_duration_sec": round(total_dur, 1),
        "est_lipsync_sec": round(lipsync_sec, 1),
        "est_avatar_ratio": round(min(1.0, raw_avatar_sec / body_dur), 3),
        "est_tts_cny": round(est_tts_cny, 3),
        "est_lipsync_cny": round(est_lipsync_cny, 3),
        "est_total_cny": est_total_cny,
        "est_wall_min": est_wall_min,
        "single_video_cap_cny": single_cap,
        "exceeds_single_cap": exceeds_cap,
    }
