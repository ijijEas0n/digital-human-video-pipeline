#!/usr/bin/env python3
"""Step 4: Reusable B-roll asset library manager (merge-fresh / ingest / anti-dup semantic picker)."""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
from typing import Any

import cv2
import numpy as np

from .common import load_profile, set_step_status, utc_now_iso
from .script_structure import resolve_script_structure

# 10 visually vetted HD Mixkit real-footage clips from v4 (zero western faces / foreign landmarks)
VETTED_FRESH_METADATA = {
    "fresh_02_campus_21591.mp4": {
        "tags": ["校园", "教学楼", "学生", "学术", "保研", "大学"],
        "description": "高校现代校园建筑与绿荫环境实拍",
    },
    "fresh_05_interview_22857.mp4": {
        "tags": ["面试", "简历", "复试", "大厂", "导师", "实习", "职场"],
        "description": "面试与简历审核手部特写实拍",
    },
    "fresh_07_engineering_47266.mp4": {
        "tags": ["工科", "机械", "机械臂", "精密设备", "制造业", "北航", "专业"],
        "description": "精密工科机械臂与工业制造实拍",
    },
    "fresh_08_engineering_47267.mp4": {
        "tags": ["工科", "机械", "设备", "工程", "学院", "自动化"],
        "description": "现代工科机械设备运行特写实拍",
    },
    "fresh_09_electronics_47051.mp4": {
        "tags": ["电子", "芯片", "电路板", "工科", "硬件", "计算机", "自动化"],
        "description": "电子电路板与微电子芯片特写实拍",
    },
    "fresh_10_programming_41640.mp4": {
        "tags": ["代码", "编程", "算法", "人工智能", "计算机", "科研", "夜读", "屏幕"],
        "description": "屏幕编程敲代码与算法开发实拍",
    },
    "fresh_11_programming_46639.mp4": {
        "tags": ["代码", "论文", "科研", "电脑", "人工智能", "数据分析", "大厂"],
        "description": "深夜写代码与数据处理工作流实拍",
    },
    "fresh_12_research_45699.mp4": {
        "tags": ["科研", "实验室", "实验", "论文", "课题组", "显微镜", "学术"],
        "description": "高校科研实验台手套操作特写实拍",
    },
    "fresh_14_city_commute_1622.mp4": {
        "tags": ["城市", "地铁", "通勤", "北京", "大城市", "产业", "地域", "校区"],
        "description": "现代都市地铁进站与城市通勤实拍",
    },
    "fresh_18_library_study_50113.mp4": {
        "tags": ["图书馆", "学习", "备考", "书桌", "绩点", "自习", "笔记", "考研", "保研"],
        "description": "图书馆书桌阅读与学习笔记实拍",
    },
}

# Semantic keyword expansion so segment text naturally matches library tags
KEYWORD_SYNONYMS: dict[str, list[str]] = {
    "校园": ["学校", "本校", "名校", "985", "211", "高校", "大学", "本科", "校区"],
    "教学楼": ["学院", "院系", "保研", "招生"],
    "图书馆": ["学习", "绩点", "排名", "考研", "分数线", "六级", "挂科", "苦学", "自习", "书桌"],
    "实验室": ["科研", "课题组", "导师", "实验", "大佬", "教授"],
    "论文": ["科研", "成果", "SCI", "EI", "产出", "学术", "复试"],
    "代码": ["算法", "AI", "人工智能", "转码", "软件", "计算机", "深度学习", "开发"],
    "机械": ["工科", "土木", "交通", "硬件", "工程", "制造业", "北航"],
    "电子": ["芯片", "电路", "仪器", "自动化", "机器人", "交叉"],
    "面试": ["简历", "复试", "大厂", "实习", "薪资", "工作", "就业", "岗位"],
    "城市": ["北京", "上海", "大城市", "地域", "产业", "郊区", "异地", "通勤", "地铁"],
    "天际线": ["北京", "大城市", "产业", "发展", "大厂"],
    "报告厅": ["招生", "宣讲", "面试", "复试", "学院"],
}

