#!/usr/bin/env python3
"""v3 Timeline Builder (~4:6 Avatar:B-roll, faster pacing, 5 fixed anchor appearances):
- Avatar at fixed structural beats: seg_01 (Hook), seg_04 (Point 1), seg_07 (Point 2), seg_10 (Point 3), seg_13 (Close)
  => ~36-40% of body (~33-36% of total incl. CTA)
- B-roll on all 8 supporting segments (seg_02, 03, 05, 06, 08, 09, 11, 12): 16 crisp ~2.2-2.6s shots
  (9 real videos + 5 real university/Beijing photos + 2 tasteful AI shots)
- Subtle auto-ducked BGM @ -29 dB
"""
import json
import pathlib

WORK_DIR = pathlib.Path("/Users/eason/dsh_cache/pipeline/assemble/v3")
SCRIPT_PATH = pathlib.Path("/Users/eason/dsh_cache/pipeline/script/script.json")
SUBS_PATH = WORK_DIR / "subtitles_aligned.json"
BROLL_DIR = pathlib.Path("/Users/eason/dsh_cache/pipeline/broll")
BGM_PATH = pathlib.Path("/Users/eason/dsh_cache/pipeline/render/bgm_soft.wav")
CTA_AVATAR = pathlib.Path.home() / "Desktop/头像.jpg"

# 8 B-roll segments x 2 snappy shots = 16 curated non-repeating shots (saves素材库 for batch production!)
BROLL_PLAN = {
    "seg_02": [
        ("images/photos/photo_05.jpg", "kenburns_in"),     # 北航新主楼
        ("clips/videos/video_21.mp4", "none"),             # 职场团队讨论/实习办公
    ],
    "seg_03": [
        ("clips/videos/video_10.mp4", "none"),             # 大学毕业典礼人群背影
        ("images/photos/photo_20.jpg", "pan_left"),        # 北航科研楼
    ],
    "seg_05": [
        ("clips/videos/video_04.mp4", "none"),             # 工科自动化机械臂实验室
        ("images/photos/photo_11.jpg", "pan_right"),       # 哈工大主楼
    ],
    "seg_06": [
        ("clips/videos/video_05.mp4", "none"),             # 六自由度机器人控制实验室
        ("images/photos/photo_09.jpg", "kenburns_out"),    # 上交菁菁堂大礼堂
    ],
    "seg_08": [
        ("clips/videos/video_17.mp4", "none"),             # 手写数学公式推导
        ("clips/videos/video_19.mp4", "none"),             # 实验室科研实拍
    ],
    "seg_09": [
        ("clips/videos/video_18.mp4", "none"),             # 深色屏幕写代码
        ("clips/i2v/i2v_02.mp4", "none"),                  # AI 动效：宿舍深夜台灯
    ],
    "seg_11": [
        ("images/ai/ai_11.png", "kenburns_in"),            # AI 特写：名校录取信封
        ("images/photos/photo_33.jpg", "pan_left"),        # 北京中关村
    ],
    "seg_12": [
        ("clips/videos/video_09.mp4", "none"),             # 北京地铁1号线实拍
        ("clips/videos/video_11.mp4", "none"),             # 大学图书馆学习共享空间
    ],
}

GUIDE_MAP = {
    "seg_03": "这三件事",
    "seg_04": "第一件事",
    "seg_07": "第二件事",
    "seg_10": "第三件事",
}


def main():
    script = json.loads(SCRIPT_PATH.read_text(encoding="utf-8"))
    subs_data = json.loads(SUBS_PATH.read_text(encoding="utf-8"))
    seg_timings = subs_data["seg_timings"]

    avatar_synced = WORK_DIR / "avatar_synced.mp4"
    avatar_video = str(avatar_synced if avatar_synced.is_file() else (WORK_DIR / "avatar_base.mp4"))

    visuals = []
    seg_order = [f"seg_{i:02d}" for i in range(1, 15)]
    avatar_set = {"seg_01", "seg_04", "seg_07", "seg_10", "seg_13", "seg_14"}

    for idx, sid in enumerate(seg_order):
        if sid not in BROLL_PLAN:
            continue
        t0 = float(seg_timings[sid]["start"])
        t1 = float(seg_timings[sid]["end"])
        if idx + 1 < len(seg_order):
            next_sid = seg_order[idx + 1]
            next_start = float(seg_timings[next_sid]["start"])
            if next_sid not in avatar_set and next_start > t1:
                t1 = next_start
        mid = round((t0 + t1) / 2.0, 3)
        shots = BROLL_PLAN[sid]
        p1 = str(BROLL_DIR / shots[0][0])
        p2 = str(BROLL_DIR / shots[1][0])
        assert pathlib.Path(p1).is_file(), f"Missing {p1}"
        assert pathlib.Path(p2).is_file(), f"Missing {p2}"
        visuals.append({"start": round(t0, 3), "end": mid, "type": "broll_full", "src": p1, "motion": shots[0][1]})
        visuals.append({"start": mid, "end": round(t1, 3), "type": "broll_full", "src": p2, "motion": shots[1][1]})

    guides = []
    for sid, gtxt in GUIDE_MAP.items():
        st = float(seg_timings[sid]["start"])
        guides.append({"start": round(st, 3), "end": round(st + 1.3, 3), "text": gtxt})

    cta_start = float(seg_timings["seg_14"]["start"])
    voice_meta = json.loads((WORK_DIR / "voice_meta.json").read_text(encoding="utf-8"))
    cta_end = float(voice_meta["total_duration"])

    title = script["title_recommended"]
    tl = {
        "canvas": {"w": 1080, "h": 1920, "fps": 25},
        "title": {
            "line1": title["line1"],
            "line2": title["line2"],
            "tagline": script["tagline"],
        },
        "disclaimer": [
            "本内容为个人经验分享 不构成录取承诺",
            "具体政策以各院校官方通知为准",
            "本视频部分采用AI技术",
        ],
        "audio": {
            "voice": str(WORK_DIR / "voice.wav"),
            "bgm": str(BGM_PATH) if BGM_PATH.is_file() else None,
            "bgm_gain_db": -29.0,
        },
        "avatar": {
            "video": avatar_video,
        },
        "subtitles": [
            {
                "start": s["start"],
                "end": s["end"],
                "text": s["text"],
                "highlight": s["highlight"],
            }
            for s in subs_data["subtitles"]
        ],
        "visuals": visuals,
        "guides": guides,
        "cta": {
            "start": round(cta_start, 3),
            "end": round(cta_end, 3),
            "avatar_image": str(CTA_AVATAR),
            "cta_text": "点击左下角关注",
        },
    }

    (WORK_DIR / "timeline.json").write_text(json.dumps(tl, ensure_ascii=False, indent=2), encoding="utf-8")

    broll_sec = sum(v["end"] - v["start"] for v in visuals)
    cta_sec = cta_end - cta_start
    avatar_sec = cta_end - broll_sec - cta_sec
    body_sec = avatar_sec + broll_sec
    print(
        f"Built v3/timeline.json: total={cta_end:.2f}s | "
        f"avatar={avatar_sec:.2f}s ({avatar_sec/body_sec*100:.1f}% of body, {avatar_sec/cta_end*100:.1f}% total) | "
        f"broll={broll_sec:.2f}s ({broll_sec/body_sec*100:.1f}% of body, {broll_sec/cta_end*100:.1f}% total) | "
        f"cta={cta_sec:.2f}s | visuals={len(visuals)} | avg_shot={broll_sec/len(visuals):.2f}s"
    )


if __name__ == "__main__":
    main()
