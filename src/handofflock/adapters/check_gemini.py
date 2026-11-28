"""Check a Gemini API key step by step, without the Agents SDK.

    $env:GEMINI_API_KEY = "..."
    python -m handofflock.adapters.check_gemini [--model gemini-3.5-flash-lite]

Three short requests to Google's OpenAI-compatible endpoint, each with its own
timeout, so a stuck LLM run can be narrowed down to the key, the model name or
tool calling. The key is only sent in the Authorization header and is masked in
anything printed.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

# Same values as openai_agents.PROVIDERS / GEMINI_BASE_URL (a test keeps them equal);
# repeated here so this check runs even before the Agents SDK is installed.
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
DEFAULT_MODEL = "gemini-3.5-flash-lite"

PING_TOOL = {"type": "function", "function": {
    "name": "ping", "description": "Return a word.",
    "parameters": {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]},
}}


def _request(url, key, body=None, timeout=20.0):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method="GET" if body is None else "POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}"), time.monotonic() - started
    except urllib.error.HTTPError as error:
        try:
            payload = json.loads(error.read() or b"{}")
        except ValueError:
            payload = {}
        return error.code, payload, time.monotonic() - started
    except (TimeoutError, urllib.error.URLError, OSError) as error:
        return None, {"error": {"message": f"{type(error).__name__}: {error}"}}, time.monotonic() - started


def _error_text(payload, key):
    error = payload[0] if isinstance(payload, list) and payload else payload
    message = (error.get("error") or {}).get("message", "") if isinstance(error, dict) else str(error)
    return message.replace(key, "***")[:300] if key else message[:300]


HINTS = {
    400: "請求不被接受（模型名稱或參數）",
    401: "key 無效：重新複製 key 並重新設定 GEMINI_API_KEY",
    403: "key 沒有權限：確認是在 Google AI Studio 建立的 Gemini API key",
    404: "找不到：模型名稱不存在，請用 --model 換一個",
    429: "超過 free tier 限制：等一兩分鐘再試，或換模型",
}


def check(key, model, *, base_url=GEMINI_BASE_URL, timeout=20.0, out=print):
    """Run the three checks; returns True when the key, model and tool calling all work."""
    base = base_url.rstrip("/") + "/"
    steps = [
        ("1/3 key 是否有效（列出模型）", lambda: _request(base + "models", key, timeout=timeout)),
        ("2/3 模型能否回答一句話", lambda: _request(base + "chat/completions", key, {
            "model": model, "messages": [{"role": "user", "content": "Reply with the single word OK."}]},
            timeout=timeout)),
        ("3/3 模型能否呼叫工具", lambda: _request(base + "chat/completions", key, {
            "model": model, "tools": [PING_TOOL],
            "messages": [{"role": "user", "content": "Call the ping tool with word set to hello."}]},
            timeout=timeout)),
    ]
    out(f"模型：{model}；每步最多等 {timeout:.0f} 秒")
    for label, run in steps:
        out(f"{label} …")
        status, payload, elapsed = run()
        if status == 200:
            detail = ""
            if label.startswith("1/3"):
                names = [item.get("id", "") for item in payload.get("data", [])]
                found = any(name.split("/")[-1] == model for name in names)
                detail = f"，帳號可用 {len(names)} 個模型" + ("，包含此模型" if found else "，清單中沒看到此模型")
            elif label.startswith("3/3"):
                calls = (payload.get("choices") or [{}])[0].get("message", {}).get("tool_calls") or []
                if not calls:
                    out(f"   ✕ 有回應但沒有呼叫工具（{elapsed:.1f} 秒）")
                    return False
                detail = f"，呼叫了 {calls[0].get('function', {}).get('name')}"
            out(f"   ✓ 成功（{elapsed:.1f} 秒）{detail}")
            continue
        if status is None:
            out(f"   ✕ 沒有回應（{elapsed:.1f} 秒）：{_error_text(payload, key)}")
            out("     → 網路或服務太慢；也可能是防火牆或代理阻擋了 generativelanguage.googleapis.com")
        else:
            out(f"   ✕ HTTP {status}（{elapsed:.1f} 秒）：{_error_text(payload, key)}")
            message = _error_text(payload, key).lower()
            if "api key" in message or "api_key" in message:  # Google answers a bad key with 400
                out(f"     → {HINTS[401]}")
            elif status in HINTS:
                out(f"     → {HINTS[status]}")
        return False
    out("全部通過：可以執行 python -m handofflock.adapters.openai_agents --provider gemini" +
        ("" if model == DEFAULT_MODEL else f" --model {model}"))
    return True


def list_models(key, *, base_url=GEMINI_BASE_URL, timeout=20.0, out=print):
    """Print the text-generation Gemini models this key can use (skips TTS, live, embedding, image)."""
    status, payload, _ = _request(base_url.rstrip("/") + "/models", key, timeout=timeout)
    if status != 200:
        out(f"無法列出模型：HTTP {status} {_error_text(payload, key)}")
        return []
    skip = ("tts", "live", "embedding", "image", "audio", "transcribe", "robotics", "aqa", "veo", "imagen")
    names = sorted({item.get("id", "").split("/")[-1] for item in payload.get("data", [])})
    names = [n for n in names if n.startswith("gemini") and not any(word in n for word in skip)]
    out("這個 key 可用的 Gemini 文字模型（是否在 free tier 免費請以 AI Studio 價目表為準）：")
    for name in names:
        out(f"  {name}")
    return names


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check a Gemini API key step by step")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--list-models", action="store_true", help="only list usable Gemini text models")
    args = parser.parse_args(argv)
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        print("需要先設定 GEMINI_API_KEY（見 docs/LLM_INTEGRATION.md）。")
        return 2
    if args.list_models:
        return 0 if list_models(key, timeout=args.timeout, out=lambda text: print(text, flush=True)) else 1
    return 0 if check(key, args.model, timeout=args.timeout, out=lambda text: print(text, flush=True)) else 1


if __name__ == "__main__":
    sys.exit(main())
