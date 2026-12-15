#!/usr/bin/env python3
"""Clone an authorized voice sample into the customer's own MiniMax account and save voice_id to DATA_DIR."""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import tempfile
import urllib.request

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx

from pipeline.v4.common import atomic_write_json, clear_proxy_env
from pipeline.v4.runtime_paths import (
    ensure_standard_runtime_env,
    get_voice_override_path,
    require_provider_key,
    resolve_tool_bin,
    sanitize_secret_text,
)


def _extract_audio_clip(src: pathlib.Path, out_wav: pathlib.Path, start_sec: float = 2.0, dur_sec: float = 25.0) -> None:
    ffmpeg_bin = resolve_tool_bin("ffmpeg") or "ffmpeg"
    subprocess.run(
        [
            ffmpeg_bin, "-nostdin", "-y", "-v", "error",
            "-ss", f"{start_sec:.2f}", "-t", f"{dur_sec:.2f}",
            "-i", str(src), "-vn", "-ac", "1", "-ar", "44100",
            "-c:a", "pcm_s16le", str(out_wav),
        ],
        check=True,
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Clone authorized reference audio into customer's own MiniMax account")
    ap.add_argument("--source", required=True, help="Authorized reference audio (.wav/.mp3/.m4a) or clean base video (.mp4)")
    ap.add_argument("--voice-id", required=True, help="Target voice_id (8+ chars, starts with letter, e.g. my_anchor_v1)")
    ap.add_argument("--start-sec", type=float, default=2.0, help="Clip start offset when extracting from video")
    ap.add_argument("--dur-sec", type=float, default=25.0, help="Clip duration (10-30s recommended by MiniMax)")
    ap.add_argument("--no-save", action="store_true", help="Do not automatically update data/config/voice_preset.json")
    args = ap.parse_args()

    src = pathlib.Path(args.source).expanduser().resolve()
    if not src.is_file():
        raise SystemExit(f"找不到音频/底片文件: {src}")

    ensure_standard_runtime_env()
    clear_proxy_env()
    api_key = require_provider_key("minimax")

    with tempfile.TemporaryDirectory(prefix="mm_clone_") as td:
        wav_path = pathlib.Path(td) / "clone_ref.wav"
        print(f"[1/3] 提取干净单声道参考音频 ({args.dur_sec:.0f}s)...", flush=True)
        _extract_audio_clip(src, wav_path, start_sec=args.start_sec, dur_sec=args.dur_sec)

        print("[2/3] 上传参考音频到你自己的 MiniMax 账号...", flush=True)
        try:
            with wav_path.open("rb") as f_in:
                resp_up = httpx.post(
                    "https://api.minimaxi.com/v1/files/upload",
                    headers={"Authorization": f"Bearer {api_key}"},
                    data={"purpose": "voice_clone"},
                    files={"file": ("clone_ref.wav", f_in, "audio/wav")},
                    timeout=90.0,
                    trust_env=False,
                )
            resp_up.raise_for_status()
            up_res = resp_up.json()
        except Exception as exc:
            raise SystemExit(f"MiniMax 文件上传失败: {sanitize_secret_text(str(exc), [api_key])}") from None
        file_id = (up_res.get("file") or {}).get("file_id")
        if not file_id:
            raise SystemExit(f"MiniMax 文件上传失败: {sanitize_secret_text(json.dumps(up_res, ensure_ascii=False), [api_key])}")

        print(f"[3/3] 克隆音色 voice_id={args.voice_id} (file_id={file_id})...", flush=True)
        payload = {
            "file_id": file_id,
            "voice_id": args.voice_id,
            "need_noise_reduction": False,
            "need_volume_normalization": False,
        }
        try:
            resp_cl = httpx.post(
                "https://api.minimaxi.com/v1/voice_clone",
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
                json=payload,
                timeout=90.0,
                trust_env=False,
            )
            resp_cl.raise_for_status()
            cl_res = resp_cl.json()
        except Exception as exc:
            raise SystemExit(f"MiniMax 音色克隆失败: {sanitize_secret_text(str(exc), [api_key])}") from None
        br = cl_res.get("base_resp") or {}
        if br.get("status_code") != 0:
            raise SystemExit(f"MiniMax 音色克隆失败: {sanitize_secret_text(json.dumps(cl_res, ensure_ascii=False), [api_key])}")

    print(f"[OK] 音色克隆成功: voice_id={args.voice_id}")
    if not args.no_save:
        ov_path = get_voice_override_path() or (REPO_ROOT / "configs" / ".voice_preset_local.json")
        doc = json.loads(ov_path.read_text(encoding="utf-8")) if ov_path.is_file() else {}
        doc["voice_id"] = args.voice_id
        doc["voice_modify"] = None
        atomic_write_json(ov_path, doc)
        print(f"[OK] 已写入配置: {ov_path}（严格保留 voice_modify=null 音质红线）")


if __name__ == "__main__":
    main()
