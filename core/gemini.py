"""
gemini.py — Shared Gemini API client.

All modules that need to call Gemini import from here.
Model name is read from config.GEMINI_MODEL (falls back to gemini-2.0-flash-lite).

Usage:
    from gemini import ask_gemini, ask_gemini_structured

    # Plain text response
    text = ask_gemini("Your prompt here")

    # Structured JSON response with schema enforcement
    result = ask_gemini_structured("Your prompt", system="...", schema={...})
"""

import json
import time
import requests
import config

# ── Model config ──────────────────────────────────────────────────────────────
GEMINI_MODEL   = getattr(config, "GEMINI_MODEL", "gemini-2.0-flash-lite")
GEMINI_API_KEY = getattr(config, "GEMINI_API_KEY", "")
GEMINI_URL     = (
    f"https://generativelanguage.googleapis.com/v1beta/models/"
    f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
)

if not GEMINI_API_KEY:
    import warnings
    warnings.warn(
        "GEMINI_API_KEY is not set in config.py — Gemini features unavailable (not used in trading).",
        stacklevel=2,
    )


# ── Internal POST ─────────────────────────────────────────────────────────────

def _post(payload, retries=5):
    """
    Raw POST to Gemini with exponential backoff.
    Returns the response text string on success.
    Raises RuntimeError after all retries are exhausted.
    """
    delays = [1, 2, 4, 8, 16]
    for attempt in range(retries):
        try:
            r = requests.post(GEMINI_URL, json=payload, timeout=30)
            if r.status_code == 200:
                data = r.json()
                candidates = data.get("candidates", [])
                if not candidates:
                    block = data.get("promptFeedback", {}).get("blockReason", "unknown")
                    raise RuntimeError(f"Gemini returned no candidates — blocked: {block}")
                return candidates[0]["content"]["parts"][0]["text"].strip()
            elif r.status_code == 429:
                wait = delays[min(attempt, len(delays) - 1)]
                print(f"  ⚠️  Gemini rate limit (429). Retrying in {wait}s …")
            else:
                try:
                    err = r.json().get("error", {}).get("message", r.text[:300])
                except Exception:
                    err = r.text[:300]
                print(f"  ⚠️  Gemini HTTP {r.status_code}: {err}")
        except RuntimeError:
            raise
        except Exception as e:
            print(f"  ⚠️  Gemini attempt {attempt + 1} exception: {e}")

        if attempt < retries - 1:
            time.sleep(delays[min(attempt, len(delays) - 1)])

    raise RuntimeError(f"Gemini unresponsive after {retries} retries.")


# ── Public API ────────────────────────────────────────────────────────────────

def ask_gemini(prompt, system=None, temperature=0.2, retries=3):
    """
    Send a plain-text prompt, get a plain-text response.
    Optionally supply a system instruction.
    """
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature},
    }
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    return _post(payload, retries=retries)


def ask_gemini_structured(prompt, system=None, schema=None, temperature=0.2, retries=5):
    """
    Send a prompt and request a structured JSON response.
    Parses and returns the JSON as a Python dict.
    Falls back to manual JSON extraction if schema enforcement isn't used.
    """
    gen_config = {"temperature": temperature}
    if schema:
        gen_config["responseMimeType"] = "application/json"
        gen_config["responseSchema"]   = schema

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": gen_config,
    }
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}

    text = _post(payload, retries=retries)

    # Strip markdown fences if present (plain ask_gemini callers sometimes get them)
    clean = text.strip()
    if "```" in clean:
        clean = clean.split("```")[1]
        if clean.startswith("json"):
            clean = clean[4:]
        clean = clean.strip()

    return json.loads(clean)
