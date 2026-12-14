"""Provider configuration shared by discovery, workflow and extraction."""

import os

PROVIDERS = {
    "openai": ("OPENAI_API_KEY", "gpt-4.1-mini"),
    "gemini": ("GEMINI_API_KEY", "gemini-3.5-flash-lite"),
    "anthropic": ("ANTHROPIC_API_KEY", "claude-haiku-4-5"),
    "ollama": ("HANDOFFLOCK_OLLAMA_MODEL", "gpt-oss:20b"),
}
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
BASE_URLS = {
    "openai": "https://api.openai.com/v1/",
    "gemini": GEMINI_BASE_URL,
    "anthropic": "https://api.anthropic.com/v1/",
    "ollama": "http://127.0.0.1:11434/v1/",
}
LABELS = {"openai": "OpenAI", "gemini": "Gemini", "anthropic": "Claude", "ollama": "Ollama (local)"}


def configured_model(provider):
    setting, default = PROVIDERS[provider]
    return (os.environ.get(setting, "").strip() or default) if provider == "ollama" else default


def client_settings(provider, api_key=None, base_url=None):
    setting, _ = PROVIDERS[provider]
    configured = os.environ.get(setting, "").strip()
    if provider == "ollama":
        if not configured or base_url:
            raise ValueError("set HANDOFFLOCK_OLLAMA_MODEL to an installed model and use local Ollama")
        return "ollama", BASE_URLS[provider]
    key = api_key or configured
    if not key:
        raise RuntimeError(f"{setting} is not set")
    return key, base_url or BASE_URLS[provider]
