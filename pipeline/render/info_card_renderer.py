#!/usr/bin/env python3
"""Programmatic info-card & WeChat Channels chapter progress bar renderer (1080x1920 safe zones)."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Brand palette matching render.py deep-navy studio style
CARD_BG_TOP = (20, 26, 38)
CARD_BG_BOT = (13, 17, 25)
CARD_PANEL_BG = (27, 35, 50, 232)
CARD_PANEL_ACTIVE_BG = (38, 49, 71, 246)
CARD_PANEL_BORDER = (255, 255, 255, 42)
CARD_PANEL_ACTIVE_BORDER = (255, 228, 56, 220)
ACCENT_YELLOW = (255, 228, 56, 255)      # #FFE438
ACCENT_BLUE = (114, 168, 255, 255)
TEXT_PRIMARY = (255, 255, 255, 255)
TEXT_SECONDARY = (212, 220, 234, 255)
TEXT_MUTED = (154, 164, 184, 255)

# WeChat Channels safe-zone geometry (in 1080x1920 reference pixels)
# Top y >= 432 clears opening 2-line title + tagline (TAGLINE_Y=381) and top vignette completely;
# Right x <= 948 clears WeChat Channels right interaction buttons; bottom y <= 1082 clears subtitles (center_y=1178)
SAFE_CARD_X0 = 56
SAFE_CARD_X1 = 948
SAFE_CARD_Y0 = 432
SAFE_CARD_Y1 = 1082

# Compact top chapter progress bar (below WeChat Channels top system bar y=0..115)
CHAPTER_BAR_Y0 = 132
CHAPTER_BAR_H = 66
CHAPTER_BAR_X0 = 44
CHAPTER_BAR_X1 = 1036


def _wrap_text_to_width(
    text: str, font: ImageFont.FreeTypeFont, max_w: float, max_lines: int = 3
) -> List[str]:
    text = str(text or "").strip()
    if not text:
        return []
    lines: List[str] = []
    cur = ""
    for ch in text:
        if ch == "\n":
            if cur:
                lines.append(cur)
                cur = ""
            continue
        cand = cur + ch
        if font.getlength(cand) <= max_w or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = ch
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    elif cur and len(lines) == max_lines:
        # Truncate last line neatly if overflow
        last = lines[-1]
        while len(last) > 2 and font.getlength(last + "…") > max_w:
            last = last[:-1]
        if last != lines[-1]:
            lines[-1] = last + "…"
    return lines


def _fit_single_line_font(fonts: Any, style: str, base_size: int, min_size: int, text: str, max_w: float) -> ImageFont.FreeTypeFont:
    sz = base_size
    while sz > min_size:
        f = fonts.get(style, sz)
        if f.getlength(text) <= max_w:
            return f
        sz -= 2
    return fonts.get(style, min_size)


def _build_card_backdrop(win_w: int, win_h: int) -> Image.Image:
    """Subtle studio navy vertical + spotlight gradient sized to the main render window."""
    yy = np.linspace(0.0, 1.0, win_h, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, win_w, dtype=np.float32)[None, :]
    top = np.array(CARD_BG_TOP, dtype=np.float32)
    bot = np.array(CARD_BG_BOT, dtype=np.float32)
    grad = top * (1.0 - yy[:, :, None]) + bot * yy[:, :, None]
    glow = np.clip(1.0 - (0.65 * (xx ** 2) + 0.9 * ((yy - 0.35) ** 2)), 0.0, 1.0)[:, :, None]
    rgb = np.clip(grad + glow * np.array([16.0, 24.0, 38.0], dtype=np.float32), 0, 255).astype(np.uint8)
    return Image.fromarray(rgb, mode="RGB").convert("RGBA")


def _draw_header(
    draw: ImageDraw.ImageDraw,
    fonts: Any,
    x0: int,
    y: int,
    max_w: int,
    kicker: str,
    heading: str,
    scale: float,
) -> int:
    """Draw kicker pill + bold heading + subtle divider, returning next available Y."""
    cur_y = y
    if kicker:
        fk = fonts.get("medium", int(round(28 * scale)))
        kw = int(math.ceil(fk.getlength(kicker)))
        pad_x = int(round(20 * scale))
        pad_y = int(round(8 * scale))
        pill_h = int(round(44 * scale))
        draw.rounded_rectangle(
            [x0, cur_y, x0 + kw + pad_x * 2, cur_y + pill_h],
            radius=int(round(22 * scale)),
            fill=(255, 228, 56, 36),
            outline=(255, 228, 56, 150),
            width=max(1, int(round(2 * scale))),
        )
        draw.text((x0 + pad_x, cur_y + pad_y - int(round(2 * scale))), kicker, font=fk, fill=ACCENT_YELLOW)
        cur_y += pill_h + int(round(16 * scale))

    if heading:
        fh = _fit_single_line_font(fonts, "bold", int(round(52 * scale)), int(round(34 * scale)), heading, max_w)
        lines = _wrap_text_to_width(heading, fh, max_w, max_lines=2)
        ascent, descent = fh.getmetrics()
        lh = ascent + descent + int(round(8 * scale))
        for ln in lines:
            draw.text((x0, cur_y), ln, font=fh, fill=TEXT_PRIMARY)
            cur_y += lh
        cur_y += int(round(10 * scale))

    # Crisp accent rule
    draw.rectangle(
        [x0, cur_y, x0 + int(round(88 * scale)), cur_y + max(3, int(round(5 * scale)))],
        fill=ACCENT_YELLOW,
    )
    draw.rectangle(
        [x0 + int(round(98 * scale)), cur_y + int(round(1 * scale)), x0 + max_w, cur_y + max(2, int(round(3 * scale)))],
        fill=(255, 255, 255, 34),
    )
    cur_y += int(round(24 * scale))
    return cur_y


def render_info_card_frame(
    card_spec: Dict[str, Any],
    fonts: Any,
    win_w: int,
    win_h: int,
    win_y_offset: int,
    scale: float,
    progress: float = 1.0,
    card_y0: Optional[int] = None,
    card_y1: Optional[int] = None,
) -> np.ndarray:
    """Render one RGB frame (win_h, win_w, 3) of a structured info card inside WeChat Channels safe bounds."""
    p = max(0.0, min(1.0, float(progress)))
    backdrop = _build_card_backdrop(win_w, win_h)
    # Draw all translucent panels & text onto a clean transparent RGBA layer, then alpha_composite onto backdrop
    # so semi-transparent fills blend accurately instead of having raw alpha stripped by convert("RGB")!
    layer = Image.new("RGBA", (win_w, win_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer, "RGBA")

    # Convert global safe-zone coords into window-local coords
    ref_y0 = SAFE_CARD_Y0 if card_y0 is None else int(card_y0)
    ref_y1 = SAFE_CARD_Y1 if card_y1 is None else int(card_y1)
    x0 = int(round(SAFE_CARD_X0 * scale))
    x1 = min(win_w - int(round(40 * scale)), int(round(SAFE_CARD_X1 * scale)))
    y0 = max(int(round(160 * scale)), int(round(ref_y0 * scale)) - win_y_offset)
    y1 = min(win_h - int(round(36 * scale)), int(round(ref_y1 * scale)) - win_y_offset)
    content_w = max(200, x1 - x0)

    tpl = str(card_spec.get("template") or "bullet_points")
    kicker = str(card_spec.get("kicker") or "核心要点").strip()
    heading = str(card_spec.get("heading") or "").strip()

    cur_y = _draw_header(draw, fonts, x0, y0, content_w, kicker, heading, scale)
    avail_h = max(200, y1 - cur_y)

    if tpl == "compare_table":
        cols = [str(c) for c in (card_spec.get("columns") or ["维度", "常见误区", "更优策略"])][:3]
        rows = [list(r) for r in (card_spec.get("rows") or [])][:4]
        n_cols = max(2, len(cols))
        col_ws = (
            [int(content_w * 0.28), int(content_w * 0.36), content_w - int(content_w * 0.64)]
            if n_cols == 3
            else [int(content_w * 0.38), content_w - int(content_w * 0.38)]
        )
        hdr_h = int(round(68 * scale))
        row_h = min(int(round(132 * scale)), max(int(round(88 * scale)), (avail_h - hdr_h - int(round(16 * scale))) // max(1, len(rows))))
        table_h = hdr_h + row_h * len(rows)
        start_y = cur_y + max(0, (avail_h - table_h) // 4)

        # Outer table container
        draw.rounded_rectangle(
            [x0, start_y, x0 + content_w, start_y + table_h],
            radius=int(round(20 * scale)),
            fill=(24, 32, 47, 240),
            outline=(255, 255, 255, 56),
            width=max(1, int(round(2 * scale))),
        )
        # Header band
        draw.rounded_rectangle(
            [x0, start_y, x0 + content_w, start_y + hdr_h],
            radius=int(round(20 * scale)),
            fill=(36, 47, 68, 250),
        )
        draw.rectangle([x0, start_y + hdr_h - int(round(18 * scale)), x0 + content_w, start_y + hdr_h], fill=(36, 47, 68, 250))

        f_hdr = fonts.get("bold", int(round(31 * scale)))
        f_cell = fonts.get("medium", int(round(29 * scale)))
        cx = x0
        for ci, cname in enumerate(cols[:n_cols]):
            cw = col_ws[ci]
            fill_c = ACCENT_YELLOW if ci == n_cols - 1 else TEXT_PRIMARY
            draw.text((cx + int(round(20 * scale)), start_y + int(round(19 * scale))), cname, font=f_hdr, fill=fill_c)
            if ci > 0:
                draw.line([(cx, start_y), (cx, start_y + table_h)], fill=(255, 255, 255, 32), width=max(1, int(round(2 * scale))))
            cx += cw

        active_row = min(len(rows) - 1, int(p * len(rows))) if rows else -1
        for ri, row in enumerate(rows):
            ry = start_y + hdr_h + ri * row_h
            if ri == active_row:
                # Subtle warm-navy highlight + left yellow accent bar (high contrast for white/yellow text)
                draw.rectangle([x0 + 2, ry + 1, x0 + content_w - 2, ry + row_h - 1], fill=(48, 58, 78, 245))
                draw.rectangle([x0 + 2, ry + 1, x0 + int(round(9 * scale)), ry + row_h - 1], fill=ACCENT_YELLOW)
            draw.line([(x0, ry), (x0 + content_w, ry)], fill=(255, 255, 255, 32), width=max(1, int(round(2 * scale))))
            cx = x0
            for ci in range(n_cols):
                cw = col_ws[ci]
                cell_txt = str(row[ci]) if ci < len(row) else "—"
                wrapped = _wrap_text_to_width(cell_txt, f_cell, cw - int(round(36 * scale)), max_lines=2)
                c_color = ACCENT_YELLOW if (ci == n_cols - 1 and ri <= active_row) else (TEXT_PRIMARY if ci == 0 else TEXT_SECONDARY)
                ascent, descent = f_cell.getmetrics()
                lh = ascent + descent + int(round(6 * scale))
                ty = ry + max(int(round(14 * scale)), (row_h - lh * len(wrapped)) // 2)
                for ln in wrapped:
                    draw.text((cx + int(round(20 * scale)), ty), ln, font=f_cell, fill=c_color)
                    ty += lh
                cx += cw

    elif tpl == "metric_callout":
        metric = str(card_spec.get("metric") or heading or "关键结论").strip()
        subtext = str(card_spec.get("subtext") or "").strip()
        note = str(card_spec.get("note") or "").strip()

        fm = _fit_single_line_font(fonts, "bold", int(round(118 * scale)), int(round(56 * scale)), metric, content_w - int(round(80 * scale)))
        mw = fm.getlength(metric)
        m_asc, m_desc = fm.getmetrics()
        metric_h = m_asc + m_desc

        fs = fonts.get("medium", int(round(38 * scale)))
        s_lines = _wrap_text_to_width(subtext, fs, content_w - int(round(96 * scale)), max_lines=3) if subtext else []
        s_asc, s_desc = fs.getmetrics()
        slh = s_asc + s_desc + int(round(12 * scale))
        sub_h = len(s_lines) * slh

        fn = fonts.get("regular", int(round(28 * scale)))
        n_lines = _wrap_text_to_width(note, fn, content_w - int(round(96 * scale)), max_lines=2) if note else []
        n_asc, n_desc = fn.getmetrics()
        nlh = n_asc + n_desc + int(round(8 * scale))
        note_h = len(n_lines) * nlh

        top_pad = int(round(60 * scale))
        gap_m_s = int(round(34 * scale)) if s_lines else 0
        gap_s_n = int(round(28 * scale)) if (n_lines and (s_lines or metric)) else 0
        bot_pad = int(round(44 * scale))
        needed_h = top_pad + metric_h + gap_m_s + sub_h + gap_s_n + note_h + bot_pad
        max_box_h = max(int(round(320 * scale)), avail_h - int(round(16 * scale)))

        # If cramped with 3 subtext lines + note, shrink subtext slightly so note NEVER overlaps subtext
        if needed_h > max_box_h and subtext:
            fs = fonts.get("medium", int(round(32 * scale)))
            s_lines = _wrap_text_to_width(subtext, fs, content_w - int(round(96 * scale)), max_lines=2)
            s_asc, s_desc = fs.getmetrics()
            slh = s_asc + s_desc + int(round(10 * scale))
            sub_h = len(s_lines) * slh
            top_pad = int(round(44 * scale))
            gap_m_s = int(round(24 * scale))
            gap_s_n = int(round(20 * scale)) if n_lines else 0
            bot_pad = int(round(32 * scale))
            needed_h = top_pad + metric_h + gap_m_s + sub_h + gap_s_n + note_h + bot_pad

        box_h = min(max_box_h, max(int(round(360 * scale)), needed_h))
        by0 = cur_y + max(0, (avail_h - box_h) // 3)
        draw.rounded_rectangle(
            [x0, by0, x0 + content_w, by0 + box_h],
            radius=int(round(28 * scale)),
            fill=CARD_PANEL_ACTIVE_BG,
            outline=CARD_PANEL_ACTIVE_BORDER,
            width=max(2, int(round(3 * scale))),
        )

        # Vertically center content block neatly inside box without ever letting note collide with subtext
        inner_h = metric_h + gap_m_s + sub_h + gap_s_n + note_h
        my = by0 + max(int(round(34 * scale)), (box_h - inner_h) // 2)
        draw.text((x0 + (content_w - mw) / 2.0, my), metric, font=fm, fill=ACCENT_YELLOW)

        sub_y = my + metric_h + gap_m_s
        for ln in s_lines:
            lw = fs.getlength(ln)
            draw.text((x0 + (content_w - lw) / 2.0, sub_y), ln, font=fs, fill=TEXT_PRIMARY)
            sub_y += slh

        if n_lines:
            ny = max(sub_y + gap_s_n, by0 + box_h - bot_pad - note_h)
            # Clamp inside box bottom while strictly staying below subtext
            ny = min(ny, max(sub_y + int(round(14 * scale)), by0 + box_h - note_h - int(round(20 * scale))))
            for ln in n_lines:
                lw = fn.getlength(ln)
                draw.text((x0 + (content_w - lw) / 2.0, ny), ln, font=fn, fill=TEXT_MUTED)
                ny += nlh

    elif tpl == "timeline_steps":
        steps = list(card_spec.get("steps") or [])[:4]
        if not steps:
            steps = [{"stage": "第1步", "detail": heading}]
        n = len(steps)
        gap = int(round(18 * scale))
        item_h = min(int(round(142 * scale)), max(int(round(98 * scale)), (avail_h - gap * (n - 1)) // n))
        total_h = n * item_h + (n - 1) * gap
        sy = cur_y + max(0, (avail_h - total_h) // 4)
        active_idx = min(n - 1, int(p * n))

        line_x = x0 + int(round(36 * scale))
        if n > 1:
            draw.line(
                [(line_x, sy + item_h // 2), (line_x, sy + total_h - item_h // 2)],
                fill=(255, 255, 255, 54),
                width=max(2, int(round(4 * scale))),
            )

        f_stage = fonts.get("bold", int(round(32 * scale)))
        f_det = fonts.get("medium", int(round(34 * scale)))
        for idx, st in enumerate(steps):
            iy = sy + idx * (item_h + gap)
            is_act = idx <= active_idx
            is_cur = idx == active_idx
            r_dot = int(round(20 * scale))
            cy = iy + item_h // 2
            draw.ellipse(
                [line_x - r_dot, cy - r_dot, line_x + r_dot, cy + r_dot],
                fill=ACCENT_YELLOW if is_act else (52, 64, 88, 255),
                outline=(255, 255, 255, 200) if is_cur else (255, 255, 255, 70),
                width=max(2, int(round(3 * scale))),
            )
            f_num = fonts.get("bold", int(round(24 * scale)))
            num_s = str(idx + 1)
            nw = f_num.getlength(num_s)
            draw.text((line_x - nw / 2.0, cy - int(round(14 * scale))), num_s, font=f_num, fill=(14, 18, 24, 255) if is_act else TEXT_SECONDARY)

            card_x = x0 + int(round(84 * scale))
            card_w = content_w - int(round(84 * scale))
            draw.rounded_rectangle(
                [card_x, iy, card_x + card_w, iy + item_h],
                radius=int(round(20 * scale)),
                fill=CARD_PANEL_ACTIVE_BG if is_cur else CARD_PANEL_BG,
                outline=CARD_PANEL_ACTIVE_BORDER if is_cur else CARD_PANEL_BORDER,
                width=max(1, int(round(2.5 * scale if is_cur else 1.5 * scale))),
            )
            stage_txt = str(st.get("stage") or f"阶段{idx + 1}")
            det_txt = str(st.get("detail") or "")
            draw.text((card_x + int(round(28 * scale)), iy + int(round(14 * scale))), stage_txt, font=f_stage, fill=ACCENT_YELLOW if is_act else TEXT_MUTED)
            d_lines = _wrap_text_to_width(det_txt, f_det, card_w - int(round(56 * scale)), max_lines=2)
            dy = iy + int(round(56 * scale))
            for ln in d_lines:
                draw.text((card_x + int(round(28 * scale)), dy), ln, font=f_det, fill=TEXT_PRIMARY if is_act else TEXT_SECONDARY)
                dy += int(round(40 * scale))

    else:
        # Default: bullet_points with progressive highlight
        items = [str(x) for x in (card_spec.get("items") or []) if str(x).strip()][:4]
        if not items:
            items = [heading or "核心要点"]
        n = len(items)
        gap = int(round(18 * scale))
        item_h = min(int(round(142 * scale)), max(int(round(98 * scale)), (avail_h - gap * (n - 1)) // n))
        total_h = n * item_h + (n - 1) * gap
        sy = cur_y + max(0, (avail_h - total_h) // 4)
        active_idx = min(n - 1, int(p * n))

        f_idx = fonts.get("bold", int(round(34 * scale)))
        f_item = fonts.get("medium", int(round(38 * scale)))
        for idx, txt in enumerate(items):
            iy = sy + idx * (item_h + gap)
            is_cur = idx == active_idx
            is_seen = idx <= active_idx
            draw.rounded_rectangle(
                [x0, iy, x0 + content_w, iy + item_h],
                radius=int(round(22 * scale)),
                fill=CARD_PANEL_ACTIVE_BG if is_cur else CARD_PANEL_BG,
                outline=CARD_PANEL_ACTIVE_BORDER if is_cur else CARD_PANEL_BORDER,
                width=max(1, int(round(2.5 * scale if is_cur else 1.5 * scale))),
            )
            bar_w = max(5, int(round(9 * scale)))
            draw.rounded_rectangle(
                [x0 + int(round(16 * scale)), iy + int(round(22 * scale)), x0 + int(round(16 * scale)) + bar_w, iy + item_h - int(round(22 * scale))],
                radius=bar_w // 2,
                fill=ACCENT_YELLOW if is_seen else (100, 114, 140, 140),
            )
            tag = f"0{idx + 1}"
            draw.text((x0 + int(round(44 * scale)), iy + (item_h - int(round(40 * scale))) // 2), tag, font=f_idx, fill=ACCENT_YELLOW if is_seen else TEXT_MUTED)
            tx = x0 + int(round(116 * scale))
            t_lines = _wrap_text_to_width(txt, f_item, content_w - int(round(146 * scale)), max_lines=2)
            ascent, descent = f_item.getmetrics()
            lh = ascent + descent + int(round(10 * scale))
            ty = iy + max(int(round(16 * scale)), (item_h - lh * len(t_lines)) // 2)
            for ln in t_lines:
                draw.text((tx, ty), ln, font=f_item, fill=TEXT_PRIMARY if is_seen else TEXT_SECONDARY)
                ty += lh

    composed = Image.alpha_composite(backdrop, layer)
    return np.asarray(composed.convert("RGB"), dtype=np.uint8)


def render_chapter_bar_rgba(
    chapters: List[Dict[str, Any]],
    current_t: float,
    total_dur: float,
    fonts: Any,
    canvas_w: int,
    scale: float,
) -> Tuple[int, int, np.ndarray, np.ndarray]:
    """Render compact single-line WeChat Channels top chapter progress bar.

    Returns (x, y, rgb_uint8, alpha_float32) ready for direct alpha blending.
    """
    bar_x0 = int(round(CHAPTER_BAR_X0 * scale))
    bar_x1 = min(canvas_w - bar_x0, int(round(CHAPTER_BAR_X1 * scale)))
    bar_w = max(240, bar_x1 - bar_x0)
    bar_h = int(round(CHAPTER_BAR_H * scale))
    bar_y0 = int(round(CHAPTER_BAR_Y0 * scale))

    img = Image.new("RGBA", (bar_w, bar_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")

    # Frosted dark pill backing
    draw.rounded_rectangle(
        [0, 0, bar_w - 1, bar_h - 1],
        radius=int(round(18 * scale)),
        fill=(14, 18, 26, 205),
        outline=(255, 255, 255, 42),
        width=max(1, int(round(1.5 * scale))),
    )

    n = max(1, len(chapters))
    seg_w = bar_w / float(n)
    active_idx = 0
    for idx, ch in enumerate(chapters):
        if float(ch.get("start", 0.0)) <= current_t:
            active_idx = idx

    f_act = fonts.get("bold", int(round(25 * scale)))
    f_dim = fonts.get("medium", int(round(24 * scale)))
    track_h = max(3, int(round(5 * scale)))
    track_y = bar_h - track_h - int(round(3 * scale))

    for idx, ch in enumerate(chapters):
        sx0 = int(round(idx * seg_w))
        sx1 = int(round((idx + 1) * seg_w))
        is_act = idx == active_idx
        is_done = idx < active_idx

        if is_act:
            draw.rounded_rectangle(
                [sx0 + int(round(4 * scale)), int(round(5 * scale)), sx1 - int(round(4 * scale)), bar_h - int(round(10 * scale))],
                radius=int(round(12 * scale)),
                fill=(255, 255, 255, 26),
            )

        label = f"{idx + 1}.{str(ch.get('label') or '')}"
        max_lbl_w = (sx1 - sx0) - int(round(16 * scale))
        f_use = _fit_single_line_font(fonts, "bold" if is_act else "medium", int(round(25 * scale)), int(round(16 * scale)), label, max_lbl_w)
        lw = f_use.getlength(label)
        asc, desc = f_use.getmetrics()
        tx = sx0 + ((sx1 - sx0) - lw) / 2.0
        ty = (bar_h - track_h - (asc + desc)) / 2.0 - int(round(1 * scale))
        color = TEXT_PRIMARY if is_act else (TEXT_SECONDARY if is_done else TEXT_MUTED)
        draw.text((tx, ty), label, font=f_use, fill=color)

        if idx > 0:
            draw.line([(sx0, int(round(14 * scale))), (sx0, bar_h - int(round(18 * scale)))], fill=(255, 255, 255, 26), width=1)

    # Bottom continuous yellow progress line across chapters
    overall_p = max(0.0, min(1.0, current_t / max(0.1, total_dur)))
    # Map proportionally within active chapter segment so bar matches chapter label exactly
    if chapters:
        ch_cur = chapters[active_idx]
        c_st = float(ch_cur.get("start", 0.0))
        c_en = float(ch_cur.get("end", total_dur))
        local_p = max(0.0, min(1.0, (current_t - c_st) / max(0.1, c_en - c_st)))
        overall_p = (active_idx + local_p) / float(n)

    pad_t = int(round(12 * scale))
    track_w = max(10, bar_w - pad_t * 2)
    draw.rounded_rectangle(
        [pad_t, track_y, pad_t + track_w, track_y + track_h],
        radius=track_h // 2,
        fill=(255, 255, 255, 32),
    )
    fill_w = max(track_h, int(round(track_w * overall_p)))
    draw.rounded_rectangle(
        [pad_t, track_y, pad_t + fill_w, track_y + track_h],
        radius=track_h // 2,
        fill=ACCENT_YELLOW,
    )

    arr = np.asarray(img, dtype=np.uint8)
    rgb = arr[:, :, :3].copy()
    alpha = (arr[:, :, 3:4].astype(np.float32)) / 255.0
    return bar_x0, bar_y0, rgb, alpha
