#!/usr/bin/env python3
"""Zero-cost starter B-roll asset library + soft ambient BGM rebuilder.

Downloads:
1. All 10 visually vetted Mixkit HD real-footage clips from VETTED_FRESH_METADATA
2. 18-24 real Chinese university campus/library/building photos from Wikimedia Commons (CC0/CC-BY/CC-BY-SA)
3. Synthesizes a clean 90s warm ambient piano/pad bgm_soft.wav (-18 dBFS RMS, 44.1kHz stereo)
4. Standardizes everything to 1080x1366 (25fps for video), writes assets/broll/index.json & overview.jpg.
"""
from __future__ import annotations

import json
import math
import pathlib
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import wave
from typing import Any

import cv2
import numpy as np

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.v4.broll_manager import VETTED_FRESH_METADATA
from pipeline.v4.common import load_profile, utc_now_iso

USER_AGENT = "BaoyanStudioBrollRebuilder/1.0 (https://github.com; contact: local-studio)"

UNIVERSITY_QUERIES: list[dict[str, Any]] = [
    {"school": "北京航空航天大学", "query": "Beihang University campus building", "tags": ["校园", "北航", "教学楼", "名校", "985", "保研"]},
    {"school": "北京航空航天大学", "query": "Beihang University gate OR library", "tags": ["校园", "北航", "图书馆", "高校", "保研"]},
    {"school": "清华大学", "query": "Tsinghua University gate auditorium", "tags": ["校园", "名校", "985", "教学楼", "高校", "保研"]},
    {"school": "清华大学", "query": "Tsinghua University library campus", "tags": ["校园", "图书馆", "学习", "名校", "985", "高校"]},
    {"school": "北京大学", "query": "Peking University Weiming Lake Boya", "tags": ["校园", "名校", "985", "高校", "大学", "保研"]},
    {"school": "北京大学", "query": "Peking University library building", "tags": ["校园", "图书馆", "学习", "教学楼", "985"]},
    {"school": "浙江大学", "query": "Zhejiang University Zijingang campus", "tags": ["校园", "教学楼", "名校", "985", "大学", "保研"]},
    {"school": "浙江大学", "query": "Zhejiang University Yuquan library", "tags": ["校园", "图书馆", "工科", "名校", "985"]},
    {"school": "上海交通大学", "query": "Shanghai Jiao Tong University Minhang campus", "tags": ["校园", "教学楼", "工科", "名校", "985", "上海"]},
    {"school": "上海交通大学", "query": "Shanghai Jiao Tong University gate building", "tags": ["校园", "名校", "985", "高校", "上海", "保研"]},
    {"school": "复旦大学", "query": "Fudan University Guanghua Twin Towers", "tags": ["校园", "教学楼", "名校", "985", "上海", "大学"]},
    {"school": "哈尔滨工业大学", "query": "Harbin Institute of Technology main building", "tags": ["校园", "工科", "教学楼", "名校", "985", "保研"]},
    {"school": "华中科技大学", "query": "Huazhong University of Science and Technology campus", "tags": ["校园", "工科", "教学楼", "名校", "985", "大学"]},
    {"school": "南京大学", "query": "Nanjing University Xianlin library OR building", "tags": ["校园", "图书馆", "教学楼", "名校", "985", "高校"]},
    {"school": "中国科学技术大学", "query": "University of Science and Technology of China campus", "tags": ["校园", "科研", "实验室", "名校", "985", "保研"]},
    {"school": "西安交通大学", "query": "Xi'an Jiaotong University campus building", "tags": ["校园", "工科", "教学楼", "名校", "985", "大学"]},
    {"school": "西北工业大学", "query": "Northwestern Polytechnical University campus", "tags": ["校园", "工科", "军工", "教学楼", "985", "保研"]},
    {"school": "天津大学", "query": "Tianjin University campus library OR building", "tags": ["校园", "工科", "图书馆", "985", "大学"]},
    {"school": "北京理工大学", "query": "Beijing Institute of Technology campus building", "tags": ["校园", "工科", "军工", "北京", "985", "保研"]},
    {"school": "东南大学", "query": "Southeast University auditorium OR campus", "tags": ["校园", "工科", "教学楼", "名校", "985", "保研"]},
    {"school": "北京", "query": "Beijing CBD skyline modern buildings", "tags": ["城市", "天际线", "北京", "大厂", "产业", "大城市", "就业"]},
    {"school": "上海", "query": "Shanghai Lujiazui skyline buildings", "tags": ["城市", "天际线", "上海", "大厂", "产业", "大城市", "就业"]},
]