PHOTO_MOTIONS = ["kenburns_in", "pan_left", "kenburns_out", "pan_right"]


def load_broll_index(profile: dict[str, Any]) -> list[dict[str, Any]]:
    idx_path = pathlib.Path(profile["paths"]["broll_index"])
    broll_dir = pathlib.Path(profile["paths"]["broll_dir"])
    if not idx_path.is_file():
        return []
    try:
        items = json.loads(idx_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        raw_f = str(it.get("file") or "").strip()
        if raw_f:
            fp = pathlib.Path(raw_f)
            if not fp.is_absolute():
                it = dict(it)
                it["file"] = str((broll_dir / fp).resolve())
        out.append(it)
    return out


def save_broll_index(profile: dict[str, Any], items: list[dict[str, Any]]) -> None:
    idx_path = pathlib.Path(profile["paths"]["broll_index"])
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = idx_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(idx_path)


def merge_vetted_fresh_into_index(profile: dict[str, Any]) -> int:
    broll_dir = pathlib.Path(profile["paths"]["broll_dir"])
    fresh_dir = broll_dir / "clips/videos_fresh"
    items = load_broll_index(profile)
    existing_ids = {x.get("id") for x in items}
    existing_files = {x.get("file") for x in items}

    added = 0
    for fname, meta in VETTED_FRESH_METADATA.items():
        fpath = fresh_dir / fname
        if not fpath.is_file():
            continue
        item_id = fname.replace(".mp4", "")
        if item_id in existing_ids or str(fpath) in existing_files:
            continue
        cap = cv2.VideoCapture(str(fpath))
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        nframes = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 125
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1080)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1366)
        cap.release()
        items.append({
            "id": item_id,
            "file": str(fpath),
            "type": "video",
            "prefer": True,
            "approved": True,
            "source_license": {
                "source": "Mixkit",
                "license": "Mixkit Stock Video Free License",
                "crop_mode": f"smart_crop_{w}x{h}",
            },
            "tags": meta["tags"],
            "school": "",
            "time_of_day": "通用",
            "resolution": f"{w}x{h}",
            "duration_sec": round(nframes / float(fps), 2),
            "fps": int(round(fps)),
            "quality_score": 5,
            "description": meta["description"],
            "cost_cny": 0.0,
        })
        added += 1

    if added > 0:
        save_broll_index(profile, items)
    print(f"[broll] Merged {added} vetted fresh videos into index.json (total={len(items)})", flush=True)
    return added


