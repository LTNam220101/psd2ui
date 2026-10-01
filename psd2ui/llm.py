"""Minimal multi-provider LLM client (stdlib HTTP). Model spec: "<provider>:<model-id>".

  anthropic:<id>  ANTHROPIC_API_KEY  (ANTHROPIC_BASE_URL optional)
  gemini:<id>     GEMINI_API_KEY or GOOGLE_API_KEY
  openai:<id>     OPENAI_API_KEY     (OPENAI_BASE_URL optional: any OpenAI-compatible gateway)
"""

from __future__ import annotations

import base64
import io
import json
import os
import urllib.error
import urllib.request

from PIL import Image


class LLMError(RuntimeError):
    pass


def image_part(im: Image.Image, max_w: int = 1600) -> tuple[str, str]:
    """-> (media_type, base64) JPEG, downscaled to max_w to keep requests small."""
    im = im.convert("RGB")
    if im.width > max_w:
        im = im.resize((max_w, round(im.height * max_w / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return "image/jpeg", base64.b64encode(buf.getvalue()).decode()


def _post(url: str, headers: dict, body: dict, timeout: int) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise LLMError(f"{url} -> HTTP {e.code}: {e.read().decode(errors='ignore')[:800]}") from None
    except urllib.error.URLError as e:
        raise LLMError(f"{url} -> {e.reason}") from None


def _key(*names: str) -> str:
    for n in names:
        if os.environ.get(n):
            return os.environ[n]
    raise LLMError(f"missing API key: set {' or '.join(names)}")


def complete(model: str, prompt: str, images: list[Image.Image] = (), *, max_tokens: int = 32000,
             timeout: int = 900) -> str:
    if ":" not in model:
        raise LLMError(f"--model must be provider:model-id (anthropic|gemini|openai), got {model!r}")
    provider, mid = model.split(":", 1)
    parts = [image_part(im) for im in images]
    if provider == "anthropic":
        base = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
        content = [{"type": "image", "source": {"type": "base64", "media_type": mt, "data": d}} for mt, d in parts]
        content.append({"type": "text", "text": prompt})
        res = _post(f"{base}/v1/messages",
                    {"x-api-key": _key("ANTHROPIC_API_KEY"), "anthropic-version": "2023-06-01"},
                    {"model": mid, "max_tokens": max_tokens, "messages": [{"role": "user", "content": content}]},
                    timeout)
        text = "".join(b.get("text", "") for b in res.get("content", []) if b.get("type") == "text")
    elif provider == "gemini":
        key = _key("GEMINI_API_KEY", "GOOGLE_API_KEY")
        p = [{"inline_data": {"mime_type": mt, "data": d}} for mt, d in parts] + [{"text": prompt}]
        res = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{mid}:generateContent",
                    {"x-goog-api-key": key},
                    {"contents": [{"role": "user", "parts": p}], "generationConfig": {"maxOutputTokens": max_tokens}},
                    timeout)
        cands = res.get("candidates") or []
        if not cands:
            raise LLMError(f"gemini returned no candidates: {json.dumps(res)[:500]}")
        text = "".join(x.get("text", "") for x in cands[0].get("content", {}).get("parts", []))
    elif provider == "openai":
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        content = [{"type": "image_url", "image_url": {"url": f"data:{mt};base64,{d}"}} for mt, d in parts]
        content.append({"type": "text", "text": prompt})
        res = _post(f"{base}/chat/completions", {"authorization": f"Bearer {_key('OPENAI_API_KEY')}"},
                    {"model": mid, "messages": [{"role": "user", "content": content}]}, timeout)
        choices = res.get("choices") or []
        if not choices:
            raise LLMError(f"openai returned no choices: {json.dumps(res)[:500]}")
        text = choices[0]["message"].get("content") or ""
    else:
        raise LLMError(f"unknown provider {provider!r} (anthropic|gemini|openai)")
    if not text.strip():
        raise LLMError("empty response from model")
    return text