BAD_TITLE_PATTERNS = (
    "map", "logo", "emblem", "seal", "badge", "flag", "diagram", "chart", "plan",
    "coat of arms", "crest", "svg", "icon", "portrait", "professor", "president",
    "grave", "tomb", "statue", "plaque", "sign", "banner", "poster", "certificate",
    "diploma", "book", "cover", "stamp", "ticket", "bus", "subway map", "metro",
)


def _download(url: str, dst: pathlib.Path, timeout: int = 45) -> bool:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = resp.read()
            if len(data) < 20_000:
                return False
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
            return True
    except Exception as e:
        print(f"  [warn] download failed {url}: {e}", flush=True)
        return False


def _download_mixkit_fresh(broll_dir: pathlib.Path) -> list[dict[str, Any]]:
    fresh_dir = broll_dir / "clips" / "videos_fresh"
    fresh_dir.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="mixkit_dl_") as tmp:
        tmp_dir = pathlib.Path(tmp)
        for fname, meta in VETTED_FRESH_METADATA.items():
            m = re.search(r"_(\d+)\.mp4$", fname)
            if not m:
                continue
            vid_id = m.group(1)
            out_file = fresh_dir / fname
            if not out_file.is_file() or out_file.stat().st_size < 50_000:
                raw_file = tmp_dir / f"raw_{vid_id}.mp4"
                ok = False
                for suffix in ("-720.mp4", "-1080.mp4"):
                    url = f"https://assets.mixkit.co/videos/{vid_id}/{vid_id}{suffix}"
                    print(f"[mixkit] Downloading {fname} ({url})...", flush=True)
                    if _download(url, raw_file, timeout=60):
                        ok = True
                        break
                if not ok:
                    print(f"  [skip] Could not download Mixkit {vid_id}", flush=True)
                    continue
                vf = "fps=25,scale=1080:1366:force_original_aspect_ratio=increase,crop=1080:1366,setsar=1,format=yuv420p"
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-v", "error",
                        "-i", str(raw_file), "-t", "8", "-an",
                        "-vf", vf, "-c:v", "libx264", "-preset", "fast", "-crf", "19",
                        str(out_file),
                    ],
                    check=True,
                )
            cap = cv2.VideoCapture(str(out_file))
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            nframes = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 125
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1080)
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1366)
            cap.release()
            items.append({
                "id": fname.replace(".mp4", ""),
                "file": str(out_file.resolve()),
                "type": "video",
                "prefer": True,
                "approved": True,
                "source_license": {
                    "source": "Mixkit",
                    "license": "Mixkit Stock Video Free License",
                    "url": f"https://mixkit.co/free-stock-video/{vid_id}/",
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
                "ingested_at": utc_now_iso(),
                "cost_cny": 0.0,
            })
    print(f"[mixkit] Ready {len(items)}/{len(VETTED_FRESH_METADATA)} HD videos", flush=True)
    return items


def _search_wikimedia_photo(query: str, seen_titles: set[str]) -> dict[str, Any] | None:
    params = urllib.parse.urlencode({
        "action": "query",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": "6",
        "gsrlimit": "12",
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": "1800",
        "format": "json",
    })
    url = f"https://commons.wikimedia.org/w/api.php?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"  [warn] wikimedia query failed ({query}): {e}", flush=True)
        return None

    pages = list((data.get("query") or {}).get("pages", {}).values())
    pages.sort(key=lambda x: int(x.get("index") or 999))
    for p in pages:
        title = str(p.get("title") or "")
        low = title.lower()
        if not title or title in seen_titles:
            continue
        if not low.endswith((".jpg", ".jpeg")):
            continue
        if any(bad in low for bad in BAD_TITLE_PATTERNS):
            continue
        ii_list = p.get("imageinfo") or []
        if not ii_list:
            continue
        ii = ii_list[0]
        if ii.get("mime") != "image/jpeg":
            continue
        w = int(ii.get("width") or 0)
        h = int(ii.get("height") or 0)
        if w < 1000 or h < 650:
            continue
        ratio = w / float(h)
        if ratio > 2.3 or ratio < 0.45:
            continue
        ext = ii.get("extmetadata") or {}
        lic = str((ext.get("LicenseShortName") or {}).get("value") or "CC")
        author_raw = str((ext.get("Artist") or {}).get("value") or "Wikimedia Commons")
        author = re.sub(r"<[^>]+>", "", author_raw).strip()[:60]
        dl_url = str(ii.get("thumburl") or ii.get("url") or "")
        if not dl_url:
            continue
        seen_titles.add(title)
        return {
            "title": title,
            "url": dl_url,
            "page_url": str(ii.get("descriptionurl") or ""),
            "license": lic,
            "author": author,
            "orig_w": w,
            "orig_h": h,
        }
    return None


def _download_wikimedia_photos(broll_dir: pathlib.Path) -> list[dict[str, Any]]:
    photo_dir = broll_dir / "images" / "photos"
    photo_dir.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    seen_titles: set[str] = set()

    with tempfile.TemporaryDirectory(prefix="wiki_dl_") as tmp:
        tmp_dir = pathlib.Path(tmp)
        seq = 0
        for spec in UNIVERSITY_QUERIES:
            found = _search_wikimedia_photo(spec["query"], seen_titles)
            if not found:
                continue
            seq += 1
            asset_id = f"photo_{seq:02d}"
            out_file = photo_dir / f"{asset_id}.jpg"
            raw_file = tmp_dir / f"{asset_id}_raw.jpg"
            print(f"[wiki] Downloading {asset_id} ({spec['school']}): {found['title']}", flush=True)
            if not _download(found["url"], raw_file, timeout=30):
                seq -= 1
                continue
            vf = "scale=1080:1366:force_original_aspect_ratio=increase,crop=1080:1366"
            try:
                subprocess.run(
                    ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(raw_file), "-vf", vf, "-q:v", "2", str(out_file)],
                    check=True,
                )
            except Exception as e:
                print(f"  [warn] crop failed {asset_id}: {e}", flush=True)
                seq -= 1
                continue

            items.append({
                "id": asset_id,
                "file": str(out_file.resolve()),
                "type": "photo",
                "prefer": True,
                "approved": True,
                "source_license": {
                    "source": "Wikimedia Commons",
                    "license": found["license"],
                    "author": found["author"],
                    "url": found["page_url"],
                },
                "tags": spec["tags"],
                "school": spec["school"],
                "time_of_day": "白天",
                "resolution": "1080x1366",
                "quality_score": 4,
                "description": f"{spec['school']}校园实景实拍",
                "ingested_at": utc_now_iso(),
                "cost_cny": 0.0,
            })
    print(f"[wiki] Ready {len(items)} Chinese university/city real photos", flush=True)
    return items