def ingest_asset(
    src_path: pathlib.Path,
    profile: dict[str, Any],
    tags: list[str],
    description: str,
    school: str = "",
    approve: bool = True,
    source_name: str = "Local/Custom",
) -> dict[str, Any]:
    """Standardize a raw video or image into 1080x1366 reusable pool and append to broll/index.json."""
    src_path = src_path.resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"Asset not found: {src_path}")

    broll_dir = pathlib.Path(profile["paths"]["broll_dir"])
    ext = src_path.suffix.lower()
    is_video = ext in (".mp4", ".mov", ".mkv", ".webm", ".m4v")
    items = load_broll_index(profile)
    existing_ids = {x["id"] for x in items}

    prefix = "custom_vid" if is_video else "custom_img"
    seq = 1
    while f"{prefix}_{seq:03d}" in existing_ids:
        seq += 1
    asset_id = f"{prefix}_{seq:03d}"

    if is_video:
        out_dir = broll_dir / "clips/custom"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"{asset_id}.mp4"
        vf = "fps=25,scale=1080:1366:force_original_aspect_ratio=increase,crop=1080:1366,setsar=1,format=yuv420p"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(src_path), "-t", "8", "-an", "-vf", vf,
             "-c:v", "libx264", "-preset", "medium", "-crf", "18", str(out_file)],
            check=True,
        )
        cap = cv2.VideoCapture(str(out_file))
        dur = round((cap.get(cv2.CAP_PROP_FRAME_COUNT) or 125) / (cap.get(cv2.CAP_PROP_FPS) or 25.0), 2)
        cap.release()
        entry = {
            "id": asset_id,
            "file": str(out_file),
            "type": "video",
            "prefer": bool(approve),
            "approved": bool(approve),
            "source_license": {"source": source_name, "original_file": src_path.name},
            "tags": tags,
            "school": school,
            "time_of_day": "通用",
            "resolution": "1080x1366",
            "duration_sec": dur,
            "fps": 25,
            "quality_score": 5 if approve else 3,
            "description": description,
            "ingested_at": utc_now_iso(),
            "cost_cny": 0.0,
        }
    else:
        out_dir = broll_dir / "images/custom"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"{asset_id}.jpg"
        vf = "scale=1080:1366:force_original_aspect_ratio=increase,crop=1080:1366"
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(src_path), "-vf", vf, "-q:v", "2", str(out_file)], check=True)
        entry = {
            "id": asset_id,
            "file": str(out_file),
            "type": "photo",
            "prefer": bool(approve),
            "approved": bool(approve),
            "source_license": {"source": source_name, "original_file": src_path.name},
            "tags": tags,
            "school": school,
            "time_of_day": "通用",
            "resolution": "1080x1366",
            "quality_score": 5 if approve else 3,
            "description": description,
            "ingested_at": utc_now_iso(),
            "cost_cny": 0.0,
        }

    items.append(entry)
    save_broll_index(profile, items)
    print(f"[broll ingest] Added {asset_id} ({entry['type']}, approved={approve}) -> {out_file}", flush=True)
    return entry


def load_usage_ledger(profile: dict[str, Any]) -> dict[str, Any]:
    p = pathlib.Path(profile["paths"]["broll_usage"])
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"history": []}  # list of {"topic_id": str, "used_at": iso, "asset_ids": [str]}


