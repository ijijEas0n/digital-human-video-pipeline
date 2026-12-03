#!/usr/bin/env python3
"""Generate standalone one-page batch_review.html for rapid audio / broll / final-video QA."""
from __future__ import annotations

import argparse
import html
import json
import pathlib
from typing import Any

from .common import PIPELINE_STEPS, utc_now_iso

STATUS_COLOR = {
    "done": "#16a34a",
    "waiting_review": "#d97706",
    "running": "#2563eb",
    "failed": "#dc2626",
    "pending": "#475569",
}


def _read_json(p: pathlib.Path) -> dict[str, Any]:
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def build_batch_review(batch_dir: pathlib.Path) -> pathlib.Path:
    batch_dir = batch_dir.resolve()
    run_dirs = sorted(
        d for d in batch_dir.iterdir()
        if d.is_dir() and ((d / "script.json").is_file() or (d / "state.json").is_file())
    )

    cards_html = []
    total_cost = 0.0
    done_cnt = 0

    for rd in run_dirs:
        state = _read_json(rd / "state.json")
        script = _read_json(rd / "script.json")
        qa = _read_json(rd / "audio_qa.json")
        verify = _read_json(rd / "verify_result.json")
        broll = _read_json(rd / "broll_plan.json")

        title_obj = script.get("title_recommended") or {}
        title = f"{title_obj.get('line1', '')} / {title_obj.get('line2', '')}".strip(" /") or rd.name
        cost = float((state.get("cost_cny") or {}).get("total", 0.0))
        total_cost += cost
        if state.get("overall_status") == "done":
            done_cnt += 1

        pills = []
        for s in PIPELINE_STEPS:
            st = ((state.get("steps") or {}).get(s) or {}).get("status", "pending")
            col = STATUS_COLOR.get(st, "#475569")
            pills.append(f'<span class="pill" style="background:{col}">{s}: {st}</span>')

        rel_prefix = rd.name
        audio_block = ""
        if (rd / "tts_paras/para_01.wav").is_file():
            audio_block = f"""
            <div class="media-box">
              <div class="label">开场音频试听 (para_01) & 全片音频</div>
              <audio controls preload="none" src="{rel_prefix}/tts_paras/para_01.wav"></audio>
              <audio controls preload="none" src="{rel_prefix}/voice.wav"></audio>
            </div>"""

        qa_warns = qa.get("warnings") or []
        qa_html = (
            '<div class="warn">⚠️ ' + "<br>".join(html.escape(w) for w in qa_warns) + "</div>"
            if qa_warns
            else ('<div class="ok">✅ 音频体检通过</div>' if qa else "")
        )

        thumbs_html = ""
        if (rd / "contact.jpg").is_file():
            thumbs_html += f'<div class="img-col"><div class="label">成片 12 帧预览</div><a href="{rel_prefix}/contact.jpg" target="_blank"><img src="{rel_prefix}/contact.jpg" loading="lazy"/></a></div>'
        if (rd / "broll_preview.jpg").is_file():
            thumbs_html += f'<div class="img-col"><div class="label">16 镜空镜排片 ({broll.get("video_shots",0)}视频+{broll.get("photo_shots",0)}图)</div><a href="{rel_prefix}/broll_preview.jpg" target="_blank"><img src="{rel_prefix}/broll_preview.jpg" loading="lazy"/></a></div>'

        video_link = ""
        if (rd / "final.mp4").is_file():
            aud = verify.get("final_audio") or {}
            video_link = (
                f'<div class="meta-row">'
                f'<b>成片：</b><code>{html.escape(str(rd / "final.mp4"))}</code> | '
                f'时长 {verify.get("final_dur","-")}s | {verify.get("final_size_mb","-")}MB | '
                f'RMS {aud.get("rms_db","-")}dB | Peak {aud.get("peak_db","-")}dB | '
                f'Clips {aud.get("clips","-")} | 同步差 {verify.get("av_diff","-")}s'
                f'</div>'
            )

        cards_html.append(f"""
        <section class="card">
          <div class="card-head">
            <div>
              <h2>{html.escape(rd.name)} — {html.escape(title)}</h2>
              <div class="pills">{''.join(pills)}</div>
            </div>
            <div class="cost">¥{cost:.2f}</div>
          </div>
          {video_link}
          {qa_html}
          {audio_block}
          <div class="img-row">{thumbs_html}</div>
        </section>""")

    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<title>批量审片看板 - {html.escape(batch_dir.name)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif; background:#0f172a; color:#e2e8f0; margin:0; padding:24px; }}
  header {{ display:flex; justify-content:space-between; align-items:center; border-bottom:1px solid #334155; padding-bottom:16px; margin-bottom:24px; }}
  h1 {{ margin:0; font-size:22px; }}
  .summary {{ color:#94a3b8; font-size:14px; }}
  .card {{ background:#1e293b; border:1px solid #334155; border-radius:12px; padding:18px; margin-bottom:20px; }}
  .card-head {{ display:flex; justify-content:space-between; align-items:flex-start; gap:12px; }}
  .card h2 {{ margin:0 0 8px 0; font-size:17px; color:#f8fafc; }}
  .pills {{ display:flex; flex-wrap:wrap; gap:6px; }}
  .pill {{ font-size:12px; padding:2px 8px; border-radius:999px; color:#fff; font-weight:600; }}
  .cost {{ font-size:18px; font-weight:700; color:#38bdf8; white-space:nowrap; }}
  .meta-row {{ margin-top:10px; font-size:13px; color:#cbd5e1; background:#0f172a; padding:8px 10px; border-radius:6px; }}
  .warn {{ margin-top:10px; background:#451a03; border:1px solid #d97706; color:#fde68a; padding:8px 10px; border-radius:6px; font-size:13px; }}
  .ok {{ margin-top:10px; background:#052e16; border:1px solid #16a34a; color:#bbf7d0; padding:6px 10px; border-radius:6px; font-size:13px; display:inline-block; }}
  .media-box {{ margin-top:12px; display:flex; flex-direction:column; gap:6px; }}
  .media-box audio {{ width:100%; max-width:520px; height:34px; }}
  .label {{ font-size:12px; color:#94a3b8; margin-bottom:4px; }}
  .img-row {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(320px, 1fr)); gap:14px; margin-top:14px; }}
  .img-col img {{ width:100%; border-radius:8px; border:1px solid #475569; }}
</style>
</head>
<body>
  <header>
    <div>
      <h1>批量审片看板：{html.escape(batch_dir.name)}</h1>
      <div class="summary">共 {len(run_dirs)} 条 | 已完成 {done_cnt} 条 | 累计费用 ¥{total_cost:.2f} | 生成时间 {utc_now_iso()}</div>
    </div>
  </header>
  {''.join(cards_html) if cards_html else '<p>暂无任务目录。</p>'}
</body>
</html>"""

    out_html = batch_dir / "batch_review.html"
    out_html.write_text(page, encoding="utf-8")
    print(f"[review] Generated {out_html} ({len(run_dirs)} items)", flush=True)
    return out_html


def main() -> None:
    ap = argparse.ArgumentParser(description="Build standalone batch_review.html")
    ap.add_argument("--batch-dir", required=True)
    args = ap.parse_args()
    build_batch_review(pathlib.Path(args.batch_dir))


if __name__ == "__main__":
    main()