def _build_overview_grid(items: list[dict[str, Any]], out_jpg: pathlib.Path) -> None:
    if not items:
        return
    cols = 6
    rows = math.ceil(len(items) / cols)
    cw, ch = 220, 278
    grid = np.full((rows * ch, cols * cw, 3), 24, dtype=np.uint8)
    for idx, it in enumerate(items):
        r, c = divmod(idx, cols)
        src = it["file"]
        frame = None
        if it["type"] == "photo":
            frame = cv2.imread(src)
        else:
            cap = cv2.VideoCapture(src)
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, total // 3))
            ok, fr = cap.read()
            cap.release()
            if ok:
                frame = fr
        if frame is None:
            continue
        thumb = cv2.resize(frame, (cw, ch), interpolation=cv2.INTER_AREA)
        cv2.rectangle(thumb, (0, ch - 30), (cw, ch), (18, 18, 22), -1)
        label = f"{it['id']} ({it['type'][0].upper()})"
        cv2.putText(thumb, label[:24], (6, ch - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (240, 240, 245), 1, cv2.LINE_AA)
        grid[r * ch : (r + 1) * ch, c * cw : (c + 1) * cw] = thumb
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_jpg), grid, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    print(f"[overview] Saved contact sheet -> {out_jpg}", flush=True)


