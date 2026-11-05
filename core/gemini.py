"""
gemini.py — shared LLM client. OpenRouter / DeepSeek only.

All modules that need a model import from here. The function names are kept
from the Gemini era so call sites stay unchanged.

Config:
    OPENROUTER_API_KEY  required
    LLM_MODEL           optional, defaults to DeepSeek V4.1 Flash (1017)

Usage:
    text = ask_gemini("Your prompt")
    data = ask_gemini_structured("Your prompt", system="...", schema={...})
"""

import json
import re
import socket
import time

import requests

import config

# The VPS has no IPv6 route; requests otherwise waits on the dead AAAA record
# before falling back to IPv4.
_gai = socket.getaddrinfo


def _gai_ipv4(host, port, family=0, type=0, proto=0, flags=0):
    return _gai(host, port, socket.AF_INET, type, proto, flags)


socket.getaddrinfo = _gai_ipv4

API_URL = "https://openrouter.ai/api/v1/chat/completions"
API_KEY = getattr(config, "OPENROUTER_API_KEY", "")
MODEL = getattr(config, "LLM_MODEL", "deepseek/deepseek-v4.1-flash-1017")

if not API_KEY:
    raise ValueError("OPENROUTER_API_KEY is not set in config.py")

HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json",
    "HTTP-Referer": "https://github.com/taufiqsheikh1/btb-g-v1",
    "X-Title": "BTB-G",
}

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def _post(payload, retries=4):
    """POST once, retrying transient errors. Doubles the budget if reasoning
    consumed the whole completion and left no content."""
    delays = [1, 2, 4, 8]
    last = None
    for attempt in range(retries):
        try:
            r = requests.post(API_URL, headers=HEADERS, json=payload, timeout=60)
            if r.status_code == 200:
                data = r.json()
                choices = data.get("choices") or []
                if not choices:
                    raise RuntimeError(f"empty completion: {str(data)[:300]}")
                choice = choices[0]
                content = choice["message"].get("content")
                if content:
                    return content
                if choice.get("finish_reason") == "length":
                    cap = int(payload.get("max_tokens") or 0)
                    payload = dict(payload, max_tokens=min(max(cap * 2, 800), 8000))
                    last = "reasoning used the whole completion budget"
                else:
                    return ""
            else:
                last = f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code in (400, 401, 402, 403, 404):
                    raise RuntimeError(last)
        except RuntimeError:
            raise
        except Exception as e:
            last = str(e)
        if attempt < retries - 1:
            time.sleep(delays[min(attempt, len(delays) - 1)])
    raise RuntimeError(f"LLM request failed: {last}")


def _messages(prompt, system):
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": prompt})
    return msgs


def ask_gemini(prompt, system=None, temperature=0.2, max_tokens=2000):
    return _post({
        "model": MODEL,
        "messages": _messages(prompt, system),
        "temperature": temperature,
        "max_tokens": max_tokens,
        "reasoning": {"effort": "low"},
    })


def _extract_json(text):
    fence = _FENCE.search(text)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError(f"no JSON object in reply: {text[:300]}")
    return json.loads(text[start:end + 1])


def ask_gemini_structured(prompt, system=None, schema=None, temperature=0.1,
                          max_tokens=3000):
    if schema is not None:
        prompt = (
            prompt
            + "\n\nReply ONLY with a JSON object matching this schema:\n"
            + json.dumps(schema)
        )
    payload = {
        "model": MODEL,
        "messages": _messages(prompt, system),
        "temperature": temperature,
        "max_tokens": max_tokens,
        "reasoning": {"effort": "low"},
        "response_format": {"type": "json_object"},
    }
    text = _post(payload)

    try:
        return _extract_json(text)
    except Exception:
        retry = dict(payload)
        retry.pop("response_format", None)
        return _extract_json(_post(retry))
