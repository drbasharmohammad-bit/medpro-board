"""Cloudflare Workers AI client via the medpro-ai-gateway Worker (secret-protected).

Meters neuron consumption from response usage and caches identical calls.
"""
import hashlib
import json
import os
import time
import urllib.request
import urllib.error

CF_URL = os.environ.get("CF_AI_GATEWAY_URL", "https://medpro-ai-gateway.drbasharmohammad.workers.dev")
CF_SECRET = os.environ.get("MEDPRO_AI_SECRET", "")

MODEL_TEXT_FAST = "@cf/meta/llama-3.1-8b-instruct-fp8-fast"
MODEL_TEXT_STRONG = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
MODEL_VISION = "@cf/meta/llama-3.2-11b-vision-instruct"
MODEL_STT = "@cf/openai/whisper-large-v3-turbo"

_cache: dict[str, dict] = {}
_usage = {"neurons": 0.0, "calls": 0, "by_model": {}}


def _post(body: dict, timeout: int = 120, attempts: int = 5) -> dict:
    import http.client
    data = json.dumps(body).encode()
    last_err = None
    for attempt in range(attempts):
        req = urllib.request.Request(
            CF_URL, data=data,
            headers={"Content-Type": "application/json",
                     "x-medpro-secret": CF_SECRET,
                     "User-Agent": "medpro-board-gateway/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                try:
                    raw = resp.read()
                except http.client.IncompleteRead as e:
                    raw = e.partial or b""
                out = json.loads(raw.decode("utf-8", errors="ignore"))
            if not out.get("ok"):
                raise RuntimeError(out.get("error", "cf error"))
            result = out.get("result", {})
            usage = result.get("usage") or {}
            neurons = float(usage.get("neurons", 0) or 0)
            _usage["neurons"] += neurons
            _usage["calls"] += 1
            m = body.get("model", "?")
            _usage["by_model"][m] = _usage["by_model"].get(m, 0.0) + neurons
            return result
        except Exception as e:  # transient proxy/network failures are common here
            last_err = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"cf call failed: {last_err}")


def _cached(key_src: str, fn):
    key = hashlib.sha256(key_src.encode()).hexdigest()
    if key in _cache:
        return _cache[key]
    val = fn()
    _cache[key] = val
    return val


def chat_text(messages: list[dict], strong: bool = False, max_tokens: int = 1200,
              temperature: float = 0.3, cache: bool = True) -> str:
    model = MODEL_TEXT_STRONG if strong else MODEL_TEXT_FAST
    body = {"model": model, "messages": messages, "max_tokens": max_tokens,
            "temperature": temperature}

    def run():
        result = _post(body, timeout=75, attempts=5)
        return result["choices"][0]["message"]["content"]

    if cache:
        return _cached(json.dumps(body, ensure_ascii=False, sort_keys=True), run)
    return run()


def vision_read(image_bytes: bytes, prompt: str, max_tokens: int = 900) -> str:
    body = {"model": MODEL_VISION,
            "input": {"prompt": prompt, "image": list(image_bytes), "max_tokens": max_tokens}}
    result = _post(body, timeout=180)
    return result["choices"][0]["message"]["content"]


def transcribe(audio_b64: str) -> dict:
    body = {"model": MODEL_STT, "input": {"audio": audio_b64}}
    result = _post(body, timeout=180)
    return {"text": result.get("text", ""), "language": (result.get("transcription_info") or {}).get("language")}


def usage_report() -> dict:
    return dict(_usage)