def _generate_soft_bgm_wav(out_wav: pathlib.Path, duration_sec: float = 96.0, sr: int = 44100) -> None:
    """Synthesize a warm, mellow, royalty-free ambient electric-piano/pad bed for -32dB voiceover underlay."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    n = int(round(duration_sec * sr))
    t = np.linspace(0.0, duration_sec, n, endpoint=False, dtype=np.float64)

    # Calm warm progression in C major / A minor (8-second chords, 4-chord cycle = 32s, 3 cycles = 96s)
    # Cmaj9 -> Am9 -> Fmaj9 -> G6
    chords = [
        [130.81, 196.00, 246.94, 293.66, 329.63],  # C3 G3 B3 D4 E4
        [110.00, 164.81, 196.00, 246.94, 261.63],  # A2 E3 G3 B3 C4
        [174.61, 220.00, 261.63, 329.63, 392.00],  # F3 A3 C4 E4 G4
        [196.00, 246.94, 293.66, 329.63, 392.00],  # G3 B3 D4 E4 G4
    ]
    chord_dur = 8.0
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    for seg_idx in range(int(duration_sec // chord_dur)):
        s0 = int(seg_idx * chord_dur * sr)
        s1 = min(n, int((seg_idx + 1) * chord_dur * sr))
        seg_len = s1 - s0
        lt = np.linspace(0.0, seg_len / float(sr), seg_len, endpoint=False)
        # Smooth crossfade-like pad envelope + gentle warm piano attack
        pad_env = np.sin(np.pi * np.clip(lt / chord_dur, 0.0, 1.0)) ** 0.75
        keys_env = np.minimum(1.0, lt / 0.04) * np.exp(-lt / 2.8)
        notes = chords[seg_idx % len(chords)]

        seg_l = np.zeros(seg_len, dtype=np.float64)
        seg_r = np.zeros(seg_len, dtype=np.float64)
        for ni, freq in enumerate(notes):
            detune = 1.0 + (0.0015 if ni % 2 == 0 else -0.0015)
            # Warm fundamental + soft 2nd harmonic (no harsh high partials)
            tone_l = np.sin(2.0 * np.pi * freq * lt) + 0.18 * np.sin(2.0 * np.pi * freq * 2.0 * lt)
            tone_r = np.sin(2.0 * np.pi * freq * detune * lt + 0.35) + 0.18 * np.sin(2.0 * np.pi * freq * 2.0 * detune * lt + 0.2)
            # Gentle staggered arpeggio entry for piano layer
            delay_sec = ni * 0.45
            arp_t = np.maximum(0.0, lt - delay_sec)
            arp_mask = (lt >= delay_sec).astype(np.float64)
            arp_env = arp_mask * np.minimum(1.0, arp_t / 0.025) * np.exp(-arp_t / 2.2)

            weight = 0.26 if ni == 0 else 0.17
            seg_l += weight * (0.65 * pad_env * tone_l + 0.45 * arp_env * tone_l)
            seg_r += weight * (0.65 * pad_env * tone_r + 0.45 * arp_env * tone_r)

        left[s0:s1] += seg_l
        right[s0:s1] += seg_r

    # Subtle 1.5s fade-in and fade-out for clean looping
    fade_n = int(1.5 * sr)
    fade_in = np.linspace(0.0, 1.0, fade_n)
    fade_out = np.linspace(1.0, 0.0, fade_n)
    left[:fade_n] *= fade_in
    right[:fade_n] *= fade_in
    left[-fade_n:] *= fade_out
    right[-fade_n:] *= fade_out

    # Normalize to -18 dBFS RMS so -32dB mix gain sits comfortably in background
    stereo = np.stack([left, right], axis=1)
    rms = float(np.sqrt(np.mean(stereo ** 2)) + 1e-12)
    target_rms = 10.0 ** (-18.0 / 20.0)
    stereo = np.clip(stereo * (target_rms / rms), -0.92, 0.92)
    pcm = np.round(stereo * 32767.0).astype(np.int16)

    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    print(f"[bgm] Generated warm ambient bed -> {out_wav} ({duration_sec:.0f}s stereo, -18 dBFS)", flush=True)


def main() -> None:
    profile = load_profile()
    broll_dir = pathlib.Path(profile["paths"]["broll_dir"]).resolve()
    idx_path = pathlib.Path(profile["paths"]["broll_index"]).resolve()
    bgm_path = pathlib.Path(profile["paths"]["bgm_pool"][0]).resolve()

    broll_dir.mkdir(parents=True, exist_ok=True)
    bgm_path.parent.mkdir(parents=True, exist_ok=True)

    videos = _download_mixkit_fresh(broll_dir)
    photos = _download_wikimedia_photos(broll_dir)
    all_items = videos + photos
    if len(all_items) < 12:
        raise RuntimeError(f"Only built {len(all_items)} broll assets; check network connectivity")

    idx_path.write_text(json.dumps(all_items, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[index] Wrote {len(all_items)} items ({len(videos)} videos + {len(photos)} photos) -> {idx_path}", flush=True)
    _build_overview_grid(all_items, broll_dir / "overview.jpg")
    _generate_soft_bgm_wav(bgm_path)


if __name__ == "__main__":
    main()
