#!/usr/bin/env python3
"""
Reference-style vertical video renderer (1080x1920 @ 25fps H.264).

Reads a unified timeline JSON and source assets, composites the deep-navy
studio background, medium-shot face-framed avatar / B-roll window with
4-sided soft vignette, PIL-rendered typography strictly matched to the
reference video (Noto Sans CJK SC + PingFang SC Latin tagline), auto-wrapped
Bold subtitles, subtitle-style guides, Douyin-style ending follow CTA
(fullscreen navy backdrop + 1/3-width circular photo with thick white ring +
bottom-center animated follow badge flipping from red '+' to white/red '✓' +
bold stroked cta_text), compact 3-line disclaimer, and mixes voice + optional
sidechain-ducked BGM.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import glob
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Ensure Homebrew / local ffmpeg & ffprobe are resolvable even under minimal Finder PATH
for _bin_dir in ("/opt/homebrew/bin", "/usr/local/bin"):
    if os.path.isdir(_bin_dir) and _bin_dir not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = _bin_dir + os.pathsep + os.environ.get("PATH", "")

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

_RENDER_PARENT = str(Path(__file__).resolve().parent)
if _RENDER_PARENT not in sys.path:
    sys.path.insert(0, _RENDER_PARENT)

from info_card_renderer import render_chapter_bar_rgba, render_info_card_frame

# ---------------------------------------------------------------------------
# Layout Constants (measured on 720x1280 reference and scaled 1.5x to 1080x1920)
# ---------------------------------------------------------------------------

REF_W = 1080
REF_H = 1920
DEFAULT_FPS = 25

# Deep-navy studio gradient background
BG_COLOR_OUTER = (14, 18, 24)    # #0e1218
BG_COLOR_INNER = (29, 36, 49)    # #1d2431

# Main content window & 4-sided soft vignette
WIN_X = 0
WIN_Y = 225          # 0.1172 * H
WIN_W = 1080         # 1.0000 * W
WIN_H = 1365         # 0.7109 * H (bottom = 1590)
WIN_FADE_TOP = 235   # top fade-in height (overlaps title L2 & tagline)
WIN_FADE_BOTTOM = 155
WIN_FADE_SIDE = 44

# Avatar medium-shot framing inside window
AVATAR_FACE_Y_RATIO = 0.44
AVATAR_MIN_FACE_W = 0.36
AVATAR_CLOSEUP_FACE_W = 0.45
AVATAR_MAX_SCALE_UP = 1.25

# Top title & tagline (matched to reference 720x1280 x 1.5)
TITLE_L1_Y = 165     # 0.0859 * H
TITLE_L1_SIZE = 86
TITLE_L2_Y = 276     # 0.1438 * H
TITLE_L2_SIZE = 86
TAGLINE_Y = 381      # 0.1984 * H
TAGLINE_SIZE = 30
TITLE_MAX_W = 960

# Subtitles (Songti SC Bold, solid dark stroke + shadow; positioned below chin so mouth is never covered)
SUB_CENTER_Y = 1495  # 0.7786 * H (clears mouth/chin even on close-up 2-line captions, above 1624 disclaimer)
SUB_FONT_SIZE = 67
SUB_MAX_CHARS = 14
SUB_LINE_GAP = 10
SUB_STROKE_W = 3
SUB_COLOR_NORMAL = (255, 255, 255, 255)
SUB_COLOR_HIGHLIGHT = (255, 228, 56, 255)

# Guides (subtitle style, slightly larger)
GUIDE_FONT_SIZE = 72

# B-roll & PIP
VISUAL_FADE_SEC = 0.15
PIP_W_RATIO = 0.80   # 864 px
PIP_H = 340          # 0.1771 * H
PIP_Y = 1240         # 0.6458 * H (right below subtitle)
PIP_RADIUS = 24
PIP_BORDER_W = 4

# Bottom 3-line disclaimer (matched to reference: compact Noto Sans CJK SC DemiLight)
DISCLAIMER_TOP_Y = 1624  # 0.8458 * H
DISCLAIMER_FONT_SIZE = 27
DISCLAIMER_LINE_STEP = 34
DISCLAIMER_COLOR = (134, 138, 150, 255)

# Ending CTA (Douyin-style circular portrait + thick white ring + bottom-center follow flip + bold cta_text)
CTA_AVATAR_DIAM = 360          # 1/3 of canvas width (1080 / 3)
CTA_AVATAR_CY = 810            # center-middle of canvas
CTA_RING_W = 11                # ~3% of avatar diameter
CTA_FOLLOW_BTN_DIAM = 88       # ~1/4 of avatar diameter, seated bottom-center on ring
CTA_DOUYIN_RED = (254, 44, 85, 255)  # #FE2C55
CTA_TEXT_Y = 1150              # below bottom-center follow badge
CTA_TEXT_SIZE = 87             # ~1.3x subtitle size (67 * 1.3)
CTA_TEXT_STROKE_W = 4
CTA_DEFAULT_TEXT = "记得关注点赞哦"
CTA_FADE_SEC = 0.15
CTA_AVATAR_APPEAR_SEC = 0.30
CTA_FOLLOW_FLIP_AT_SEC = 0.80
CTA_FOLLOW_FLIP_DUR = 0.28

# Font paths (dynamically discovered across macOS versions — zero hardcoded OS build hashes)
RENDER_DIR = Path(__file__).resolve().parent
BUNDLED_FONTS_DIR = RENDER_DIR / "fonts"
HELVETICA_CANDIDATES = [
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/System/Library/Fonts/Helvetica.ttc",
]
SONGTI_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/Songti.ttc",
    "/Library/Fonts/Songti.ttc",
]
HIRAGINO_CANDIDATES = [
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Hiragino Sans GB.ttc",
]
FALLBACK_ZH_BOLD = "/System/Library/Fonts/STHeiti Medium.ttc"
FALLBACK_ZH_LIGHT = "/System/Library/Fonts/STHeiti Light.ttc"


def _discover_pingfang_candidates() -> List[str]:
    cands: List[str] = []
    for pat in (
        "/System/Library/AssetsV2/com_apple_MobileAsset_Font*/**/AssetData/PingFang.ttc",
        "/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/AssetData/PingFang.ttc",
    ):
        for hit in sorted(glob.glob(pat, recursive=True)):
            if os.path.isfile(hit) and hit not in cands:
                cands.append(hit)
    for static_p in (
        "/System/Library/Fonts/PingFang.ttc",
        "/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Supplemental/PingFang.ttc",
    ):
        if os.path.isfile(static_p) and static_p not in cands:
            cands.append(static_p)
    return cands


def _scan_ttc_faces(font_path: Optional[str], max_faces: int = 32) -> Dict[Tuple[str, str], int]:
    """Inspect a .ttc/.otf/.ttf collection and map (family_lower, style_lower) -> face index."""
    mapping: Dict[Tuple[str, str], int] = {}
    if not font_path or not os.path.isfile(font_path):
        return mapping
    for idx in range(max_faces):
        try:
            f = ImageFont.truetype(font_path, 24, index=idx)
            fam, sty = f.getname()
            key = (str(fam or "").strip().lower(), str(sty or "").strip().lower())
            if key not in mapping:
                mapping[key] = idx
        except Exception:
            break
    return mapping


# ---------------------------------------------------------------------------
# Helpers: paths, scaling, fonts, media probe
# ---------------------------------------------------------------------------

def resolve_path(p: Optional[str], base_dir: Path) -> Optional[str]:
    if not p:
        return None
    expanded = os.path.expanduser(p)
    path_obj = Path(expanded)
    if not path_obj.is_absolute():
        path_obj = (base_dir / path_obj).resolve()
    return str(path_obj)


def smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / max(edge1 - edge0, 1e-6), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def ease_out_cubic(t: float) -> float:
    x = 1.0 - max(0.0, min(1.0, t))
    return 1.0 - x * x * x


def find_existing_file(candidates: List[str]) -> Optional[str]:
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


class FontManager:
    """Loads bundled Noto Sans CJK SC or dynamically discovered macOS Simplified Chinese fonts (never silent tofu)."""

    def __init__(self) -> None:
        self.noto = {
            "bold": BUNDLED_FONTS_DIR / "NotoSansCJKsc-Bold.otf",
            "medium": BUNDLED_FONTS_DIR / "NotoSansCJKsc-Medium.otf",
            "regular": BUNDLED_FONTS_DIR / "NotoSansCJKsc-Regular.otf",
            "demilight": BUNDLED_FONTS_DIR / "NotoSansCJKsc-DemiLight.otf",
            "light": BUNDLED_FONTS_DIR / "NotoSansCJKsc-Light.otf",
        }
        pf_cands = _discover_pingfang_candidates()
        self.pingfang = pf_cands[0] if pf_cands else None
        self.helvetica = find_existing_file(HELVETICA_CANDIDATES)
        self.songti = find_existing_file(SONGTI_CANDIDATES)
        self.hiragino = find_existing_file(HIRAGINO_CANDIDATES)
        self._pf_faces = _scan_ttc_faces(self.pingfang)
        self._songti_faces = _scan_ttc_faces(self.songti)
        self._hiragino_faces = _scan_ttc_faces(self.hiragino)
        self._heiti_bold_faces = _scan_ttc_faces(FALLBACK_ZH_BOLD)
        self._heiti_light_faces = _scan_ttc_faces(FALLBACK_ZH_LIGHT)

    @staticmethod
    def _pick_face(faces: Dict[Tuple[str, str], int], preferences: List[Tuple[str, str]]) -> Optional[int]:
        for fam_pref, sty_pref in preferences:
            if (fam_pref, sty_pref) in faces:
                return faces[(fam_pref, sty_pref)]
        for fam_pref, sty_pref in preferences:
            for (fam, sty), idx in faces.items():
                if fam_pref in fam and (not sty_pref or sty_pref in sty):
                    return idx
        return None

    def describe_resolved_fonts(self) -> Dict[str, str]:
        info: Dict[str, str] = {}
        for st in ("bold", "medium", "regular", "songti_bold"):
            try:
                f = self.get(st, 28)
                fam, sty = f.getname()
                info[st] = f"{fam} {sty}".strip()
            except Exception as exc:
                info[st] = f"ERROR: {exc}"
        return info

    def get(self, style: str, size: int) -> ImageFont.FreeTypeFont:
        size = max(10, int(round(size)))
        if style == "songti_bold":
            if self.songti:
                idx = self._pick_face(
                    self._songti_faces,
                    [("songti sc", "bold"), ("songti sc", "black"), ("songti sc", "regular"), ("stsong", "regular")],
                )
                if idx is not None:
                    return ImageFont.truetype(self.songti, size, index=idx)
            style = "bold"
        if style == "songti_regular":
            if self.songti:
                idx = self._pick_face(
                    self._songti_faces,
                    [("songti sc", "regular"), ("stsong", "regular"), ("songti sc", "light"), ("songti sc", "bold")],
                )
                if idx is not None:
                    return ImageFont.truetype(self.songti, size, index=idx)
            style = "regular"
        if style == "latin":
            if self.pingfang:
                idx = self._pick_face(self._pf_faces, [("pingfang sc", "medium"), ("pingfang sc", "regular")])
                if idx is not None:
                    return ImageFont.truetype(self.pingfang, size, index=idx)
            if self.helvetica:
                try:
                    return ImageFont.truetype(self.helvetica, size, index=0)
                except Exception:
                    pass
            style = "medium"

        noto_path = self.noto.get(style)
        if noto_path and noto_path.is_file():
            return ImageFont.truetype(str(noto_path), size)

        if self.pingfang:
            pf_pref_map = {
                "bold": [("pingfang sc", "semibold"), ("pingfang sc", "medium"), ("pingfang sc", "regular")],
                "semibold": [("pingfang sc", "semibold"), ("pingfang sc", "medium"), ("pingfang sc", "regular")],
                "medium": [("pingfang sc", "medium"), ("pingfang sc", "regular")],
                "regular": [("pingfang sc", "regular"), ("pingfang sc", "medium")],
                "demilight": [("pingfang sc", "light"), ("pingfang sc", "regular")],
                "light": [("pingfang sc", "light"), ("pingfang sc", "ultralight"), ("pingfang sc", "regular")],
            }
            idx = self._pick_face(self._pf_faces, pf_pref_map.get(style, [("pingfang sc", "regular")]))
            if idx is not None:
                return ImageFont.truetype(self.pingfang, size, index=idx)

        if self.hiragino:
            hir_pref = (
                [("hiragino sans gb", "w6"), ("hiragino sans gb", "w3")]
                if style in ("bold", "semibold", "medium")
                else [("hiragino sans gb", "w3"), ("hiragino sans gb", "w6")]
            )
            idx = self._pick_face(self._hiragino_faces, hir_pref)
            if idx is not None:
                return ImageFont.truetype(self.hiragino, size, index=idx)

        # Fallback to Heiti SC (NEVER Heiti TC Traditional!)
        if style in ("light", "demilight") and os.path.isfile(FALLBACK_ZH_LIGHT):
            idx = self._pick_face(self._heiti_light_faces, [("heiti sc", "light"), ("heiti sc", "")])
            return ImageFont.truetype(FALLBACK_ZH_LIGHT, size, index=idx if idx is not None else 0)
        if os.path.isfile(FALLBACK_ZH_BOLD):
            idx = self._pick_face(self._heiti_bold_faces, [("heiti sc", "medium"), ("heiti sc", "")])
            return ImageFont.truetype(FALLBACK_ZH_BOLD, size, index=idx if idx is not None else 0)

        raise RuntimeError(
            "未找到可用的简体中文字体（PingFang SC / Songti SC / Hiragino Sans GB / Heiti SC 均不可用），"
            "已中止渲染以防止字幕与信息卡出现乱码方框。"
        )


def probe_media_duration(path: str) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        path,
    ]
    out = subprocess.check_output(cmd, text=True).strip()
    return float(out)


def has_audio_stream(path: str) -> bool:
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=index",
        "-of", "csv=p=0",
        path,
    ]
    out = subprocess.check_output(cmd, text=True).strip()
    return len(out) > 0


# ---------------------------------------------------------------------------
# PIL Rendering Utilities
# ---------------------------------------------------------------------------

def fit_font_for_width(
    fonts: FontManager, style: str, base_size: int, text: str, max_width: int
) -> ImageFont.FreeTypeFont:
    size = base_size
    while size > 14:
        f = fonts.get(style, size)
        if f.getlength(text) <= max_width:
            return f
        size -= 2
    return fonts.get(style, 14)


def draw_two_pass_text_with_shadow(
    canvas: Image.Image,
    pos: Tuple[float, float],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: Tuple[int, int, int, int],
    stroke_width: int = 0,
    stroke_fill: Tuple[int, int, int, int] = (0, 0, 0, 180),
    shadow_offset: Tuple[int, int] = (0, 3),
    shadow_alpha: int = 210,
    shadow_blur: float = 4.5,
    anchor: str = "mt",
) -> None:
    """Two-pass stroke + fill so strokes never eat into thin glyph fills."""
    if not text:
        return
    stroke_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    if stroke_width > 0:
        ImageDraw.Draw(stroke_layer).text(
            pos,
            text,
            font=font,
            fill=stroke_fill,
            stroke_width=stroke_width,
            stroke_fill=stroke_fill,
            anchor=anchor,
        )

    fill_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(fill_layer).text(pos, text, font=font, fill=fill, anchor=anchor)

    combined = Image.alpha_composite(stroke_layer, fill_layer)

    if shadow_alpha > 0:
        alpha_mask = combined.split()[3]
        sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        sh.paste(Image.new("RGBA", canvas.size, (0, 0, 0, shadow_alpha)), shadow_offset, mask=alpha_mask)
        if shadow_blur > 0:
            sh = sh.filter(ImageFilter.GaussianBlur(radius=shadow_blur))
        canvas.alpha_composite(sh)

    canvas.alpha_composite(combined)


def wrap_subtitle_with_highlights(
    text: str, highlights: List[str], max_chars: int = SUB_MAX_CHARS
) -> List[List[Tuple[str, bool]]]:
    """Marks highlight spans on `text` and wraps into lines <= `max_chars`."""
    n = len(text)
    hl_mask = [False] * n
    for kw in highlights or []:
        if not kw:
            continue
        start = 0
        while True:
            idx = text.find(kw, start)
            if idx == -1:
                break
            for k in range(idx, idx + len(kw)):
                hl_mask[k] = True
            start = idx + len(kw)

    tokens = [(text[i], hl_mask[i]) for i in range(n)]
    if n <= max_chars:
        return [tokens]

    lines: List[List[Tuple[str, bool]]] = []
    if n <= max_chars * 2:
        mid = n // 2
        best_split = mid
        for offset in range(0, max(1, max_chars - mid + 1)):
            for cand in (mid - offset, mid + offset):
                if 1 <= cand <= max_chars and (n - cand) <= max_chars:
                    if cand < n and text[cand - 1] in " ，。！？、：；":
                        best_split = cand
                        break
            else:
                continue
            break
        left = tokens[:best_split]
        right = tokens[best_split:]
        while right and right[0][0] == " ":
            right = right[1:]
        if left:
            lines.append(left)
        if right:
            lines.append(right)
        return lines

    cur: List[Tuple[str, bool]] = []
    for ch, is_hl in tokens:
        if len(cur) == 0 and ch == " ":
            continue
        cur.append((ch, is_hl))
        if len(cur) >= max_chars:
            lines.append(cur)
            cur = []
    if cur:
        lines.append(cur)
    return lines


@dataclass
class CachedOverlay:
    """Pre-rendered tight RGBA patch with canvas placement."""
    x: int
    y: int
    w: int
    h: int
    rgb: np.ndarray        # (h, w, 3) uint8
    alpha: np.ndarray      # (h, w, 1) float32 in [0, 1]


def pil_to_cached_overlay(img: Image.Image, pad: int = 4) -> Optional[CachedOverlay]:
    bbox = img.getbbox()
    if bbox is None:
        return None
    x0 = max(0, bbox[0] - pad)
    y0 = max(0, bbox[1] - pad)
    x1 = min(img.width, bbox[2] + pad)
    y1 = min(img.height, bbox[3] + pad)
    crop = img.crop((x0, y0, x1, y1))
    arr = np.asarray(crop, dtype=np.uint8)
    rgb = arr[:, :, :3].copy()
    alpha = (arr[:, :, 3:4].astype(np.float32)) / 255.0
    return CachedOverlay(x=x0, y=y0, w=x1 - x0, h=y1 - y0, rgb=rgb, alpha=alpha)


def rgba_image_to_overlay(img: Image.Image, center_x: int, center_y: int) -> CachedOverlay:
    arr = np.asarray(img, dtype=np.uint8)
    return CachedOverlay(
        x=center_x - img.width // 2,
        y=center_y - img.height // 2,
        w=img.width,
        h=img.height,
        rgb=arr[:, :, :3].copy(),
        alpha=(arr[:, :, 3:4].astype(np.float32)) / 255.0,
    )


def alpha_blend_overlay(frame_rgb: np.ndarray, ov: CachedOverlay, opacity: float = 1.0) -> None:
    if opacity <= 0.001 or ov is None:
        return
    fh, fw = frame_rgb.shape[:2]
    x0 = max(0, ov.x)
    y0 = max(0, ov.y)
    x1 = min(fw, ov.x + ov.w)
    y1 = min(fh, ov.y + ov.h)
    if x1 <= x0 or y1 <= y0:
        return
    sx0, sy0 = x0 - ov.x, y0 - ov.y
    sx1, sy1 = sx0 + (x1 - x0), sy0 + (y1 - y0)

    roi = frame_rgb[y0:y1, x0:x1]
    a = ov.alpha[sy0:sy1, sx0:sx1]
    if opacity < 0.999:
        a = a * opacity
    blended = roi.astype(np.float32) * (1.0 - a) + ov.rgb[sy0:sy1, sx0:sx1].astype(np.float32) * a
    frame_rgb[y0:y1, x0:x1] = np.clip(blended, 0, 255).astype(np.uint8)


def render_subtitle_overlay(
    text: str,
    highlights: List[str],
    fonts: FontManager,
    canvas_w: int,
    canvas_h: int,
    scale: float,
    font_size_base: int = SUB_FONT_SIZE,
    center_y_base: Optional[int] = None,
    stroke_w_base: int = SUB_STROKE_W,
    font_style: str = "songti_bold",
) -> Optional[CachedOverlay]:
    lines = wrap_subtitle_with_highlights(text, highlights, SUB_MAX_CHARS)
    font = fonts.get(font_style, int(round(font_size_base * scale)))
    stroke_w = max(2, int(round(stroke_w_base * scale)))
    line_gap = int(round(SUB_LINE_GAP * scale))

    ascent, descent = font.getmetrics()
    line_h = ascent + descent
    total_h = len(lines) * line_h + (len(lines) - 1) * line_gap
    base_cy = SUB_CENTER_Y if center_y_base is None else center_y_base
    center_y = int(round((base_cy - (20 if (center_y_base is None and len(lines) > 1) else 0)) * scale))
    start_y = center_y - total_h // 2

    band_top = max(0, start_y - 48)
    band_bot = min(canvas_h, start_y + total_h + 48)
    band_h = band_bot - band_top
    stroke_layer = Image.new("RGBA", (canvas_w, band_h), (0, 0, 0, 0))
    fill_layer = Image.new("RGBA", (canvas_w, band_h), (0, 0, 0, 0))
    d_stroke = ImageDraw.Draw(stroke_layer)
    d_fill = ImageDraw.Draw(fill_layer)

    for li, line_tokens in enumerate(lines):
        line_str = "".join(c for c, _ in line_tokens)
        line_w = font.getlength(line_str)
        base_x = (canvas_w - line_w) / 2.0
        y_pos = (start_y - band_top) + li * (line_h + line_gap)

        d_stroke.text(
            (base_x, y_pos),
            line_str,
            font=font,
            fill=(0, 0, 0, 250),
            stroke_width=stroke_w,
            stroke_fill=(0, 0, 0, 250),
        )

        prefix = ""
        for ch, is_hl in line_tokens:
            cx = base_x + font.getlength(prefix)
            color = SUB_COLOR_HIGHLIGHT if is_hl else SUB_COLOR_NORMAL
            d_fill.text((cx, y_pos), ch, font=font, fill=color)
            prefix += ch

    combined_text = Image.alpha_composite(stroke_layer, fill_layer)
    shadow = Image.new("RGBA", (canvas_w, band_h), (0, 0, 0, 0))
    alpha_mask = combined_text.split()[3]
    sh_fill = Image.new("RGBA", (canvas_w, band_h), (0, 0, 0, 235))
    shadow.paste(sh_fill, (0, int(round(3 * scale))), mask=alpha_mask)
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(2.0, 4.5 * scale)))

    composed = Image.alpha_composite(shadow, combined_text)
    ov = pil_to_cached_overlay(composed, pad=4)
    if ov is not None:
        ov.y += band_top
    return ov


# ---------------------------------------------------------------------------
# Ending Follow CTA Builders (Circular Portrait + Thick Ring + Flip Badge)
# ---------------------------------------------------------------------------

def load_cta_avatar_square(avatar_image_path: Optional[str], fallback_video_path: str) -> Image.Image:
    """Loads a square head-and-shoulders image for the ending circular avatar."""
    if avatar_image_path and os.path.isfile(avatar_image_path):
        im = Image.open(avatar_image_path).convert("RGB")
        if im.width == im.height:
            return im
        s = min(im.width, im.height)
        x0 = (im.width - s) // 2
        y0 = max(0, int((im.height - s) * 0.25))
        return im.crop((x0, y0, x0 + s, y0 + s))

    cap = cv2.VideoCapture(fallback_video_path)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    cap.set(cv2.CAP_PROP_POS_FRAMES, total // 2)
    ret, bgr = cap.read()
    cap.release()
    if not ret:
        return Image.new("RGB", (512, 512), (40, 48, 64))
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    s = min(w, h)
    y0 = max(0, min(h - s, int(h * 0.28)))
    x0 = (w - s) // 2
    return Image.fromarray(rgb[y0:y0 + s, x0:x0 + s])


def build_circular_avatar_rgba(src_sq: Image.Image, diam: int, ring_w: int) -> Image.Image:
    """4x supersampled circular portrait with thick pure-white outer ring (no glow/shadow)."""
    ss = 4
    total_d = diam + ring_w * 2
    hi_d = diam * ss
    hi_total = total_d * ss
    hi_ring = ring_w * ss

    avatar_hi = src_sq.resize((hi_d, hi_d), Image.Resampling.LANCZOS).convert("RGBA")
    mask_hi = Image.new("L", (hi_d, hi_d), 0)
    ImageDraw.Draw(mask_hi).ellipse([0, 0, hi_d - 1, hi_d - 1], fill=255)

    out_hi = Image.new("RGBA", (hi_total, hi_total), (0, 0, 0, 0))
    ImageDraw.Draw(out_hi).ellipse([0, 0, hi_total - 1, hi_total - 1], fill=(255, 255, 255, 255))
    out_hi.paste(avatar_hi, (hi_ring, hi_ring), mask=mask_hi)
    return out_hi.resize((total_d, total_d), Image.Resampling.LANCZOS)


def build_follow_badge_rgba(btn_diam: int, checked: bool) -> Image.Image:
    """
    4x supersampled bottom-center follow badge:
    - checked=False: Douyin red (#FE2C55) circle with crisp white '+'
    - checked=True:  White circle with subtle thin border and Douyin red (#FE2C55) '✓'
    """
    ss = 4
    hi = btn_diam * ss
    canvas = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)

    cx = hi / 2.0
    cy = hi / 2.0
    lw = max(5, int(round(hi * 0.125)))

    if not checked:
        d.ellipse([0, 0, hi - 1, hi - 1], fill=CTA_DOUYIN_RED)
        fg = (255, 255, 255, 255)
        arm = hi * 0.25
        d.line([(cx - arm, cy), (cx + arm, cy)], fill=fg, width=lw)
        d.line([(cx, cy - arm), (cx, cy + arm)], fill=fg, width=lw)
        r_cap = lw / 2.0
        for px, py in [(cx - arm, cy), (cx + arm, cy), (cx, cy - arm), (cx, cy + arm)]:
            d.ellipse([px - r_cap, py - r_cap, px + r_cap, py + r_cap], fill=fg)
    else:
        # Clean white circle (with subtle cool-gray outer edge for crispness over white ring)
        d.ellipse([0, 0, hi - 1, hi - 1], fill=(225, 228, 234, 255))
        pad = 2 * ss
        d.ellipse([pad, pad, hi - 1 - pad, hi - 1 - pad], fill=(255, 255, 255, 255))
        fg = CTA_DOUYIN_RED
        p1 = (cx - hi * 0.21, cy + hi * 0.02)
        p2 = (cx - hi * 0.04, cy + hi * 0.19)
        p3 = (cx + hi * 0.24, cy - hi * 0.16)
        d.line([p1, p2, p3], fill=fg, width=lw, joint="curve")
        r_cap = lw / 2.0
        for px, py in (p1, p2, p3):
            d.ellipse([px - r_cap, py - r_cap, px + r_cap, py + r_cap], fill=fg)

    return canvas.resize((btn_diam, btn_diam), Image.Resampling.LANCZOS)


# ---------------------------------------------------------------------------
# Background, Vignette, Static Title/Disclaimer Builders
# ---------------------------------------------------------------------------

def build_background(w: int, h: int) -> np.ndarray:
    """Deep-navy subtle vertical + radial studio gradient."""
    yy = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
    radial = np.clip(1.0 - (0.55 * (xx ** 2) + 0.65 * (yy ** 2)), 0.0, 1.0)
    outer = np.array(BG_COLOR_OUTER, dtype=np.float32)
    inner = np.array(BG_COLOR_INNER, dtype=np.float32)
    bg = outer + (inner - outer) * radial[:, :, None]
    return np.clip(bg, 0, 255).astype(np.uint8)


def build_window_vignette(win_w: int, win_h: int, scale: float) -> np.ndarray:
    """4-sided smoothstep alpha mask (win_h, win_w, 1) float32."""
    fade_top = max(1.0, WIN_FADE_TOP * scale)
    fade_bot = max(1.0, WIN_FADE_BOTTOM * scale)
    fade_side = max(1.0, WIN_FADE_SIDE * scale)

    y_idx = np.arange(win_h, dtype=np.float32)[:, None]
    x_idx = np.arange(win_w, dtype=np.float32)[None, :]

    a_top = smoothstep(0.0, fade_top, y_idx)
    a_bot = smoothstep(0.0, fade_bot, (win_h - 1.0) - y_idx)
    a_left = smoothstep(0.0, fade_side, x_idx)
    a_right = smoothstep(0.0, fade_side, (win_w - 1.0) - x_idx)

    mask = a_top * a_bot * a_left * a_right
    return mask[:, :, None].astype(np.float32)


def build_static_overlays(
    timeline: Dict[str, Any], fonts: FontManager, w: int, h: int, scale: float
) -> Tuple[Optional[CachedOverlay], Optional[CachedOverlay]]:
    """Build separate (top_title_overlay, bottom_disclaimer_overlay) so title can smoothly collapse into chapter bar."""
    top_ov: Optional[CachedOverlay] = None
    bot_ov: Optional[CachedOverlay] = None

    title = timeline.get("title") or {}
    line1 = str(title.get("line1", "") or "")
    line2 = str(title.get("line2", "") or "")
    tagline = str(title.get("tagline", "") or "")

    top_img = Image.new("RGBA", (w, int(round(470 * scale))), (0, 0, 0, 0))
    max_tw = int(round(TITLE_MAX_W * scale))

    if line1:
        f1 = fit_font_for_width(fonts, "bold", int(round(TITLE_L1_SIZE * scale)), line1, max_tw)
        draw_two_pass_text_with_shadow(
            top_img,
            (w / 2.0, TITLE_L1_Y * scale),
            line1,
            font=f1,
            fill=(255, 255, 255, 255),
            stroke_width=0,
            shadow_offset=(0, int(round(3 * scale))),
            shadow_alpha=215,
            shadow_blur=4.5 * scale,
        )

    if line2:
        f2 = fit_font_for_width(fonts, "light", int(round(TITLE_L2_SIZE * scale)), line2, max_tw)
        draw_two_pass_text_with_shadow(
            top_img,
            (w / 2.0, TITLE_L2_Y * scale),
            line2,
            font=f2,
            fill=(255, 255, 255, 255),
            stroke_width=max(1, int(round(1.5 * scale))),
            stroke_fill=(0, 0, 0, 155),
            shadow_offset=(0, int(round(3 * scale))),
            shadow_alpha=215,
            shadow_blur=4.5 * scale,
        )

    if tagline:
        ft = fit_font_for_width(fonts, "latin", int(round(TAGLINE_SIZE * scale)), tagline, max_tw)
        draw_two_pass_text_with_shadow(
            top_img,
            (w / 2.0, TAGLINE_Y * scale),
            tagline,
            font=ft,
            fill=(255, 255, 255, 255),
            stroke_width=max(1, int(round(1.5 * scale))),
            stroke_fill=(0, 0, 0, 175),
            shadow_offset=(0, int(round(2 * scale))),
            shadow_alpha=205,
            shadow_blur=3.5 * scale,
        )

    top_ov = pil_to_cached_overlay(top_img, pad=4)

    disc_lines = timeline.get("disclaimer") or []
    if disc_lines:
        band_y = int(round(1580 * scale))
        bot_img = Image.new("RGBA", (w, h - band_y), (0, 0, 0, 0))
        fd = fonts.get("demilight", int(round(DISCLAIMER_FONT_SIZE * scale)))
        step = int(round(DISCLAIMER_LINE_STEP * scale))
        cur_y = int(round(DISCLAIMER_TOP_Y * scale)) - band_y
        d_bot = ImageDraw.Draw(bot_img)
        for line in disc_lines:
            d_bot.text(
                (w / 2.0, cur_y),
                str(line),
                font=fd,
                fill=DISCLAIMER_COLOR,
                anchor="mt",
            )
            cur_y += step
        bot_ov = pil_to_cached_overlay(bot_img, pad=4)
        if bot_ov is not None:
            bot_ov.y += band_y

    return top_ov, bot_ov


# ---------------------------------------------------------------------------
# Avatar Face Framing & Video/Image Readers
# ---------------------------------------------------------------------------

@dataclass
class AvatarFraming:
    scaled_w: int
    scaled_h: int
    crop_x: int
    crop_y: int
    pad_l: int
    pad_r: int
    side_blend_mask: Optional[np.ndarray]


def detect_avatar_framing(
    video_path: str, win_w: int, win_h: int, scale: float
) -> AvatarFraming:
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open avatar video: {video_path}")
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    sample_indices = sorted(set([0, total_frames // 4, total_frames // 2, (3 * total_frames) // 4]))
    bboxes: List[Tuple[float, float, float, float]] = []

    try:
        import mediapipe as mp
        with mp.solutions.face_detection.FaceDetection(model_selection=1, min_detection_confidence=0.5) as fd:
            for idx in sample_indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ret, frame = cap.read()
                if not ret:
                    continue
                res = fd.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                if res.detections:
                    bb = res.detections[0].location_data.relative_bounding_box
                    bboxes.append((bb.xmin, bb.ymin, bb.width, bb.height))
    except Exception:
        pass

    if not bboxes:
        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        clf = cv2.CascadeClassifier(cascade_path)
        for idx in sample_indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ret, frame = cap.read()
            if not ret:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = clf.detectMultiScale(gray, 1.1, 4)
            if len(faces) > 0:
                fx, fy, fw, fh = max(faces, key=lambda r: r[2] * r[3])
                bboxes.append((fx / src_w, fy / src_h, fw / src_w, fh / src_h))
    cap.release()

    cover_scale = max(win_w / src_w, win_h / src_h)
    pad_l = 0
    pad_r = 0
    side_blend_mask: Optional[np.ndarray] = None

    if bboxes:
        avg_x, avg_y, avg_w, avg_h = np.mean(bboxes, axis=0)
        if avg_w > AVATAR_CLOSEUP_FACE_W:
            fit_scale = max(win_h / (src_h * 0.88), 0.76 * (win_w / src_w))
            s = min(cover_scale, fit_scale)
        elif avg_w < AVATAR_MIN_FACE_W and avg_w > 0.05:
            s = cover_scale * min(AVATAR_MAX_SCALE_UP, AVATAR_MIN_FACE_W / avg_w)
        else:
            s = cover_scale

        scaled_w = int(round(src_w * s))
        scaled_h = max(win_h, int(round(src_h * s)))

        face_cx = (avg_x + avg_w * 0.5) * scaled_w
        face_cy = (avg_y + avg_h * 0.5) * scaled_h

        vis_top = WIN_FADE_TOP * scale * 0.75
        vis_bot = win_h - WIN_FADE_BOTTOM * scale * 0.75
        target_cy = vis_top + AVATAR_FACE_Y_RATIO * (vis_bot - vis_top)

        crop_y = int(round(np.clip(face_cy - target_cy, 0, scaled_h - win_h)))
        if scaled_w >= win_w:
            crop_x = int(round(np.clip(face_cx - win_w * 0.5, 0, scaled_w - win_w)))
        else:
            crop_x = 0
            ideal_pad_l = int(round(win_w * 0.5 - face_cx))
            pad_l = max(0, min(win_w - scaled_w, ideal_pad_l))
            pad_r = win_w - scaled_w - pad_l
            m = np.zeros((win_h, win_w), dtype=np.float32)
            feather = max(8, int(round(28 * scale)))
            m[:, pad_l:pad_l + scaled_w] = 1.0
            m = cv2.GaussianBlur(m, (feather * 2 + 1, 1), 0)
            side_blend_mask = m[:, :, None]
    else:
        scaled_w = max(win_w, int(round(src_w * cover_scale)))
        scaled_h = max(win_h, int(round(src_h * cover_scale)))
        crop_x = (scaled_w - win_w) // 2
        crop_y = max(0, int((scaled_h - win_h) * 0.35))

    return AvatarFraming(
        scaled_w=scaled_w,
        scaled_h=scaled_h,
        crop_x=crop_x,
        crop_y=crop_y,
        pad_l=pad_l,
        pad_r=pad_r,
        side_blend_mask=side_blend_mask,
    )


def apply_avatar_framing(rgb: np.ndarray, fr: AvatarFraming, win_w: int, win_h: int) -> np.ndarray:
    if (rgb.shape[1], rgb.shape[0]) != (fr.scaled_w, fr.scaled_h):
        interp = cv2.INTER_LANCZOS4 if fr.scaled_w > rgb.shape[1] else cv2.INTER_AREA
        rgb = cv2.resize(rgb, (fr.scaled_w, fr.scaled_h), interpolation=interp)
    if fr.side_blend_mask is None:
        return rgb[fr.crop_y:fr.crop_y + win_h, fr.crop_x:fr.crop_x + win_w].copy()

    sub = rgb[fr.crop_y:fr.crop_y + win_h, :]
    ext = cv2.copyMakeBorder(sub, 0, 0, fr.pad_l, fr.pad_r, cv2.BORDER_REFLECT_101)
    blurred = cv2.GaussianBlur(ext, (51, 51), 0).astype(np.float32) * 0.84
    m = fr.side_blend_mask
    comp = ext.astype(np.float32) * m + blurred * (1.0 - m)
    return np.clip(comp, 0, 255).astype(np.uint8)


def crop_cover_rgb(frame_rgb: np.ndarray, dst_w: int, dst_h: int) -> np.ndarray:
    h, w = frame_rgb.shape[:2]
    s = max(dst_w / w, dst_h / h)
    nw, nh = max(dst_w, int(round(w * s))), max(dst_h, int(round(h * s)))
    if (nw, nh) != (w, h):
        resized = cv2.resize(frame_rgb, (nw, nh), interpolation=cv2.INTER_LINEAR)
    else:
        resized = frame_rgb
    x0 = (nw - dst_w) // 2
    y0 = (nh - dst_h) // 2
    return resized[y0:y0 + dst_h, x0:x0 + dst_w]


def render_image_motion_rgb(
    img_rgb: np.ndarray,
    dst_w: int,
    dst_h: int,
    progress: float,
    motion: str,
) -> np.ndarray:
    p = max(0.0, min(1.0, progress))
    ih, iw = img_rgb.shape[:2]
    base_scale = max(dst_w / iw, dst_h / ih)

    zoom = 1.0
    pan_x_frac = 0.5
    pan_y_frac = 0.5

    if motion == "kenburns_in":
        zoom = 1.0 + 0.10 * p
    elif motion == "kenburns_out":
        zoom = 1.10 - 0.10 * p
    elif motion == "pan_left":
        zoom = 1.12
        pan_x_frac = 0.85 - 0.70 * p
    elif motion == "pan_right":
        zoom = 1.12
        pan_x_frac = 0.15 + 0.70 * p
    else:
        zoom = 1.0

    eff_scale = base_scale * zoom
    crop_w = min(float(iw), dst_w / eff_scale)
    crop_h = min(float(ih), dst_h / eff_scale)
    slack_x = max(0.0, iw - crop_w)
    slack_y = max(0.0, ih - crop_h)
    x0 = slack_x * pan_x_frac
    y0 = slack_y * pan_y_frac

    M = np.array(
        [[dst_w / crop_w, 0.0, -x0 * (dst_w / crop_w)],
         [0.0, dst_h / crop_h, -y0 * (dst_h / crop_h)]],
        dtype=np.float32,
    )
    return cv2.warpAffine(img_rgb, M, (dst_w, dst_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)


RENDER_CACHE_SCHEMA = "v5_chunk_render_2"
TITLE_COLLAPSE_DUR_SEC = 0.40


class VisualSource:
    """Manages an image or muted video B-roll source with lazy open/close and optional start_offset."""

    def __init__(self, spec: Dict[str, Any], base_dir: Path, target_w: int, target_h: int) -> None:
        self.start = float(spec["start"])
        self.end = float(spec["end"])
        self.vtype = spec.get("type", "broll_full")
        self.motion = spec.get("motion", "none")
        self.start_offset = max(0.0, float(spec.get("start_offset", 0.0) or 0.0))
        self.fade_in = True
        self.fade_out = True
        self.src = resolve_path(spec["src"], base_dir)
        self.target_w = target_w
        self.target_h = target_h
        if not self.src or not os.path.isfile(self.src):
            raise FileNotFoundError(f"Visual asset not found: {spec.get('src')} -> {self.src}")

        ext = Path(self.src).suffix.lower()
        self.is_video = ext in {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
        self.img_rgb: Optional[np.ndarray] = None
        self.cap: Optional[cv2.VideoCapture] = None
        self.vid_fps = DEFAULT_FPS
        self.vid_frames = 1
        self._opened = False
        self._last_vid_idx = -1
        self._cached_vid_frame: Optional[np.ndarray] = None

    def _ensure_open(self) -> None:
        if self._opened:
            return
        self._opened = True
        if self.is_video:
            self.cap = cv2.VideoCapture(self.src)
            self.vid_fps = self.cap.get(cv2.CAP_PROP_FPS) or DEFAULT_FPS
            self.vid_frames = max(1, int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
        else:
            bgr = cv2.imread(self.src, cv2.IMREAD_COLOR)
            if bgr is None:
                raise RuntimeError(f"Failed to read image: {self.src}")
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            max_dim = max(self.target_w, self.target_h) * 2
            ih, iw = rgb.shape[:2]
            if max(ih, iw) > max_dim:
                ds = max_dim / max(ih, iw)
                rgb = cv2.resize(rgb, (int(iw * ds), int(ih * ds)), interpolation=cv2.INTER_AREA)
            self.img_rgb = rgb

    def get_frame(self, t: float) -> np.ndarray:
        self._ensure_open()
        dur = max(1e-3, self.end - self.start)
        rel_t = max(0.0, t - self.start)
        if not self.is_video:
            assert self.img_rgb is not None
            return render_image_motion_rgb(
                self.img_rgb, self.target_w, self.target_h, rel_t / dur, self.motion
            )

        assert self.cap is not None
        vid_idx = int((rel_t + self.start_offset) * self.vid_fps) % self.vid_frames
        if vid_idx == self._last_vid_idx and self._cached_vid_frame is not None:
            return self._cached_vid_frame
        if vid_idx != self._last_vid_idx + 1:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, vid_idx)
        ret, bgr = self.cap.read()
        if not ret:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ret, bgr = self.cap.read()
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        cropped = crop_cover_rgb(rgb, self.target_w, self.target_h)
        self._last_vid_idx = vid_idx
        self._cached_vid_frame = cropped
        return cropped

    def alpha_at(self, t: float) -> float:
        if t < self.start or t >= self.end:
            return 0.0
        a_in = min(1.0, (t - self.start) / VISUAL_FADE_SEC) if self.fade_in else 1.0
        a_out = min(1.0, (self.end - t) / VISUAL_FADE_SEC) if self.fade_out else 1.0
        return min(a_in, a_out)

    def close(self) -> None:
        if self.cap is not None:
            self.cap.release()
            self.cap = None
        self.img_rgb = None
        self._cached_vid_frame = None
        self._opened = False


class InfoCardSource:
    """Manages a programmatic info_card with discrete progress-step caching (only 3-4 PIL renders per card)."""

    def __init__(
        self,
        spec: Dict[str, Any],
        fonts: FontManager,
        win_w: int,
        win_h: int,
        win_y: int,
        scale: float,
        card_y1: Optional[int] = None,
    ) -> None:
        self.start = float(spec["start"])
        self.end = float(spec["end"])
        self.card_spec = dict(spec.get("card_spec") or {})
        self.fonts = fonts
        self.win_w = win_w
        self.win_h = win_h
        self.win_y = win_y
        self.scale = scale
        self.card_y1 = card_y1
        self.fade_in = True
        self.fade_out = True
        tpl = str(self.card_spec.get("template") or "bullet_points")
        if tpl == "compare_table":
            self._steps = max(1, len(self.card_spec.get("rows") or []))
        elif tpl == "timeline_steps":
            self._steps = max(1, len(self.card_spec.get("steps") or []))
        elif tpl == "metric_callout":
            self._steps = 1
        else:
            self._steps = max(1, len(self.card_spec.get("items") or []))
        self._cache: Dict[int, np.ndarray] = {}

    def alpha_at(self, t: float) -> float:
        if t < self.start or t >= self.end:
            return 0.0
        a_in = min(1.0, (t - self.start) / VISUAL_FADE_SEC) if self.fade_in else 1.0
        a_out = min(1.0, (self.end - t) / VISUAL_FADE_SEC) if self.fade_out else 1.0
        return min(a_in, a_out)

    def get_frame(self, t: float) -> np.ndarray:
        dur = max(1e-3, self.end - self.start)
        p = max(0.0, min(0.999, (t - self.start) / dur))
        bucket = min(self._steps - 1, int(p * self._steps))
        if bucket not in self._cache:
            rep_p = (bucket + 0.5) / float(self._steps)
            self._cache[bucket] = render_info_card_frame(
                self.card_spec,
                self.fonts,
                self.win_w,
                self.win_h,
                self.win_y,
                self.scale,
                progress=rep_p,
                card_y1=self.card_y1,
            )
        return self._cache[bucket]

    def close(self) -> None:
        self._cache.clear()


class AvatarTrackReader:
    """Unified lazy avatar reader supporting both legacy full avatar.video and v5 per-anchor avatar.chunks."""

    def __init__(
        self,
        avatar_cfg: Dict[str, Any],
        base_dir: Path,
        win_w: int,
        win_h: int,
        scale: float,
        fps: int,
        win_start_sec: float = 0.0,
        win_end_sec: float = 1e9,
    ) -> None:
        self.win_w = win_w
        self.win_h = win_h
        self.scale = scale
        self.fps = fps
        self.chunk_mode = False
        self.chunks: List[Dict[str, Any]] = []
        self.full_video_path: Optional[str] = None
        self.full_cap: Optional[cv2.VideoCapture] = None
        self.full_fps: float = float(fps)
        self.full_framing: Optional[AvatarFraming] = None
        self._full_last_idx = -1
        self._full_last_win: Optional[np.ndarray] = None

        self._active_chunk_idx = -1
        self._active_chunk_cap: Optional[cv2.VideoCapture] = None
        self._active_chunk_last_idx = -1
        self._active_chunk_last_win: Optional[np.ndarray] = None
        self._framing_cache: Dict[str, AvatarFraming] = {}

        raw_chunks = avatar_cfg.get("chunks") or []
        if raw_chunks:
            self.chunk_mode = True
            for c in raw_chunks:
                c_src = resolve_path(c.get("src_mp4") or c.get("video"), base_dir)
                if not c_src or not os.path.isfile(c_src):
                    raise FileNotFoundError(f"Avatar anchor clip not found: {c.get('src_mp4')} -> {c_src}")
                c_start = float(c.get("start_sec", c.get("f0", 0) / float(fps)))
                c_end = float(c.get("end_sec", c.get("f1", 0) / float(fps)))
                if c_end >= win_start_sec - 1.0 and c_start <= win_end_sec + 1.0:
                    self.chunks.append({
                        "seg_id": str(c.get("seg_id") or ""),
                        "f0": int(c.get("f0", round(c_start * fps))),
                        "f1": int(c.get("f1", round(c_end * fps))),
                        "start_sec": c_start,
                        "end_sec": c_end,
                        "zoom": float(c.get("zoom", 1.0) or 1.0),
                        "src_mp4": c_src,
                    })
            self.chunks.sort(key=lambda x: x["f0"])
        else:
            self.full_video_path = resolve_path(avatar_cfg.get("video"), base_dir)
            if not self.full_video_path or not os.path.isfile(self.full_video_path):
                raise FileNotFoundError(f"Avatar video not found: {self.full_video_path}")
            self.full_framing = detect_avatar_framing(self.full_video_path, win_w, win_h, scale)
            self.full_cap = cv2.VideoCapture(self.full_video_path)
            self.full_fps = self.full_cap.get(cv2.CAP_PROP_FPS) or float(fps)

    def _apply_zoom(self, win_rgb: np.ndarray, zoom: float) -> np.ndarray:
        if zoom <= 1.005:
            return win_rgb
        h, w = win_rgb.shape[:2]
        cw = max(16, int(round(w / zoom)))
        ch = max(16, int(round(h / zoom)))
        x0 = (w - cw) // 2
        y0 = max(0, int(round((h - ch) * 0.35)))
        crop = win_rgb[y0:y0 + ch, x0:x0 + cw]
        return cv2.resize(crop, (w, h), interpolation=cv2.INTER_LANCZOS4)

    def _get_chunk_framing(self, src_mp4: str) -> AvatarFraming:
        if src_mp4 not in self._framing_cache:
            self._framing_cache[src_mp4] = detect_avatar_framing(src_mp4, self.win_w, self.win_h, self.scale)
        return self._framing_cache[src_mp4]

    def get_frame(self, f_idx: int, t: float) -> np.ndarray:
        if self.chunk_mode:
            if not self.chunks:
                return np.full((self.win_h, self.win_w, 3), BG_COLOR_INNER, dtype=np.uint8)
            match_i: Optional[int] = None
            for i, c in enumerate(self.chunks):
                if c["f0"] <= f_idx < c["f1"]:
                    match_i = i
                    break
            if match_i is None:
                # Subtle boundary tolerance (+/- 4 frames) so transitions never flash black
                for i, c in enumerate(self.chunks):
                    if c["f0"] - 4 <= f_idx <= c["f1"] + 4:
                        match_i = i
                        break
            if match_i is None:
                if self._active_chunk_last_win is not None:
                    return self._active_chunk_last_win
                return np.full((self.win_h, self.win_w, 3), BG_COLOR_INNER, dtype=np.uint8)

            c = self.chunks[match_i]
            if match_i != self._active_chunk_idx:
                if self._active_chunk_cap is not None:
                    self._active_chunk_cap.release()
                self._active_chunk_cap = cv2.VideoCapture(c["src_mp4"])
                self._active_chunk_idx = match_i
                self._active_chunk_last_idx = -1
                self._active_chunk_last_win = None

            assert self._active_chunk_cap is not None
            total_c_frames = max(1, int(self._active_chunk_cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
            local_idx = max(0, min(total_c_frames - 1, f_idx - c["f0"]))
            if local_idx != self._active_chunk_last_idx or self._active_chunk_last_win is None:
                if local_idx != self._active_chunk_last_idx + 1:
                    self._active_chunk_cap.set(cv2.CAP_PROP_POS_FRAMES, local_idx)
                ret, bgr = self._active_chunk_cap.read()
                if ret:
                    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                    fr = self._get_chunk_framing(c["src_mp4"])
                    framed = apply_avatar_framing(rgb, fr, self.win_w, self.win_h)
                    self._active_chunk_last_win = self._apply_zoom(framed, c["zoom"])
                elif self._active_chunk_last_win is None:
                    self._active_chunk_last_win = np.zeros((self.win_h, self.win_w, 3), dtype=np.uint8)
                self._active_chunk_last_idx = local_idx
            return self._active_chunk_last_win

        # Legacy full-video mode
        assert self.full_cap is not None and self.full_framing is not None
        av_idx = int(round(t * self.full_fps))
        if av_idx != self._full_last_idx or self._full_last_win is None:
            if av_idx != self._full_last_idx + 1:
                self.full_cap.set(cv2.CAP_PROP_POS_FRAMES, av_idx)
            ret, bgr = self.full_cap.read()
            if ret:
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                self._full_last_win = apply_avatar_framing(rgb, self.full_framing, self.win_w, self.win_h)
            elif self._full_last_win is None:
                self._full_last_win = np.zeros((self.win_h, self.win_w, 3), dtype=np.uint8)
            self._full_last_idx = av_idx
        return self._full_last_win

    def close(self) -> None:
        if self.full_cap is not None:
            self.full_cap.release()
            self.full_cap = None
        if self._active_chunk_cap is not None:
            self._active_chunk_cap.release()
            self._active_chunk_cap = None
        self._full_last_win = None
        self._active_chunk_last_win = None


def build_pip_frame_template(pip_w: int, pip_h: int, radius: int, border_w: int) -> Tuple[np.ndarray, np.ndarray]:
    outer_img = Image.new("L", (pip_w, pip_h), 0)
    ImageDraw.Draw(outer_img).rounded_rectangle([0, 0, pip_w - 1, pip_h - 1], radius=radius, fill=255)

    inner_img = Image.new("L", (pip_w, pip_h), 0)
    ImageDraw.Draw(inner_img).rounded_rectangle(
        [border_w, border_w, pip_w - 1 - border_w, pip_h - 1 - border_w],
        radius=max(2, radius - border_w),
        fill=255,
    )

    outer_a = np.asarray(outer_img, dtype=np.float32)[:, :, None] / 255.0
    inner_a = np.asarray(inner_img, dtype=np.float32)[:, :, None] / 255.0
    border_a = np.clip(outer_a - inner_a, 0.0, 1.0)
    return inner_a, border_a


def _build_audio_ffmpeg_args(
    voice_path: str,
    bgm_path: Optional[str],
    voice_gain_db: float,
    bgm_gain_db: float,
    bgm_muted: bool,
    video_input_index: int = 0,
    voice_input_index: int = 1,
) -> Tuple[List[str], List[str]]:
    """Build exact v4 red-line audio inputs + filter args (0dB pan=stereo|c0=c0|c1=c0, -32dB sidechain BGM)."""
    extra_inputs: List[str] = ["-i", voice_path]
    voice_is_mono = False
    try:
        ch_out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels", "-of", "default=noprint_wrappers=1:nokey=1", voice_path],
            text=True,
        ).strip()
        voice_is_mono = (int(ch_out) == 1)
    except Exception:
        pass
    voice_pan = "pan=stereo|c0=c0|c1=c0," if voice_is_mono else ""
    voice_vol = f"volume={voice_gain_db:.1f}dB," if abs(voice_gain_db) > 0.05 else ""

    if bgm_path and os.path.isfile(bgm_path) and not bgm_muted and bgm_gain_db > -55.0:
        bgm_input_index = voice_input_index + 1
        extra_inputs += ["-stream_loop", "-1", "-i", bgm_path]
        filter_complex = (
            f"[{voice_input_index}:a]{voice_pan}{voice_vol}aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,asplit=2[v_main][v_sc];"
            f"[{bgm_input_index}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,volume={bgm_gain_db:.1f}dB[bgm_att];"
            f"[bgm_att][v_sc]sidechaincompress=threshold=0.02:ratio=6:attack=50:release=400:makeup=1[bgm_ducked];"
            f"[v_main][bgm_ducked]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.89:attack=0.1:release=50:level=disabled[aout]"
        )
        map_args = ["-filter_complex", filter_complex, "-map", f"{video_input_index}:v:0", "-map", "[aout]"]
    else:
        map_args = [
            "-af", f"{voice_pan}{voice_vol}aresample=44100,aformat=channel_layouts=stereo,alimiter=limit=0.89:attack=0.1:release=50:level=disabled",
            "-map", f"{video_input_index}:v:0",
            "-map", f"{voice_input_index}:a:0",
        ]
    return extra_inputs, map_args


def _render_frame_range_to_pipe(
    tl: Dict[str, Any],
    base_dir: Path,
    f_start: int,
    f_end: int,
    total_dur: float,
    ffmpeg_cmd: List[str],
) -> None:
    """Core compositor for frames [f_start, f_end). Loads ONLY assets overlapping this window and closes them on exit."""
    canvas_cfg = tl.get("canvas") or {}
    W = int(canvas_cfg.get("w", REF_W))
    H = int(canvas_cfg.get("h", REF_H))
    fps = int(canvas_cfg.get("fps", DEFAULT_FPS))
    scale = W / float(REF_W)

    win_x = int(round(WIN_X * scale))
    win_y = int(round(WIN_Y * scale))
    win_w = int(round(WIN_W * scale))
    win_h = int(round(WIN_H * scale))

    pip_w = int(round(win_w * PIP_W_RATIO))
    pip_h = int(round(PIP_H * scale))
    pip_x = (win_w - pip_w) // 2
    pip_y = int(round(PIP_Y * scale)) - win_y
    pip_radius = max(4, int(round(PIP_RADIUS * scale)))
    pip_border = max(1, int(round(PIP_BORDER_W * scale)))

    win_start_sec = f_start / float(fps)
    win_end_sec = f_end / float(fps)

    fonts = FontManager()
    bg_rgb = build_background(W, H)
    bg_win_f32 = bg_rgb[win_y:win_y + win_h, win_x:win_x + win_w].astype(np.float32)
    win_alpha = build_window_vignette(win_w, win_h, scale)

    top_title_ov, bot_disc_ov = build_static_overlays(tl, fonts, W, H, scale)
    chapters = list(tl.get("chapters") or [])
    raw_hold = tl.get("title_hold_sec")
    enable_chapter_collapse = bool(chapters) and len(chapters) >= 2 and (raw_hold is not None) and float(raw_hold) > 0
    title_hold_sec = float(raw_hold) if enable_chapter_collapse else 1e9

    sub_style = tl.get("subtitle_style") or {}
    sub_font_style = str(sub_style.get("font") or "songti_bold")
    sub_font_size = int(round(float(sub_style.get("font_size") or SUB_FONT_SIZE)))
    sub_center_y = int(round(float(sub_style.get("center_y") or SUB_CENTER_Y)))
    guide_font_size = max(sub_font_size + 5, int(round(GUIDE_FONT_SIZE * (sub_font_size / float(SUB_FONT_SIZE)))))

    # Filter subtitles & guides strictly overlapping this window
    sub_entries: List[Tuple[float, float, Optional[CachedOverlay]]] = []
    for s in tl.get("subtitles") or []:
        s0, s1 = float(s["start"]), float(s["end"])
        if s1 < win_start_sec - 0.1 or s0 > win_end_sec + 0.1:
            continue
        ov = render_subtitle_overlay(
            str(s.get("text", "")),
            s.get("highlight") or [],
            fonts, W, H, scale,
            font_size_base=sub_font_size,
            center_y_base=sub_center_y,
            font_style=sub_font_style,
        )
        sub_entries.append((s0, s1, ov))

    guide_entries: List[Tuple[float, float, Optional[CachedOverlay]]] = []
    for g in tl.get("guides") or []:
        g0, g1 = float(g["start"]), float(g["end"])
        if g1 < win_start_sec - 0.1 or g0 > win_end_sec + 0.1:
            continue
        g_ov = render_subtitle_overlay(
            str(g.get("text", "")),
            g.get("highlight") or [],
            fonts, W, H, scale,
            font_size_base=guide_font_size,
            center_y_base=sub_center_y,
            font_style=sub_font_style,
        )
        guide_entries.append((g0, g1, g_ov))

    # Ending CTA (only allocate when window overlaps CTA!)
    cta_cfg = tl.get("cta") or {}
    cta_start = float(cta_cfg.get("start", 0.0))
    cta_end = float(cta_cfg.get("end", 0.0))
    cta_enabled = (cta_end > cta_start) and (cta_end >= win_start_sec - 0.2 and cta_start <= win_end_sec + 0.2)

    cta_avatar_img: Optional[Image.Image] = None
    cta_avatar_settled_ov: Optional[CachedOverlay] = None
    cta_btn_plus_img: Optional[Image.Image] = None
    cta_btn_check_img: Optional[Image.Image] = None
    cta_btn_plus_ov: Optional[CachedOverlay] = None
    cta_btn_check_ov: Optional[CachedOverlay] = None
    cta_text_ov: Optional[CachedOverlay] = None

    cta_cx = W // 2
    cta_cy = int(round(CTA_AVATAR_CY * scale))
    cta_diam = int(round(CTA_AVATAR_DIAM * scale))
    cta_ring_w = max(4, int(round(CTA_RING_W * scale)))
    cta_btn_diam = max(20, int(round(CTA_FOLLOW_BTN_DIAM * scale)))
    ring_center_r = cta_diam / 2.0 + cta_ring_w / 2.0
    btn_cx = cta_cx
    btn_cy = int(round(cta_cy + ring_center_r))

    avatar_cfg = tl.get("avatar") or {}
    fallback_av_for_cta = resolve_path(avatar_cfg.get("video"), base_dir) or ""
    if not fallback_av_for_cta and (avatar_cfg.get("chunks") or []):
        fallback_av_for_cta = resolve_path(avatar_cfg["chunks"][0].get("src_mp4"), base_dir) or ""

    if cta_enabled:
        raw_av_path = cta_cfg.get("avatar_image") or cta_cfg.get("avatar")
        cta_avatar_src = resolve_path(raw_av_path, base_dir)
        if not cta_avatar_src:
            default_av = RENDER_DIR / "cta_avatar.jpg"
            if default_av.is_file():
                cta_avatar_src = str(default_av)
        sq_avatar = load_cta_avatar_square(cta_avatar_src, fallback_av_for_cta)
        cta_avatar_img = build_circular_avatar_rgba(sq_avatar, cta_diam, cta_ring_w)
        cta_avatar_settled_ov = rgba_image_to_overlay(cta_avatar_img, cta_cx, cta_cy)

        cta_btn_plus_img = build_follow_badge_rgba(cta_btn_diam, checked=False)
        cta_btn_check_img = build_follow_badge_rgba(cta_btn_diam, checked=True)
        cta_btn_plus_ov = rgba_image_to_overlay(cta_btn_plus_img, btn_cx, btn_cy)
        cta_btn_check_ov = rgba_image_to_overlay(cta_btn_check_img, btn_cx, btn_cy)

        cta_text = str(
            cta_cfg.get("cta_text")
            or (cta_cfg.get("lines")[0] if cta_cfg.get("lines") else "")
            or CTA_DEFAULT_TEXT
        )
        if cta_text.strip():
            cta_text_ov = render_subtitle_overlay(
                cta_text, [], fonts, W, H, scale,
                font_size_base=CTA_TEXT_SIZE,
                center_y_base=CTA_TEXT_Y,
                stroke_w_base=CTA_TEXT_STROKE_W,
                font_style="bold",
            )

    pip_inner_a, pip_border_a = build_pip_frame_template(pip_w, pip_h, pip_radius, pip_border)

    # Filter & instantiate visuals + info_cards overlapping this window
    visuals_full: List[Any] = []
    visuals_pip: List[VisualSource] = []
    for v in tl.get("visuals") or []:
        vs0, vs1 = float(v["start"]), float(v["end"])
        if vs1 < win_start_sec - 0.25 or vs0 > win_end_sec + 0.25:
            continue
        vtype = v.get("type", "broll_full")
        if vtype == "broll_pip":
            visuals_pip.append(VisualSource(v, base_dir, pip_w, pip_h))
        else:
            visuals_full.append(VisualSource(v, base_dir, win_w, win_h))

    card_safe_y1 = max(940, min(1320, sub_center_y - 96))
    for ic in tl.get("info_cards") or []:
        ic0, ic1 = float(ic["start"]), float(ic["end"])
        if ic1 < win_start_sec - 0.25 or ic0 > win_end_sec + 0.25:
            continue
        visuals_full.append(InfoCardSource(ic, fonts, win_w, win_h, win_y, scale, card_y1=card_safe_y1))

    visuals_full.sort(key=lambda x: x.start)
    for i in range(len(visuals_full) - 1):
        if abs(visuals_full[i + 1].start - visuals_full[i].end) <= 0.05:
            visuals_full[i].fade_out = False
            visuals_full[i + 1].fade_in = False

    av_reader = AvatarTrackReader(
        avatar_cfg, base_dir, win_w, win_h, scale, fps,
        win_start_sec=win_start_sec, win_end_sec=win_end_sec,
    )

    # Cache chapter bar overlay per 0.25s bucket (zero redraw cost on consecutive frames)
    chap_cache_bucket = -1
    chap_cached_ov: Optional[CachedOverlay] = None

    proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for f_idx in range(f_start, f_end):
            t = f_idx / float(fps)
            cta_active = cta_enabled and (cta_start <= t < cta_end)
            cta_screen_alpha = min(1.0, (t - cta_start) / CTA_FADE_SEC) if cta_active else 0.0

            frame_rgb = bg_rgb.copy()

            if cta_screen_alpha < 0.999:
                full_alpha = 0.0
                full_frame: Optional[np.ndarray] = None
                for vf in visuals_full:
                    a = vf.alpha_at(t)
                    if a > 0.0:
                        full_alpha = a
                        full_frame = vf.get_frame(t)
                        break

                if full_alpha < 0.999 or full_frame is None:
                    av_win = av_reader.get_frame(f_idx, t)
                    if full_frame is not None and full_alpha > 0.0:
                        win_rgb = cv2.addWeighted(av_win, 1.0 - full_alpha, full_frame, full_alpha, 0.0)
                    else:
                        win_rgb = av_win.copy()
                else:
                    win_rgb = full_frame.copy()

                for vp in visuals_pip:
                    pa = vp.alpha_at(t)
                    if pa > 0.0:
                        pip_src = vp.get_frame(t).astype(np.float32)
                        roi = win_rgb[pip_y:pip_y + pip_h, pip_x:pip_x + pip_w].astype(np.float32)
                        ia = pip_inner_a * pa
                        ba = pip_border_a * pa
                        comp = roi * (1.0 - ia - ba) + pip_src * ia + 255.0 * ba
                        win_rgb[pip_y:pip_y + pip_h, pip_x:pip_x + pip_w] = np.clip(comp, 0, 255).astype(np.uint8)
                        break

                eff_win_alpha = win_alpha * (1.0 - cta_screen_alpha)
                win_composited = win_rgb.astype(np.float32) * eff_win_alpha + bg_win_f32 * (1.0 - eff_win_alpha)
                frame_rgb[win_y:win_y + win_h, win_x:win_x + win_w] = np.clip(win_composited, 0, 255).astype(np.uint8)

            # Fullscreen CTA elements
            if cta_active and cta_avatar_img is not None:
                dt = t - cta_start
                av_opacity = min(1.0, dt / CTA_FADE_SEC)

                if dt < CTA_AVATAR_APPEAR_SEC:
                    sc = 0.86 + 0.14 * ease_out_cubic(dt / CTA_AVATAR_APPEAR_SEC)
                    nw = max(4, int(round(cta_avatar_img.width * sc)))
                    nh = max(4, int(round(cta_avatar_img.height * sc)))
                    av_ov = rgba_image_to_overlay(cta_avatar_img.resize((nw, nh), Image.Resampling.BILINEAR), cta_cx, cta_cy)
                    cur_btn_cy = int(round(cta_cy + ring_center_r * sc))
                else:
                    sc = 1.0
                    av_ov = cta_avatar_settled_ov
                    cur_btn_cy = btn_cy

                if av_ov is not None:
                    alpha_blend_overlay(frame_rgb, av_ov, av_opacity)

                flip_end = CTA_FOLLOW_FLIP_AT_SEC + CTA_FOLLOW_FLIP_DUR
                if dt < CTA_FOLLOW_FLIP_AT_SEC:
                    btn_src_img = cta_btn_plus_img
                    btn_settled_ov = cta_btn_plus_ov
                    sx, sy = sc, sc
                elif dt < flip_end:
                    p = (dt - CTA_FOLLOW_FLIP_AT_SEC) / CTA_FOLLOW_FLIP_DUR
                    btn_src_img = cta_btn_check_img if p >= 0.5 else cta_btn_plus_img
                    btn_settled_ov = None
                    sx = max(0.08, abs(math.cos(math.pi * p)))
                    sy = 1.0 + 0.14 * math.sin(math.pi * p)
                else:
                    btn_src_img = cta_btn_check_img
                    btn_settled_ov = cta_btn_check_ov
                    sx, sy = 1.0, 1.0

                if btn_settled_ov is not None and abs(sx - 1.0) < 0.005 and abs(sy - 1.0) < 0.005:
                    btn_ov = btn_settled_ov
                elif btn_src_img is not None:
                    bw = max(3, int(round(btn_src_img.width * sx)))
                    bh = max(3, int(round(btn_src_img.height * sy)))
                    btn_ov = rgba_image_to_overlay(btn_src_img.resize((bw, bh), Image.Resampling.BILINEAR), btn_cx, cur_btn_cy)
                else:
                    btn_ov = None

                if btn_ov is not None:
                    alpha_blend_overlay(frame_rgb, btn_ov, av_opacity)
                if cta_text_ov is not None:
                    alpha_blend_overlay(frame_rgb, cta_text_ov, av_opacity)

            # Top Header: full 2-line title for first title_hold_sec, then smoothly collapses to single-line chapter bar
            if not enable_chapter_collapse:
                if top_title_ov is not None:
                    alpha_blend_overlay(frame_rgb, top_title_ov, 1.0)
            else:
                if t <= title_hold_sec:
                    title_op, chap_op = 1.0, 0.0
                elif t < title_hold_sec + TITLE_COLLAPSE_DUR_SEC:
                    p_col = (t - title_hold_sec) / TITLE_COLLAPSE_DUR_SEC
                    title_op, chap_op = 1.0 - p_col, p_col
                else:
                    title_op, chap_op = 0.0, 1.0

                if title_op > 0.01 and top_title_ov is not None:
                    alpha_blend_overlay(frame_rgb, top_title_ov, title_op)
                if chap_op > 0.01:
                    bucket = int(t * 4.0)
                    if bucket != chap_cache_bucket or chap_cached_ov is None:
                        bx, by, brgb, balpha = render_chapter_bar_rgba(chapters, t, total_dur, fonts, W, scale)
                        chap_cached_ov = CachedOverlay(
                            x=bx, y=by, w=brgb.shape[1], h=brgb.shape[0], rgb=brgb, alpha=balpha
                        )
                        chap_cache_bucket = bucket
                    alpha_blend_overlay(frame_rgb, chap_cached_ov, chap_op)

            # Bottom 3-line disclaimer
            if bot_disc_ov is not None:
                alpha_blend_overlay(frame_rgb, bot_disc_ov, 1.0)

            # Subtitles / Guides
            if not cta_active:
                guide_drawn = False
                for g_start, g_end, g_ov in guide_entries:
                    if g_start <= t < g_end and g_ov is not None:
                        alpha_blend_overlay(frame_rgb, g_ov, 1.0)
                        guide_drawn = True
                        break
                if not guide_drawn:
                    for s_start, s_end, s_ov in sub_entries:
                        if s_start <= t < s_end and s_ov is not None:
                            alpha_blend_overlay(frame_rgb, s_ov, 1.0)
                            break

            proc.stdin.write(frame_rgb.tobytes())
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        stderr_bytes = proc.stderr.read() if proc.stderr else b""
        retcode = proc.wait()
        av_reader.close()
        for vf in visuals_full:
            vf.close()
        for vp in visuals_pip:
            vp.close()
        if retcode != 0:
            raise RuntimeError(f"ffmpeg failed (code {retcode}):\n{stderr_bytes.decode('utf-8', errors='replace')}")


def _file_stat_sig(p: Optional[str]) -> Optional[Tuple[str, int, int]]:
    if not p or not os.path.isfile(p):
        return None
    st = os.stat(p)
    return (os.path.abspath(p), int(st.st_size), int(st.st_mtime_ns))


def _compute_chunk_fingerprint(
    tl: Dict[str, Any],
    base_dir: Path,
    f_start: int,
    f_end: int,
    fps: int,
    total_dur: float,
) -> str:
    """Compute a strict content fingerprint for frames [f_start, f_end) so any edit invalidates only affected chunks."""
    w0 = f_start / float(fps)
    w1 = f_end / float(fps)

    def _overlaps(item: Dict[str, Any], pad: float = 0.25) -> bool:
        return float(item.get("end", 0.0)) >= w0 - pad and float(item.get("start", 0.0)) <= w1 + pad

    vis_slice = []
    for v in tl.get("visuals") or []:
        if _overlaps(v):
            rp = resolve_path(v.get("src"), base_dir)
            vis_slice.append({**v, "_stat": _file_stat_sig(rp)})

    cards_slice = [c for c in (tl.get("info_cards") or []) if _overlaps(c)]
    subs_slice = [
        s for s in (tl.get("subtitles") or [])
        if float(s.get("end", 0.0)) > w0 and float(s.get("start", 0.0)) < w1
    ]
    guides_slice = [
        g for g in (tl.get("guides") or [])
        if float(g.get("end", 0.0)) > w0 and float(g.get("start", 0.0)) < w1
    ]

    av_cfg = tl.get("avatar") or {}
    if av_cfg.get("chunks"):
        av_sig: Any = [
            {**c, "_stat": _file_stat_sig(resolve_path(c.get("src_mp4"), base_dir))}
            for c in av_cfg["chunks"]
            if float(c.get("end_sec", 0.0)) >= w0 - 0.5 and float(c.get("start_sec", 0.0)) <= w1 + 0.5
        ]
    else:
        av_sig = _file_stat_sig(resolve_path(av_cfg.get("video"), base_dir))

    cta = tl.get("cta") or {}
    cta_sig = None
    if float(cta.get("end", 0.0)) >= w0 - 0.2 and float(cta.get("start", 0.0)) <= w1 + 0.2:
        cta_sig = {**cta, "_stat": _file_stat_sig(resolve_path(cta.get("avatar_image") or cta.get("avatar"), base_dir))}

    payload = {
        "schema": RENDER_CACHE_SCHEMA,
        "f_start": f_start,
        "f_end": f_end,
        "total_dur": round(total_dur, 3),
        "canvas": tl.get("canvas"),
        "title": tl.get("title"),
        "title_hold_sec": tl.get("title_hold_sec"),
        "chapters": tl.get("chapters") or [],
        "disclaimer": tl.get("disclaimer") or [],
        "subtitle_style": tl.get("subtitle_style") or {},
        "visuals": vis_slice,
        "info_cards": cards_slice,
        "subtitles": subs_slice,
        "guides": guides_slice,
        "avatar": av_sig,
        "cta": cta_sig,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _render_chunk_worker(task: Dict[str, Any]) -> Tuple[int, str, float]:
    """Top-level spawn-safe worker rendering one pure-video segment [f_start, f_end) to an H.264 MP4 chunk."""
    t0 = time.perf_counter()
    tl = task["tl"]
    base_dir = Path(task["base_dir"])
    f_start = int(task["f_start"])
    f_end = int(task["f_end"])
    total_dur = float(task["total_dur"])
    out_mp4 = str(task["out_mp4"])
    tmp_mp4 = out_mp4 + f".tmp.{os.getpid()}.mp4"

    canvas_cfg = tl.get("canvas") or {}
    W = int(canvas_cfg.get("w", REF_W))
    H = int(canvas_cfg.get("h", REF_H))
    fps = int(canvas_cfg.get("fps", DEFAULT_FPS))

    ffmpeg_cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-f", "rawvideo",
        "-pix_fmt", "rgb24",
        "-s", f"{W}x{H}",
        "-r", str(fps),
        "-i", "pipe:0",
        "-an",
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "18",
        "-g", str(fps),
        "-keyint_min", str(fps),
        "-sc_threshold", "0",
        "-pix_fmt", "yuv420p",
        tmp_mp4,
    ]
    try:
        _render_frame_range_to_pipe(tl, base_dir, f_start, f_end, total_dur, ffmpeg_cmd)
        os.replace(tmp_mp4, out_mp4)
    except Exception:
        try:
            if os.path.exists(tmp_mp4):
                os.unlink(tmp_mp4)
        except Exception:
            pass
        raise
    return int(task["idx"]), out_mp4, round(time.perf_counter() - t0, 2)


def _prune_render_cache(cache_dir: Path, keep_files: set[str], max_extra: int = 24) -> None:
    """Keep active chunks plus up to max_extra recent cached chunks to bound disk usage."""
    if not cache_dir.is_dir():
        return
    extras = [p for p in cache_dir.glob("chunk_*.mp4") if p.name not in keep_files]
    if len(extras) <= max_extra:
        return
    extras.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for old in extras[max_extra:]:
        try:
            old.unlink(missing_ok=True)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Main Render Pipeline (Supports Single-Pass AND Parallel Chunked Cache Mode)
# ---------------------------------------------------------------------------

def render_video(
    timeline_path: str,
    output_path: str,
    cache_dir: Optional[str] = None,
    workers: Optional[int] = None,
    stats_out_path: Optional[str] = None,
) -> float:
    t0 = time.perf_counter()
    tl_file = Path(timeline_path).resolve()
    base_dir = tl_file.parent
    with open(tl_file, "r", encoding="utf-8") as f:
        tl = json.load(f)

    canvas_cfg = tl.get("canvas") or {}
    W = int(canvas_cfg.get("w", REF_W))
    H = int(canvas_cfg.get("h", REF_H))
    fps = int(canvas_cfg.get("fps", DEFAULT_FPS))

    avatar_cfg = tl.get("avatar") or {}
    avatar_video_fallback = resolve_path(avatar_cfg.get("video"), base_dir)
    if not (avatar_cfg.get("chunks") or []) and (not avatar_video_fallback or not os.path.isfile(avatar_video_fallback)):
        raise FileNotFoundError(f"Avatar video not found: {avatar_video_fallback}")

    audio_cfg = tl.get("audio") or {}
    voice_path = resolve_path(audio_cfg.get("voice"), base_dir)
    bgm_path = resolve_path(audio_cfg.get("bgm"), base_dir)
    bgm_gain_db = float(audio_cfg.get("bgm_gain_db", -32.0))
    voice_gain_db = float(audio_cfg.get("voice_gain_db", 0.0))
    bgm_muted = bool(audio_cfg.get("bgm_muted", False))

    temp_dir = tempfile.mkdtemp(prefix="dsh_render_")
    cache_hits = 0
    rendered_chunks = 1
    total_chunks = 1
    used_chunked_mode = False

    try:
        if not voice_path or not os.path.isfile(voice_path):
            if avatar_video_fallback and has_audio_stream(avatar_video_fallback):
                voice_path = os.path.join(temp_dir, "extracted_voice.wav")
                subprocess.run(
                    ["ffmpeg", "-y", "-i", avatar_video_fallback, "-vn", "-ac", "1", "-ar", "44100", voice_path],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            else:
                raise FileNotFoundError("No valid audio.voice and avatar video has no audio stream.")

        voice_dur = probe_media_duration(voice_path)
        total_frames = max(1, int(round(voice_dur * fps)))
        out_path_abs = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(out_path_abs), exist_ok=True)

        # Build frame segment partitions when cache_dir or render_segments is configured
        raw_segs = tl.get("render_segments") or []
        seg_ranges: List[Tuple[int, int]] = []
        if raw_segs:
            cur_f = 0
            for rs in raw_segs:
                fe = min(total_frames, max(cur_f, int(round(float(rs["end"]) * fps))))
                if fe > cur_f:
                    seg_ranges.append((cur_f, fe))
                    cur_f = fe
            if cur_f < total_frames:
                if seg_ranges:
                    seg_ranges[-1] = (seg_ranges[-1][0], total_frames)
                else:
                    seg_ranges.append((0, total_frames))
        elif cache_dir and total_frames >= fps * 25:
            # Default 20-second chunks when cache_dir is explicitly requested without render_segments
            step = fps * 20
            for fs in range(0, total_frames, step):
                seg_ranges.append((fs, min(total_frames, fs + step)))

        use_chunked = bool(cache_dir) and len(seg_ranges) >= 2
        if use_chunked:
            used_chunked_mode = True
            cdir = Path(cache_dir).resolve()
            cdir.mkdir(parents=True, exist_ok=True)
            total_chunks = len(seg_ranges)
            chunk_paths: List[str] = []
            keep_names: set[str] = set()
            to_render: List[Dict[str, Any]] = []

            for idx, (fs, fe) in enumerate(seg_ranges):
                fp = _compute_chunk_fingerprint(tl, base_dir, fs, fe, fps, voice_dur)
                cname = f"chunk_{idx:03d}_{fp[:12]}.mp4"
                cpath = cdir / cname
                chunk_paths.append(str(cpath))
                keep_names.add(cname)
                if cpath.is_file() and cpath.stat().st_size > 1000:
                    cache_hits += 1
                else:
                    to_render.append({
                        "idx": idx,
                        "tl": tl,
                        "base_dir": str(base_dir),
                        "f_start": fs,
                        "f_end": fe,
                        "total_dur": voice_dur,
                        "out_mp4": str(cpath),
                    })

            rendered_chunks = len(to_render)
            # Adapt default worker count to system RAM so 8GB Macs avoid swap pressure
            default_max_workers = 4
            try:
                mem_bytes = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip())
                if mem_bytes <= 10 * (1024 ** 3):
                    default_max_workers = 2
            except Exception:
                pass
            eff_workers = workers if workers is not None else min(default_max_workers, max(1, (os.cpu_count() or 2) // 2))
            eff_workers = max(1, min(eff_workers, max(1, rendered_chunks)))

            if rendered_chunks == 1 or eff_workers == 1:
                for task in to_render:
                    _render_chunk_worker(task)
            elif rendered_chunks > 1:
                with concurrent.futures.ProcessPoolExecutor(max_workers=eff_workers) as pool:
                    futs = [pool.submit(_render_chunk_worker, task) for task in to_render]
                    for fut in concurrent.futures.as_completed(futs):
                        fut.result()

            # Lossless video concat + single global audio mix (strictly preserving v4 audio red lines!)
            concat_txt = os.path.join(temp_dir, "chunks_concat.txt")
            with open(concat_txt, "w", encoding="utf-8") as cf:
                for cp in chunk_paths:
                    safe_p = cp.replace("'", "'\\''")
                    cf.write(f"file '{safe_p}'\n")

            extra_inputs, map_args = _build_audio_ffmpeg_args(
                voice_path, bgm_path, voice_gain_db, bgm_gain_db, bgm_muted,
                video_input_index=0, voice_input_index=1,
            )
            mux_cmd = [
                "ffmpeg", "-nostdin", "-y", "-v", "error",
                "-f", "concat", "-safe", "0", "-i", concat_txt,
                *extra_inputs,
                *map_args,
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart",
                out_path_abs,
            ]
            subprocess.run(mux_cmd, check=True, stdin=subprocess.DEVNULL)
            _prune_render_cache(cdir, keep_names)
        else:
            extra_inputs, map_args = _build_audio_ffmpeg_args(
                voice_path, bgm_path, voice_gain_db, bgm_gain_db, bgm_muted,
                video_input_index=0, voice_input_index=1,
            )
            ffmpeg_cmd = [
                "ffmpeg", "-nostdin", "-y", "-v", "error",
                "-f", "rawvideo", "-pix_fmt", "rgb24",
                "-s", f"{W}x{H}", "-r", str(fps), "-i", "pipe:0",
                *extra_inputs,
                *map_args,
                "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k",
                "-shortest", "-movflags", "+faststart",
                out_path_abs,
            ]
            _render_frame_range_to_pipe(tl, base_dir, 0, total_frames, voice_dur, ffmpeg_cmd)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    elapsed = time.perf_counter() - t0
    stats = {
        "chunked_mode": used_chunked_mode,
        "total_chunks": total_chunks,
        "cache_hit_chunks": cache_hits,
        "rendered_chunks": rendered_chunks,
        "total_frames": total_frames,
        "voice_dur": round(voice_dur, 3),
        "elapsed_sec": round(elapsed, 2),
        "effective_fps": round(total_frames / max(elapsed, 1e-6), 1),
    }
    if stats_out_path:
        Path(stats_out_path).write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"Rendered {total_frames} frames ({voice_dur:.2f}s) to {out_path_abs} in {elapsed:.2f}s "
        f"({stats['effective_fps']:.1f} fps, mode={'chunked' if used_chunked_mode else 'single'}, "
        f"cache_hit={cache_hits}/{total_chunks})",
        flush=True,
    )
    return elapsed


def main() -> None:
    ap = argparse.ArgumentParser(description="Vertical video compositor (supports parallel chunked cache rendering)")
    ap.add_argument("timeline_json")
    ap.add_argument("out_mp4")
    ap.add_argument("--cache-dir", default=None, help="Enable per-segment fingerprint cache & parallel rendering")
    ap.add_argument("--workers", type=int, default=None, help="Parallel render worker count")
    ap.add_argument("--stats-out", default=None, help="Optional path to save render stats JSON")
    args = ap.parse_args()
    render_video(
        args.timeline_json,
        args.out_mp4,
        cache_dir=args.cache_dir,
        workers=args.workers,
        stats_out_path=args.stats_out,
    )


if __name__ == "__main__":
    main()
