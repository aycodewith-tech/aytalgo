"""
llm.py — one router for every LLM family, stdlib only (urllib).

Supported out of the box:
    OpenAI, Anthropic, Google Gemini, DeepSeek, Groq, OpenRouter, Qwen (DashScope),
    Ollama (local), Mistral, xAI Grok, Together, Perplexity, Fireworks,
    LM Studio (local), and any custom OpenAI-compatible endpoint.

Two wire dialects are implemented: "openai" (chat/completions) and "anthropic"
(messages) + "gemini" (generateContent). Everything else is OpenAI-compatible.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

PROVIDERS = {
    "none": {"label": "No LLM (pure quant engine)", "dialect": "none", "base_url": "", "models": [], "keyless": True},
    "openai": {"label": "OpenAI", "dialect": "openai", "base_url": "https://api.openai.com/v1",
               "models": ["gpt-5", "gpt-5-mini", "gpt-4.1", "gpt-4.1-mini", "gpt-4o", "gpt-4o-mini", "o4-mini", "o3"],
               "docs": "https://platform.openai.com/api-keys"},
    "anthropic": {"label": "Anthropic Claude", "dialect": "anthropic", "base_url": "https://api.anthropic.com/v1",
                  "models": ["claude-sonnet-4-5-20250929", "claude-opus-4-1-20250805", "claude-haiku-4-5-20251001",
                             "claude-3-7-sonnet-latest", "claude-3-5-haiku-latest"],
                  "docs": "https://console.anthropic.com/settings/keys"},
    "gemini": {"label": "Google Gemini", "dialect": "gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta",
               "models": ["gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-pro", "gemini-1.5-flash"],
               "docs": "https://aistudio.google.com/app/apikey"},
    "deepseek": {"label": "DeepSeek", "dialect": "openai", "base_url": "https://api.deepseek.com/v1",
                 "models": ["deepseek-chat", "deepseek-reasoner"], "docs": "https://platform.deepseek.com/api_keys"},
    "groq": {"label": "Groq", "dialect": "openai", "base_url": "https://api.groq.com/openai/v1",
             "models": ["llama-3.3-70b-versatile", "llama-3.1-8b-instant", "qwen-2.5-32b", "mixtral-8x7b-32768",
                        "gemma2-9b-it", "deepseek-r1-distill-llama-70b"], "docs": "https://console.groq.com/keys"},
    "openrouter": {"label": "OpenRouter", "dialect": "openai", "base_url": "https://openrouter.ai/api/v1",
                   "models": ["openrouter/auto", "deepseek/deepseek-chat", "meta-llama/llama-3.3-70b-instruct",
                              "qwen/qwen-2.5-72b-instruct", "anthropic/claude-sonnet-4.5", "openai/gpt-4o-mini"],
                   "docs": "https://openrouter.ai/keys"},
    "qwen": {"label": "Qwen (DashScope)", "dialect": "openai",
             "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
             "models": ["qwen-max", "qwen-plus", "qwen-turbo", "qwen3-235b-a22b", "qwq-32b"],
             "docs": "https://dashscope.console.aliyun.com/apiKey"},
    "ollama": {"label": "Ollama (local)", "dialect": "openai", "base_url": "http://localhost:11434/v1",
               "models": ["llama3.2", "llama3.1", "qwen2.5", "deepseek-r1", "mistral", "phi4"], "keyless": True,
               "docs": "https://ollama.com/library"},
    "lmstudio": {"label": "LM Studio (local)", "dialect": "openai", "base_url": "http://localhost:1234/v1",
                 "models": ["local-model"], "keyless": True, "docs": "https://lmstudio.ai"},
    "mistral": {"label": "Mistral AI", "dialect": "openai", "base_url": "https://api.mistral.ai/v1",
                "models": ["mistral-large-latest", "mistral-small-latest", "codestral-latest", "open-mixtral-8x22b"],
                "docs": "https://console.mistral.ai/api-keys"},
    "xai": {"label": "xAI Grok", "dialect": "openai", "base_url": "https://api.x.ai/v1",
            "models": ["grok-4", "grok-3", "grok-3-mini", "grok-2-1212"], "docs": "https://console.x.ai"},
    "together": {"label": "Together AI", "dialect": "openai", "base_url": "https://api.together.xyz/v1",
                 "models": ["meta-llama/Llama-3.3-70B-Instruct-Turbo", "deepseek-ai/DeepSeek-R1",
                            "Qwen/Qwen2.5-72B-Instruct-Turbo"], "docs": "https://api.together.ai/settings/api-keys"},
    "perplexity": {"label": "Perplexity", "dialect": "openai", "base_url": "https://api.perplexity.ai",
                   "models": ["sonar-pro", "sonar", "sonar-reasoning"], "docs": "https://www.perplexity.ai/settings/api"},
    "fireworks": {"label": "Fireworks AI", "dialect": "openai", "base_url": "https://api.fireworks.ai/inference/v1",
                  "models": ["accounts/fireworks/models/llama-v3p3-70b-instruct",
                             "accounts/fireworks/models/deepseek-r1"], "docs": "https://fireworks.ai/api-keys"},
    "custom": {"label": "Custom OpenAI-compatible", "dialect": "openai", "base_url": "",
               "models": [], "docs": ""},
}


def provider_meta() -> list[dict]:
    out = []
    for name, p in PROVIDERS.items():
        out.append({"id": name, "label": p["label"], "dialect": p["dialect"],
                    "base_url": p["base_url"], "models": p.get("models", []),
                    "keyless": bool(p.get("keyless")), "docs": p.get("docs", "")})
    return out


def _http(url: str, payload: dict | None, headers: dict, timeout: int = 45, method: str = "POST"):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode("utf-8", "replace")
    try:
        return json.loads(body)
    except Exception:
        return {"raw": body[:2000]}


def _api_key(cfg: dict) -> str:
    llm = cfg.get("llm", {}) if "llm" in cfg else cfg
    prov = llm.get("provider", "none")
    per = (llm.get("providers") or {}).get(prov, {}) or {}
    return per.get("api_key") or llm.get("api_key") or ""


def _model(cfg: dict) -> str:
    llm = cfg.get("llm", {}) if "llm" in cfg else cfg
    prov = llm.get("provider", "none")
    per = (llm.get("providers") or {}).get(prov, {}) or {}
    return per.get("model") or llm.get("model") or (PROVIDERS.get(prov, {}).get("models") or [""])[0]


def _base(cfg: dict) -> str:
    llm = cfg.get("llm", {}) if "llm" in cfg else cfg
    prov = llm.get("provider", "none")
    per = (llm.get("providers") or {}).get(prov, {}) or {}
    return (per.get("base_url") or llm.get("base_url") or PROVIDERS.get(prov, {}).get("base_url") or "").rstrip("/")


def is_enabled(cfg: dict) -> bool:
    llm = cfg.get("llm", {}) if "llm" in cfg else cfg
    if not llm.get("enabled") and not cfg.get("llm", {}).get("enabled", False):
        return False
    prov = llm.get("provider", "none")
    if prov in ("none", ""):
        return False
    if PROVIDERS.get(prov, {}).get("keyless"):
        return True
    return bool(_api_key(cfg))


def chat(cfg: dict, messages: list[dict], system: str | None = None,
         max_tokens: int | None = None, temperature: float | None = None) -> dict:
    """Send a chat completion. Returns {"ok","text","provider","model","latency","error"}."""
    llm = cfg.get("llm", cfg)
    prov = llm.get("provider", "none")
    meta = PROVIDERS.get(prov, PROVIDERS["none"])
    if prov in ("none", ""):
        return {"ok": False, "error": "no provider configured", "provider": prov}
    dialect = meta["dialect"]
    base = _base(cfg)
    model = _model(cfg)
    key = _api_key(cfg)
    mt = int(max_tokens or llm.get("max_tokens") or 900)
    temp = float(llm.get("temperature", 0.2) if temperature is None else temperature)
    timeout = int(llm.get("timeout") or 45)
    msgs = ([{"role": "system", "content": system}] if system else []) + list(messages)
    t0 = time.time()
    try:
        if dialect == "anthropic":
            body = {"model": model, "max_tokens": mt, "temperature": temp,
                    "system": system or "", "messages": [m for m in messages]}
            out = _http(f"{base}/messages", body,
                        {"x-api-key": key, "anthropic-version": "2023-06-01",
                         "content-type": "application/json"}, timeout)
            text = "".join(c.get("text", "") for c in out.get("content", []) if isinstance(c, dict))
        elif dialect == "gemini":
            url = f"{base}/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(key)}"
            contents = [{"role": "user" if m["role"] != "assistant" else "model",
                         "parts": [{"text": m["content"]}]} for m in messages]
            body = {"contents": contents,
                    "generationConfig": {"temperature": temp, "maxOutputTokens": mt}}
            if system:
                body["systemInstruction"] = {"parts": [{"text": system}]}
            out = _http(url, body, {"content-type": "application/json"}, timeout)
            cands = out.get("candidates", [])
            text = ""
            if cands:
                parts = cands[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts)
            if not text and "error" in out:
                raise RuntimeError(out["error"].get("message", str(out["error"])))
        else:  # openai-compatible
            headers = {"content-type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            if prov == "openrouter":
                headers["HTTP-Referer"] = "https://aytalgo.local"
                headers["X-Title"] = "AYTalgo"
            body = {"model": model, "messages": msgs, "temperature": temp, "max_tokens": mt, "stream": False}
            out = _http(f"{base}/chat/completions", body, headers, timeout)
            if "error" in out and not out.get("choices"):
                raise RuntimeError(str(out["error"])[:300])
            choices = out.get("choices") or []
            text = (choices[0].get("message", {}).get("content") or "") if choices else ""
        return {"ok": True, "text": text.strip(), "provider": prov, "model": model,
                "latency": round(time.time() - t0, 2)}
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        return {"ok": False, "error": f"HTTP {e.code}: {detail}", "provider": prov,
                "model": model, "latency": round(time.time() - t0, 2)}
    except Exception as e:
        return {"ok": False, "error": str(e)[:400], "provider": prov, "model": model,
                "latency": round(time.time() - t0, 2)}


def list_models(provider: str, api_key: str = "", base_url: str = "") -> dict:
    """Ask the provider which models it exposes (used by the Settings → Test button)."""
    meta = PROVIDERS.get(provider)
    if not meta:
        return {"ok": False, "error": f"unknown provider {provider}", "models": []}
    base = (base_url or meta["base_url"]).rstrip("/")
    if not base:
        return {"ok": False, "error": "base_url required", "models": meta.get("models", [])}
    try:
        if meta["dialect"] == "anthropic":
            out = _http(f"{base}/models", None, {"x-api-key": api_key, "anthropic-version": "2023-06-01"}, 20, "GET")
            models = [m.get("id") for m in out.get("data", [])]
        elif meta["dialect"] == "gemini":
            out = _http(f"{base}/models?key={urllib.parse.quote(api_key)}", None, {}, 20, "GET")
            models = [m.get("name", "").split("/")[-1] for m in out.get("models", [])]
        else:
            headers = {"content-type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            out = _http(f"{base}/models", None, headers, 20, "GET")
            models = [m.get("id") for m in out.get("data", [])] if isinstance(out.get("data"), list) else []
        models = [m for m in models if m]
        return {"ok": True, "models": models[:200], "count": len(models)}
    except Exception as e:
        return {"ok": False, "error": str(e)[:300], "models": meta.get("models", [])}


def test_connection(provider: str, api_key: str = "", model: str = "", base_url: str = "",
                    timeout: int = 30) -> dict:
    """Real round-trip test: list models when possible + a 1-token completion."""
    fake_cfg = {"llm": {"enabled": True, "provider": provider, "api_key": api_key,
                        "model": model, "base_url": base_url, "max_tokens": 24,
                        "temperature": 0, "timeout": timeout}}
    started = time.time()
    res = chat(fake_cfg, [{"role": "user", "content": "Reply with the single word: pong"}],
               system="You are a connectivity probe. Answer with one word.", max_tokens=24, temperature=0)
    lm = list_models(provider, api_key, base_url)
    out = {
        "ok": bool(res.get("ok")),
        "provider": provider,
        "model": res.get("model") or model,
        "latency": round(time.time() - started, 2),
        "reply": ((res.get("text") or "").strip() or ("(connected)" if res.get("ok") else ""))[:80],
        "error": res.get("error", ""),
        "models": lm.get("models", [])[:60],
        "models_ok": lm.get("ok", False),
    }
    return out


def parse_json_block(text: str) -> dict | None:
    """Extract the first JSON object from an LLM reply."""
    if not text:
        return None
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t.lower().startswith("json"):
            t = t[4:]
    s, e = t.find("{"), t.rfind("}")
    if s == -1 or e == -1 or e <= s:
        return None
    try:
        return json.loads(t[s:e + 1])
    except Exception:
        return None