def save_usage_ledger(profile: dict[str, Any], ledger: dict[str, Any]) -> None:
    p = pathlib.Path(profile["paths"]["broll_usage"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")


def _extract_query_terms(seg: dict[str, Any]) -> set[str]:
    text = str(seg.get("text", ""))
    terms = set(seg.get("broll_tags") or [])
    for kw in (seg.get("highlight") or []):
        terms.add(str(kw))
    for canon_tag, syns in KEYWORD_SYNONYMS.items():
        if canon_tag in text or any(s in text for s in syns):
            terms.add(canon_tag)
    return terms


def _render_broll_preview_grid(selected: list[dict[str, Any]], out_jpg: pathlib.Path) -> None:
    if not selected:
        grid = np.zeros((342, 270 * 4, 3), dtype=np.uint8)
        cv2.imwrite(str(out_jpg), grid, [cv2.IMWRITE_JPEG_QUALITY, 86])
        return
    shown = selected[:24]
    cols = 4
    rows = max(1, (len(shown) + cols - 1) // cols)
    cw, ch = 270, 342
    grid = np.zeros((rows * ch, cols * cw, 3), dtype=np.uint8)
    for k, shot in enumerate(shown):
        src = shot["src"]
        frame = None
        if src.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
            frame = cv2.imread(src)
        else:
            cap = cv2.VideoCapture(src)
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            cap.set(cv2.CAP_PROP_POS_FRAMES, min(20, max(0, total // 3)))
            ret, fr = cap.read()
            cap.release()
            if ret:
                frame = fr
        if frame is None:
            frame = np.zeros((ch, cw, 3), dtype=np.uint8)
        thumb = cv2.resize(frame, (cw, ch), interpolation=cv2.INTER_AREA)
        cv2.rectangle(thumb, (0, 0), (cw, 36), (0, 0, 0), -1)
        prefix = "PIP " if shot.get("visual_type") == "broll_pip" else ""
        label = f"{prefix}{shot['seg_id']} | {shot['asset_id'][:15]}"
        cv2.putText(thumb, label, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (0, 235, 255), 1, cv2.LINE_AA)
        r, c = divmod(k, cols)
        grid[r * ch : (r + 1) * ch, c * cw : (c + 1) * cw] = thumb
    cv2.imwrite(str(out_jpg), grid, [cv2.IMWRITE_JPEG_QUALITY, 86])


def run_broll_step(
    run_dir: pathlib.Path,
    profile: dict[str, Any],
    commit_usage: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    plan_path = run_dir / "broll_plan.json"
    if not force and plan_path.is_file():
        print(f"[broll] broll_plan.json already exists in {run_dir.name}, skipping.", flush=True)
        return json.loads(plan_path.read_text(encoding="utf-8"))

    set_step_status(run_dir, "broll", "running")
    try:
        script = json.loads((run_dir / "script.json").read_text(encoding="utf-8"))
        aligned_path = run_dir / "subtitles_aligned.json"
        if aligned_path.is_file():
            seg_timings = json.loads(aligned_path.read_text(encoding="utf-8"))["seg_timings"]
        else:
            # Allow dry/preview planning before audio runs using est_duration_sec
            seg_timings = {}
            t = 0.0
            for s in script["segments"]:
                d = float(s.get("est_duration_sec", 5.5))
                seg_timings[s["id"]] = {"start": round(t, 3), "end": round(t + d, 3), "duration": d}
                t += d

        items = load_broll_index(profile)
        # Keep only existing, preferred real footage videos or photos (avoid pre-baked kenburns duplicates & unapproved AI)
        pool = [
            x for x in items
            if x.get("prefer", False)
            and x.get("type") in ("video", "photo")
            and pathlib.Path(x["file"]).is_file()
        ]
        if not pool:
            # Fallback to any existing video/photo in index so long videos never hard-crash on sparse libraries
            pool = [x for x in items if x.get("type") in ("video", "photo") and pathlib.Path(x["file"]).is_file()]
        if not pool:
            raise RuntimeError("B-roll pool is empty (0 existing files). Run merge-fresh or ingest assets first.")

        ledger = load_usage_ledger(profile)
        cooldown_n = int(profile["structure"].get("broll_cooldown_videos", 3))
        recent_entries = [h for h in ledger.get("history", []) if h.get("topic_id") != run_dir.name][-cooldown_n:]
        recent_penalty: dict[str, float] = {}
        for recency_idx, h in enumerate(recent_entries):
            pen = 25.0 + 10.0 * recency_idx
            for aid in h.get("asset_ids", []):
                recent_penalty[aid] = max(recent_penalty.get(aid, 0.0), pen)

        st = resolve_script_structure(script, profile)
        broll_set = set(st["broll_segs"])
        pip_set = set(st["pip_segs"])
        info_card_set = set(st["info_card_segs"])
        avatar_set = set(st["avatar_segs"]) | ({st["cta_seg"]} if st["cta_seg"] else set())
        default_shots_per_seg = int(st["tier_spec"].get("shots_per_broll_seg", profile["structure"].get("shots_per_broll_seg", 2)))
        seg_order = list(st["seg_ids"])
        seg_by_id = {s["id"]: s for s in script["segments"]}

        # Track per-asset usage count and last-used timestamp inside this video for graceful long-video fallback
        used_count_in_video: dict[str, int] = {}
        last_used_t_in_video: dict[str, float] = {}
        visuals: list[dict[str, Any]] = []
        chosen_details: list[dict[str, Any]] = []
        photo_motion_idx = 0
        video_count = 0
        reuse_fallback_count = 0

        # Dynamic video quota (~60-70% of planned shots)
        est_total_shots = len(broll_set) * default_shots_per_seg + len(pip_set)
        target_video_quota = max(6, int(round(est_total_shots * 0.68)))

        def _pick_candidates(q_terms: set[str], count: int, cur_t: float) -> list[dict[str, Any]]:
            nonlocal reuse_fallback_count
            picks: list[dict[str, Any]] = []
            picked_here: set[str] = set()
            for _ in range(count):
                # Level 1/2: unused in current video first (recent cooldown applied via score penalty)
                unused = [c for c in pool if used_count_in_video.get(c["id"], 0) == 0 and c["id"] not in picked_here]
                if unused:
                    candidates = unused
                    is_reuse = False
                else:
                    # Level 3 fallback: allow reuse for ultra-long videos, prioritizing assets unused for >= 90s
                    candidates = [c for c in pool if c["id"] not in picked_here] or list(pool)
                    is_reuse = True

                scored = []
                for cand in candidates:
                    cid = cand["id"]
                    c_tags = set(cand.get("tags") or [])
                    desc = str(cand.get("description", "")) + " " + str(cand.get("school", ""))
                    tag_hits = len(q_terms & c_tags)
                    desc_hits = sum(1 for qt in q_terms if qt in desc)
                    type_bonus = 2.2 if (cand["type"] == "video" and video_count < target_video_quota) else (0.8 if cand["type"] == "photo" else 0.3)
                    fresh_bonus = 0.6 if cid.startswith("fresh_") else 0.0
                    score = tag_hits * 3.0 + desc_hits * 1.5 + type_bonus + fresh_bonus + float(cand.get("quality_score", 4)) * 0.2
                    score -= recent_penalty.get(cid, 0.0)
                    if is_reuse:
                        u_cnt = used_count_in_video.get(cid, 0)
                        gap_sec = cur_t - last_used_t_in_video.get(cid, -999.0)
                        # Strongly penalize recent repeats (<90s) and higher repeat counts
                        score -= u_cnt * 40.0
                        if gap_sec < 90.0:
                            score -= (90.0 - gap_sec) * 0.8
                    scored.append((score, cand))

                scored.sort(key=lambda pair: (pair[0], pair[1]["id"]), reverse=True)
                best = scored[0][1]
                if is_reuse:
                    reuse_fallback_count += 1
                picked_here.add(best["id"])
                picks.append(best)
            return picks

        for idx, sid in enumerate(seg_order):
            if sid not in broll_set and sid not in pip_set:
                continue
            seg = seg_by_id[sid]
            q_terms = _extract_query_terms(seg)
            t0 = float(seg_timings[sid]["start"])
            t1 = float(seg_timings[sid]["end"])
            is_pip = sid in pip_set

            if not is_pip and idx + 1 < len(seg_order):
                next_sid = seg_order[idx + 1]
                next_start = float(seg_timings[next_sid]["start"])
                if next_sid not in avatar_set and next_sid not in info_card_set and next_start > t1:
                    t1 = next_start

            seg_dur = max(0.5, t1 - t0)
            if is_pip:
                shots_here = 1
            else:
                # Keep comfortable visual rhythm (~3-4.5s/shot; short segs <3.6s use 1 shot)
                shots_here = 1 if seg_dur < 3.6 else default_shots_per_seg

            picks = _pick_candidates(q_terms, shots_here, t0)
            step_t = seg_dur / float(shots_here)

            for j, pick in enumerate(picks):
                pid_asset = pick["id"]
                prev_uses = used_count_in_video.get(pid_asset, 0)
                used_count_in_video[pid_asset] = prev_uses + 1
                s_start = round(t0 + j * step_t, 3)
                s_end = round(t1 if j == shots_here - 1 else t0 + (j + 1) * step_t, 3)
                last_used_t_in_video[pid_asset] = s_end

                start_offset = 0.0
                if pick["type"] == "video":
                    motion = "none"
                    video_count += 1
                    if prev_uses > 0:
                        vid_dur = float(pick.get("duration_sec") or 6.0)
                        start_offset = round((prev_uses * 2.3) % max(1.0, vid_dur - 1.5), 2)
                else:
                    motion = PHOTO_MOTIONS[(photo_motion_idx + prev_uses) % len(PHOTO_MOTIONS)]
                    photo_motion_idx += 1

                vtype = "broll_pip" if is_pip else "broll_full"
                vis_entry: dict[str, Any] = {
                    "start": s_start,
                    "end": s_end,
                    "type": vtype,
                    "src": pick["file"],
                    "motion": motion,
                }
                if start_offset > 0.0:
                    vis_entry["start_offset"] = start_offset
                visuals.append(vis_entry)
                chosen_details.append({
                    "seg_id": sid,
                    "visual_type": vtype,
                    "asset_id": pid_asset,
                    "asset_type": pick["type"],
                    "src": pick["file"],
                    "motion": motion,
                    "start_offset": start_offset,
                    "reused_in_video": prev_uses > 0,
                    "start": s_start,
                    "end": s_end,
                    "tags": pick.get("tags") or [],
                    "description": pick.get("description", ""),
                    "query_terms": sorted(q_terms),
                })

        preview_jpg = run_dir / "broll_preview.jpg"
        _render_broll_preview_grid(chosen_details, preview_jpg)

        pip_shots = sum(1 for v in visuals if v.get("type") == "broll_pip")
        plan = {
            "topic_id": run_dir.name,
            "duration_tier": st["duration_tier"],
            "total_shots": len(visuals),
            "video_shots": video_count,
            "photo_shots": len(visuals) - video_count,
            "pip_shots": pip_shots,
            "reuse_fallback_count": reuse_fallback_count,
            "preview_jpg": str(preview_jpg),
            "visuals": visuals,
            "details": chosen_details,
        }
        plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

        if commit_usage:
            history = [h for h in ledger.get("history", []) if h.get("topic_id") != run_dir.name]
            history.append({
                "topic_id": run_dir.name,
                "used_at": utc_now_iso(),
                "asset_ids": list(dict.fromkeys(d["asset_id"] for d in chosen_details)),
            })
            ledger["history"] = history[-100:]
            save_usage_ledger(profile, ledger)

        set_step_status(
            run_dir,
            "broll",
            "done",
            summary={
                "total_shots": len(visuals),
                "video_shots": video_count,
                "photo_shots": len(visuals) - video_count,
                "pip_shots": pip_shots,
                "reuse_fallback_count": reuse_fallback_count,
                "preview_jpg": str(preview_jpg),
            },
        )
        print(
            f"[broll DONE] {run_dir.name}: {len(visuals)} shots ({video_count} video + {len(visuals)-video_count} photo, "
            f"{pip_shots} pip, reuse={reuse_fallback_count}) -> {preview_jpg.name}",
            flush=True,
        )
        return plan
    except Exception as e:
        set_step_status(run_dir, "broll", "failed", error=str(e))
        raise


def _extract_3frame_strip(src_path: pathlib.Path, out_jpg: pathlib.Path) -> pathlib.Path:
    """Extract 20%/50%/80% frames from a video into a 3-panel horizontal JPG for vision QC."""
    ext = src_path.suffix.lower()
    if ext not in (".mp4", ".mov", ".mkv", ".webm", ".m4v"):
        return src_path
    cap = cv2.VideoCapture(str(src_path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    frames = []
    for ratio in (0.2, 0.5, 0.8):
        cap.set(cv2.CAP_PROP_POS_FRAMES, min(max(0, total - 1), int(total * ratio)))
        ret, fr = cap.read()
        if ret:
            h, w = fr.shape[:2]
            tw = 360
            th = max(1, int(round(h * tw / float(w))))
            frames.append(cv2.resize(fr, (tw, th), interpolation=cv2.INTER_AREA))
    cap.release()
    if not frames:
        raise RuntimeError(f"Could not read frames from {src_path}")
    strip = np.hstack(frames)
    cv2.imwrite(str(out_jpg), strip, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return out_jpg


def vision_ingest_asset(
    src_path: pathlib.Path,
    profile: dict[str, Any],
    dry_run: bool = False,
    source_name: str = "VisionIngest",
) -> dict[str, Any]:
    """Use deepseek-flash vision to QC & tag a candidate video/image, auto-rejecting western faces / foreign landmarks."""
    import tempfile
    from .deepseek_client import vision_inspect_broll

    src_path = src_path.resolve()
    with tempfile.TemporaryDirectory(prefix="dsh_vqc_") as td:
        inspect_img = _extract_3frame_strip(src_path, pathlib.Path(td) / "strip.jpg")
        qc, meta = vision_inspect_broll(inspect_img, model="deepseek-flash")

    approved = bool(qc.get("approved")) and not bool(qc.get("western_face")) and not bool(qc.get("foreign_landmark"))
    print(
        f"[vision-qc] {src_path.name}: approved={approved} | western={qc.get('western_face')} | "
        f"foreign={qc.get('foreign_landmark')} | tags={qc.get('tags')} | desc={qc.get('description')} | est ¥{meta['est_cny']}",
        flush=True,
    )
    if dry_run or not approved:
        return {"qc": qc, "approved": approved, "ingested": False, "est_cny": meta["est_cny"]}

    entry = ingest_asset(
        src_path,
        profile,
        tags=list(qc.get("tags") or ["通用"]),
        description=str(qc.get("description") or src_path.stem),
        school=str(qc.get("school") or ""),
        approve=True,
        source_name=source_name,
    )
    return {"qc": qc, "approved": True, "ingested": True, "entry": entry, "est_cny": meta["est_cny"]}


def main() -> None:
    ap = argparse.ArgumentParser(description="v4 B-roll Asset Manager & Anti-dup Picker")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_merge = sub.add_parser("merge-fresh", help="Merge vetted Mixkit videos_fresh into broll/index.json")
    p_merge.add_argument("--profile", default=None)

    p_ing = sub.add_parser("ingest", help="Standardize and ingest a new local video/image into broll pool")
    p_ing.add_argument("src", help="Path to raw video or image")
    p_ing.add_argument("--tags", required=True, help="Comma-separated Chinese tags")
    p_ing.add_argument("--desc", required=True, help="Chinese scene description")
    p_ing.add_argument("--school", default="")
    p_ing.add_argument("--pending", action="store_true", help="Mark approved=False until reviewed")
    p_ing.add_argument("--profile", default=None)

    p_ving = sub.add_parser("vision-ingest", help="Auto QC & tag via deepseek-flash vision, then ingest if clean")
    p_ving.add_argument("src", help="Path to raw video or image")
    p_ving.add_argument("--dry-run", action="store_true", help="Only run vision QC without writing to library")
    p_ving.add_argument("--profile", default=None)

    p_pick = sub.add_parser("pick", help="Select 16 anti-dup B-roll shots for a run directory")
    p_pick.add_argument("--run-dir", required=True)
    p_pick.add_argument("--no-commit-usage", action="store_true")
    p_pick.add_argument("--force", action="store_true")
    p_pick.add_argument("--profile", default=None)

    args = ap.parse_args()
    profile = load_profile(args.profile)
    if args.cmd == "merge-fresh":
        merge_vetted_fresh_into_index(profile)
    elif args.cmd == "ingest":
        tags = [t.strip() for t in args.tags.replace("，", ",").split(",") if t.strip()]
        ingest_asset(pathlib.Path(args.src), profile, tags=tags, description=args.desc, school=args.school, approve=not args.pending)
    elif args.cmd == "vision-ingest":
        vision_ingest_asset(pathlib.Path(args.src), profile, dry_run=args.dry_run)
    elif args.cmd == "pick":
        run_broll_step(pathlib.Path(args.run_dir), profile, commit_usage=not args.no_commit_usage, force=args.force)


if __name__ == "__main__":
    main()
