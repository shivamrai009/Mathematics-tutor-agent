"""One small client for any OpenAI-compatible provider, with fallback and a disk cache.

Free options that work out of the box (set the key in .env):
  github      GITHUB_TOKEN        GitHub Models (GPT-4o class, free with a GitHub account)
  groq        GROQ_API_KEY        Groq (Qwen 3.8 vision + gpt-oss, very fast)
  openrouter  OPENROUTER_API_KEY  OpenRouter ':free' models (Qwen VL etc.)
  custom      CUSTOM_API_KEY + CUSTOM_BASE_URL + CUSTOM_VISION_MODEL + CUSTOM_CHAT_MODEL

LLM_PROVIDERS sets the order they are tried in (default: groq,github,openrouter,custom).
Any model can be overridden, e.g. GROQ_VISION_MODEL=..., GITHUB_CHAT_MODEL=...
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from pathlib import Path

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI

log = logging.getLogger("llm")

DEFAULTS = {
    "github": {
        "base_url": "https://models.github.ai/inference",
        "key_env": "GITHUB_TOKEN",
        "vision": "openai/gpt-4o",
        "chat": "openai/gpt-4o-mini",
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "key_env": "GROQ_API_KEY",
        "vision": "qwen/qwen3.8-27b",
        "chat": "openai/gpt-oss-120b",
        "fast": "openai/gpt-oss-20b",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "key_env": "OPENROUTER_API_KEY",
        "vision": "qwen/qwen2.5-vl-72b-instruct:free",
        "chat": "meta-llama/llama-3.3-70b-instruct:free",
    },
    "custom": {
        "base_url": None,
        "key_env": "CUSTOM_API_KEY",
        "vision": None,
        "chat": None,
    },
}

CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache" / "llm"


class LLMError(RuntimeError):
    pass


def _provider_config(name: str) -> dict | None:
    d = DEFAULTS.get(name)
    if not d:
        return None
    key = os.getenv(d["key_env"], "").strip()
    if not key:
        return None
    up = name.upper()
    base_url = os.getenv(f"{up}_BASE_URL") or d["base_url"]
    vision = os.getenv(f"{up}_VISION_MODEL") or d["vision"]
    chat = os.getenv(f"{up}_CHAT_MODEL") or d["chat"] or vision
    fast = os.getenv(f"{up}_FAST_MODEL") or d.get("fast") or chat
    if not base_url or not (vision or chat):
        return None
    return {"name": name, "key": key, "base_url": base_url, "vision": vision, "chat": chat, "fast": fast}


def available_providers() -> list[dict]:
    order = os.getenv("LLM_PROVIDERS", "groq,github,openrouter,custom")
    out = []
    for name in [n.strip().lower() for n in order.split(",") if n.strip()]:
        cfg = _provider_config(name)
        if cfg:
            out.append(cfg)
    return out


def status() -> dict:
    return {"providers": [{"name": p["name"], "vision": p["vision"], "chat": p["chat"]} for p in available_providers()]}


def _cache_key(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _cache_enabled() -> bool:
    return os.getenv("LLM_CACHE", "1") != "0"


def _clean(text: str) -> str:
    # Some reasoning models put their thinking inline; the student must never see it.
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()


def complete(messages: list[dict], *, vision: bool = False, json_mode: bool = False, fast: bool = False,
             temperature: float = 0.3, max_tokens: int = 1500) -> str:
    providers = available_providers()
    if not providers:
        raise LLMError("No LLM provider configured. Copy .env.example to .env and add a free key "
                       "(GITHUB_TOKEN or GROQ_API_KEY).")

    cache_payload = {"m": messages, "v": vision, "j": json_mode, "t": temperature, "f": fast}
    key = _cache_key(cache_payload)
    cache_file = CACHE_DIR / f"{key}.json"
    if _cache_enabled() and cache_file.exists():
        return json.loads(cache_file.read_text(encoding="utf-8"))["text"]

    errors = []
    for p in providers:
        model = p["vision"] if vision else (p["fast"] if fast else p["chat"])
        client = OpenAI(api_key=p["key"], base_url=p["base_url"], timeout=90, max_retries=2)
        kwargs = dict(model=model, messages=messages, temperature=temperature, max_tokens=max_tokens)
        if "gpt-oss" in model:
            # Reasoning models spend tokens thinking before answering: keep it short and leave room.
            kwargs["extra_body"] = {"reasoning_effort": os.getenv("REASONING_EFFORT", "low")}
            kwargs["max_tokens"] = max_tokens + 1500
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            try:
                resp = client.chat.completions.create(**kwargs)
            except APIStatusError as exc:
                # Some models reject response_format; retry once without it.
                if json_mode and exc.status_code == 400 and "response_format" in str(exc).lower():
                    kwargs.pop("response_format")
                    resp = client.chat.completions.create(**kwargs)
                else:
                    raise
            if isinstance(resp, str) or not getattr(resp, "choices", None):
                raise LLMError(f"unexpected non-JSON response: {str(resp)[:80]!r}")
            text = _clean(resp.choices[0].message.content or "")
            if not text:
                raise LLMError("empty response")
            log.info("llm ok provider=%s model=%s vision=%s", p["name"], model, vision)
            if _cache_enabled():
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps({"text": text, "provider": p["name"], "model": model},
                                                 ensure_ascii=False), encoding="utf-8")
            return text
        except (APIStatusError, APIConnectionError, APITimeoutError, LLMError, ValueError, AttributeError) as exc:
            msg = getattr(exc, "message", None) or str(exc)
            errors.append(f"{p['name']}/{model}: {msg[:300]}")
            log.warning("llm failed provider=%s model=%s: %s", p["name"], model, msg[:300])
            continue
    raise LLMError("All providers failed:\n" + "\n".join(errors))


def parse_json(text: str) -> dict:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return json.loads(text[start:end + 1])
    raise json.JSONDecodeError("no JSON object found", text, 0)


def complete_json(messages: list[dict], **kw) -> dict:
    text = complete(messages, json_mode=True, **kw)
    try:
        return parse_json(text)
    except json.JSONDecodeError:
        repair = messages + [
            {"role": "assistant", "content": text},
            {"role": "user", "content": "That was not valid JSON. Reply again with ONLY the JSON object."},
        ]
        return parse_json(complete(repair, json_mode=True, **kw))


def image_message(text: str, data_url: str) -> dict:
    return {"role": "user", "content": [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]}
