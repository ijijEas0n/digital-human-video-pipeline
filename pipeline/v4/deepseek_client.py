#!/usr/bin/env python3
"""Minimal zero-dependency DeepSeek API client supporting deepseek-v4-pro (text/reasoning) & deepseek-flash (vision)."""
from __future__ import annotations

import base64
import json
import os
import pathlib
import re
import time
import urllib.request
from typing import Any

import cv2

from .common import clear_proxy_env
from .runtime_paths import read_provider_key, require_provider_key, sanitize_secret_text

API_URL = "https://api.deepseek.com/chat/completions"
ATLAS_API_URL = "https://api.atlascloud.ai/v1/chat/completions"


def extract_json_object(raw_text: str) -> Any:
    """Robustly parse JSON from model output, tolerating markdown fences or preamble text."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Empty model content (reasoning_tokens may have exhausted max_tokens)")
    # Try direct parse first
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Strip ```json ... ``` fence
    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if m:
        return json.loads(m.group(1).strip())
    # Fallback: find outermost { ... } or [ ... ]
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        i0 = text.find(open_ch)
        i1 = text.rfind(close_ch)
        if i0 != -1 and i1 > i0:
            try:
                return json.loads(text[i0 : i1 + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError(f"Could not extract valid JSON from response: {text[:300]}...")


def chat_completion(
    messages: list[dict[str, Any]],
    model: str = "deepseek-flash",
    max_tokens: int = 12288,
    temperature: float | None = None,
    json_mode: bool = False,
    timeout: int = 120,
    retries: int = 3,
) -> dict[str, Any]:
    """Call DeepSeek Chat Completions API (defaults to deepseek-flash)."""
    clear_proxy_env()
    api_key = require_provider_key("deepseek")
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if temperature is not None:
        body["temperature"] = temperature
    if json_mode:
        body["response_format"] = {"type": "json_object"}

    last_err = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                API_URL,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            msg = data["choices"][0]["message"]
            usage = data.get("usage") or {}
            # Rough CNY estimate (very conservative upper bound)
            p_tok = int(usage.get("prompt_tokens", 0))
            c_tok = int(usage.get("completion_tokens", 0))
            est_cny = round((p_tok * 0.002 + c_tok * 0.008) / 1000.0, 5)
            return {
                "content": msg.get("content") or "",
                "reasoning": msg.get("reasoning_content") or "",
                "usage": usage,
                "est_cny": est_cny,
                "model": model,
            }
        except Exception as e:
            last_err = sanitize_secret_text(str(e), [api_key])
            time.sleep(3 * attempt)
    raise RuntimeError(f"DeepSeek API call failed ({model}): {last_err}")


def chat_json(
    messages: list[dict[str, Any]],
    model: str = "deepseek-flash",
    max_tokens: int = 12288,
    timeout: int = 120,
) -> tuple[Any, dict[str, Any]]:
    # Smooth fallback to Atlas Cloud for pure-text JSON tasks when user only configured the 3 required keys
    is_text_only = all(isinstance(m.get("content"), str) for m in messages)
    if is_text_only and not read_provider_key("deepseek") and read_provider_key("atlascloud"):
        from .studio_config import load_studio_settings
        st = load_studio_settings()
        wcfg = (st.get("models") or {}).get("script_writer") or {}
        atlas_model = str(wcfg.get("model") or "google/gemini-3.7-flash") if str(wcfg.get("provider") or "").lower() == "atlascloud" else "google/gemini-3.7-flash"
        return chat_json_provider(
            messages,
            provider="atlascloud",
            model=atlas_model,
            max_tokens=max_tokens,
            timeout=timeout,
            fallback_provider=None,
            fallback_model=None,
        )
    last_err = None
    for attempt in range(1, 3):
        res = chat_completion(
            messages,
            model=model,
            max_tokens=max_tokens,
            json_mode=True,
            timeout=timeout,
        )
        try:
            parsed = extract_json_object(res["content"])
            return parsed, res
        except Exception as e:
            last_err = e
            time.sleep(2 * attempt)
    raise ValueError(f"JSON parse failed after 2 attempts: {last_err}")


def atlas_chat_completion(
    messages: list[dict[str, Any]],
    model: str = "google/gemini-3.7-flash",
    max_tokens: int = 12288,
    temperature: float | None = 0.55,
    timeout: int = 120,
    retries: int = 3,
) -> dict[str, Any]:
    """Call Atlas Cloud OpenAI-compatible Chat Completions API."""
    clear_proxy_env()
    api_key = require_provider_key("atlascloud")
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if temperature is not None:
        body["temperature"] = temperature

    last_err = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                ATLAS_API_URL,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": "curl/8.7.1",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            msg = data["choices"][0]["message"]
            usage = data.get("usage") or {}
            p_tok = int(usage.get("prompt_tokens", 0))
            c_tok = int(usage.get("completion_tokens", 0))
            # Atlas Cloud discounted pricing estimate in CNY (50% off Gemini 3.7/3.8 Flash; conservative fallback)
            if "gemini-3.7-flash" in model or "gemini-3.8-flash" in model:
                est_usd = (p_tok * 0.75 + c_tok * 3.75) / 1_000_000.0
            else:
                est_usd = (p_tok * 2.0 + c_tok * 10.0) / 1_000_000.0
            return {
                "content": msg.get("content") or "",
                "reasoning": msg.get("reasoning_content") or "",
                "usage": usage,
                "est_cny": round(est_usd * 7.25, 5),
                "model": model,
                "provider": "atlascloud",
            }
        except Exception as e:
            last_err = e
            time.sleep(3 * attempt)
    raise RuntimeError(f"Atlas Cloud API call failed ({model}): {last_err}")


def atlas_chat_completion_stream(
    messages: list[dict[str, Any]],
    model: str = "google/gemini-3.7-flash",
    max_tokens: int = 12288,
    temperature: float | None = 0.55,
    timeout: int = 180,
    on_chunk: Any | None = None,
) -> dict[str, Any]:
    """Stream Atlas Cloud Chat Completions over SSE so callers can incrementally parse outputs & report real progress."""
    clear_proxy_env()
    api_key = require_provider_key("atlascloud")
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": True,
    }
    if temperature is not None:
        body["temperature"] = temperature

    req = urllib.request.Request(
        ATLAS_API_URL,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "curl/8.7.1",
        },
        method="POST",
    )

    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    content_chars = 0
    reasoning_chars = 0
    usage: dict[str, Any] = {}

    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode("utf-8", errors="ignore").strip()
            if not line or not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                evt = json.loads(payload)
            except Exception:
                continue
            if isinstance(evt.get("usage"), dict) and evt["usage"]:
                usage = evt["usage"]
            choices = evt.get("choices") or []
            if not choices:
                continue
            delta = (choices[0] or {}).get("delta") or {}
            c_delta = str(delta.get("content") or "")
            r_delta = str(delta.get("reasoning_content") or delta.get("reasoning") or "")
            if c_delta:
                content_parts.append(c_delta)
                content_chars += len(c_delta)
            if r_delta:
                reasoning_parts.append(r_delta)
                reasoning_chars += len(r_delta)
            if (c_delta or r_delta) and callable(on_chunk):
                on_chunk(c_delta, r_delta, content_chars, reasoning_chars)

    full_content = "".join(content_parts)
    full_reasoning = "".join(reasoning_parts)
    if not usage:
        prompt_chars = sum(len(str(m.get("content") or "")) for m in messages)
        p_tok = int(prompt_chars / 2.2)
        c_tok = int((len(full_content) + len(full_reasoning)) / 1.8)
        usage = {"prompt_tokens": p_tok, "completion_tokens": c_tok, "estimated": True}
    else:
        p_tok = int(usage.get("prompt_tokens", 0))
        c_tok = int(usage.get("completion_tokens", 0))

    if "gemini-3.7-flash" in model or "gemini-3.8-flash" in model:
        est_usd = (p_tok * 0.75 + c_tok * 3.75) / 1_000_000.0
    else:
        est_usd = (p_tok * 2.0 + c_tok * 10.0) / 1_000_000.0

    return {
        "content": full_content,
        "reasoning": full_reasoning,
        "usage": usage,
        "est_cny": round(est_usd * 7.25, 5),
        "model": model,
        "provider": "atlascloud",
    }


def chat_json_provider(
    messages: list[dict[str, Any]],
    provider: str = "deepseek",
    model: str = "deepseek-flash",
    max_tokens: int = 12288,
    timeout: int = 120,
    fallback_provider: str | None = "deepseek",
    fallback_model: str | None = "deepseek-flash",
) -> tuple[Any, dict[str, Any]]:
    """Unified JSON chat helper supporting Atlas Cloud (Gemini 3.7 Flash, etc.) & DeepSeek with safe fallback."""
    use_provider = provider
    use_model = model
    if use_provider == "atlascloud" and not read_provider_key("atlascloud"):
        if fallback_provider and fallback_model:
            use_provider = fallback_provider
            use_model = fallback_model
    elif use_provider == "deepseek" and not read_provider_key("deepseek"):
        if fallback_provider == "atlascloud" and fallback_model and read_provider_key("atlascloud"):
            use_provider = "atlascloud"
            use_model = fallback_model
        elif read_provider_key("atlascloud"):
            use_provider = "atlascloud"
            use_model = "google/gemini-3.7-flash"

    if use_provider != "atlascloud":
        return chat_json(messages, model=use_model, max_tokens=max_tokens, timeout=timeout)

    last_err = None
    for attempt in range(1, 3):
        try:
            res = atlas_chat_completion(messages, model=use_model, max_tokens=max_tokens, timeout=timeout)
            parsed = extract_json_object(res["content"])
            return parsed, res
        except Exception as e:
            last_err = e
            time.sleep(2 * attempt)
    if fallback_provider and fallback_model and fallback_provider != "atlascloud":
        return chat_json(messages, model=fallback_model, max_tokens=max_tokens, timeout=timeout)
    raise ValueError(f"Atlas Cloud JSON parse failed after 2 attempts ({use_model}): {last_err}")


def _encode_image_b64(img_path: pathlib.Path, max_side: int = 1024) -> str:
    img = cv2.imread(str(img_path))
    if img is None:
        raise ValueError(f"Cannot read image: {img_path}")
    h, w = img.shape[:2]
    if max(h, w) > max_side:
        scale = max_side / float(max(h, w))
        img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise RuntimeError(f"Failed to JPEG-encode {img_path}")
    return base64.b64encode(buf.tobytes()).decode("ascii")


def vision_inspect_broll(
    image_path: pathlib.Path,
    model: str = "deepseek-flash",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Inspect a candidate B-roll image or 3-frame video strip for Chinese education talking-head fit."""
    b64 = _encode_image_b64(image_path, max_side=1024)
    prompt = (
        "你是中国高校保研/工科教育类短视频的素材审核编辑。请仔细观察这张图片（若是视频则为前中后3帧拼图），"
        "判断它是否适合作为中国高校保研口播视频的空镜素材，并严格输出纯 JSON（不要额外文字）：\n"
        "{\n"
        '  "approved": true或false,\n'
        '  "western_face": true或false（是否出现明显欧美/非东亚人正脸或近景人脸）,\n'
        '  "foreign_landmark": true或false（是否出现纽约/伦敦/迪拜等明显国外地标或英文街牌）,\n'
        '  "heavy_text_or_watermark": true或false（是否有明显水印、字幕条或杂乱大字）,\n'
        '  "quality_score": 1到5整数,\n'
        '  "school": "若能明确认出中国具体高校则填校名，否则填控制符空串",\n'
        '  "tags": ["3到6个简洁中文场景标签，如校园/实验室/代码/机械/面试/图书馆/城市/北京"],\n'
        '  "description": "一句客观中文描述画面内容",\n'
        '  "reject_reason": "若 approved 为 false，写明简短拒绝原因；通过则为空字符串"\n'
        "}\n"
        "审核原则：只要出现欧美正脸、明显国外地标、或严重水印/模糊，approved 必须为 false；"
        "手部特写、设备特写、代码屏幕、实验台、中国高校校园、通用现代地铁/城市风景且画质清晰则 approved 为 true。"
    )
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ],
    }]
    parsed, meta = chat_json(messages, model=model, max_tokens=2048, timeout=90)
    return parsed, meta
