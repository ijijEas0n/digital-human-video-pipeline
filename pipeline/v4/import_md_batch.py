#!/usr/bin/env python3
"""Import approved Markdown scripts (e.g. batches/zb7_batch01/前三条口播稿审核.md) into v4 run directories."""
from __future__ import annotations

import argparse
import json
import pathlib
import re

from .common import init_or_load_state, load_profile, set_step_status, validate_script_dict

DEFAULT_HIGHLIGHT_HINTS = [
    "985", "211", "双非", "北航", "保研", "考研", "论文", "科研", "实习", "大厂",
    "导师", "校区", "薪资", "人工智能", "算法", "简历", "名校", "分数线", "卓工计划",
]


def parse_markdown_scripts(md_path: pathlib.Path) -> list[dict]:
    text = md_path.read_text(encoding="utf-8")
    sections = re.split(r"(?m)^## 第\s*(\d+)\s*条：", text)
    results = []
    for i in range(1, len(sections), 2):
        num = int(sections[i])
        body = sections[i + 1]
        m_l1 = re.search(r"封面主标\*\*：`([^`]+)`", body)
        m_l2 = re.search(r"封面副标\*\*：`([^`]+)`", body)
        m_tag = re.search(r"英文标语\*\*：`([^`]+)`", body)
        line1 = m_l1.group(1).strip() if m_l1 else f"保研选题{num:02d}"
        line2 = m_l2.group(1).strip() if m_l2 else "这三个关键细节别忽略"
        tagline = m_tag.group(1).strip() if m_tag else "Baoyan / 985 / Research / Planning"

        # Extract spoken lines marked 【露脸】/【空镜】/【画中画】/【信息卡】/【结尾关注页】
        spoken_lines = []
        for raw_line in body.splitlines():
            m = re.search(r"【(露脸|空镜|画中画|信息卡|结尾关注页)】\s*(.+)$", raw_line.strip())
            if m:
                role, content = m.group(1), m.group(2).strip()
                spoken_lines.append((role, content))

        if len(spoken_lines) < 6:
            raise ValueError(f"第 {num:02d} 条仅解析出 {len(spoken_lines)} 句，内容过短")

        is_legacy_14 = len(spoken_lines) == 14
        tier = "long" if len(spoken_lines) >= 36 else ("medium" if len(spoken_lines) >= 18 else "short")
        segments = []
        role_map = {
            "露脸": "avatar",
            "画中画": "avatar_pip",
            "空镜": "broll_full",
            "信息卡": "info_card",
            "结尾关注页": "avatar" if is_legacy_14 else "cta",
        }
        for idx, (role, content) in enumerate(spoken_lines, start=1):
            sid = f"seg_{idx:02d}"
            vtype = role_map.get(role, "broll_full")
            hl = [kw for kw in DEFAULT_HIGHLIGHT_HINTS if kw in content][:3]
            guide = None
            if is_legacy_14:
                if sid == "seg_03":
                    guide = "这三件事"
                elif sid == "seg_04":
                    guide = "第一件事"
                elif sid == "seg_07":
                    guide = "第二件事"
                elif sid == "seg_10":
                    guide = "第三件事"
                elif sid == "seg_14":
                    guide = "点击左下角关注"
            elif idx == len(spoken_lines) or role == "结尾关注页":
                guide = "点击左下角关注"
            seg_obj = {
                "id": sid,
                "text": content,
                "guide_text": guide,
                "visual_type": vtype,
                "broll_tags": hl if vtype in ("broll_full", "avatar_pip") else [],
                "highlight": hl,
                "est_duration_sec": round(len(content) / 5.5, 1),
            }
            if vtype == "info_card":
                seg_obj["card_spec"] = {
                    "template": "bullet_points",
                    "kicker": "核心要点",
                    "heading": content[:16],
                    "items": [content[:30]],
                }
            segments.append(seg_obj)

        doc = {
            "topic_id": f"topic_{num:02d}",
            "title_recommended": {"id": "opt_1", "line1": line1, "line2": line2},
            "tagline": tagline,
            "segments": segments,
            "tts_text_full": "".join(s["text"] for s in segments),
        }
        if not is_legacy_14:
            doc["schema_version"] = "v5.0"
            doc["duration_tier"] = tier
        results.append(doc)
    return results


def main() -> None:
    ap = argparse.ArgumentParser(description="Convert Markdown batch scripts into runnable v4 run directories")
    ap.add_argument("--md", required=True, help="Path to Markdown scripts file")
    ap.add_argument("--out-batch", required=True, help="Output batch directory e.g. runs/zb7_batch01")
    ap.add_argument("--profile", default=None)
    args = ap.parse_args()

    profile = load_profile(args.profile)
    items = parse_markdown_scripts(pathlib.Path(args.md))
    out_batch = pathlib.Path(args.out_batch).resolve()
    out_batch.mkdir(parents=True, exist_ok=True)

    for item in items:
        errs = validate_script_dict(item, profile)
        if errs:
            raise ValueError(f"{item['topic_id']} validation failed: {errs}")
        rd = out_batch / item["topic_id"]
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "script.json").write_text(json.dumps(item, ensure_ascii=False, indent=2), encoding="utf-8")
        init_or_load_state(rd, topic_id=item["topic_id"], profile_id=profile["account_id"])
        set_step_status(rd, "script", "done", summary={"title": item["title_recommended"]})
        print(f"[import] {item['topic_id']} -> {rd / 'script.json'} ({item['title_recommended']['line1']} / {item['title_recommended']['line2']})")


if __name__ == "__main__":
    main()
