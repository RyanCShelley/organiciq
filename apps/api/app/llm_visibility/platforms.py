"""The four AI platforms a run asks. Plain HTTPS calls, no vendor SDKs.

Each platform is asked two ways. "search" is the answer with the platform's own web search on, which is what a person
using the app sees, and it comes with sources. "memory" is the same model with search off: what it says from training
alone. Perplexity always searches, so it has no memory reading.

The model for each platform is the one its consumer app runs by default. It is named in settings so a change is a
config edit, and `model_check` flags when a provider retires one or ships a newer one. A platform without an API key
on this install is skipped, never failed.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from app.core.settings import get_settings

PLATFORMS = ("openai", "perplexity", "gemini", "anthropic")
DISPLAY = {"openai": "ChatGPT", "perplexity": "Perplexity", "gemini": "Gemini", "anthropic": "Claude"}
MEMORY, SEARCH = "memory", "search"
#: Used when settings name no model. Checked against each provider's docs on 2026-12-17.
DEFAULT_MODELS = {
    "openai": "gpt-6-luna",  # ChatGPT's default for Free and Go
    "perplexity": "perplexity/sonar",
    "gemini": "gemini-4-hydrogen",  # the Gemini app's default, and AI Mode's for every user
    "anthropic": "claude-sonnet-5-5",
}
#: These models think before they answer, and the thinking is spent from the same allowance as the answer.
MAX_TOKENS = 8000
TIMEOUT_SECONDS = 180.0
RETRIES = 3
#: Searches one Claude answer may run.
ANTHROPIC_MAX_SEARCHES = 3

#: Dollars per million tokens (input, output), by model. A model not listed is costed at its platform's default.
RATES = {
    "gpt-6-luna": (0.10, 0.50),
    "perplexity/sonar": (0.25, 2.50),
    "gemini-4-hydrogen": (1.50, 7.50),
    "claude-sonnet-5-5": (2.00, 10.00),
}
#: Dollars per web search, on top of tokens. OpenAI bills its search as tokens. Gemini's first 5,000 a month are free,
#: which this ignores, so its estimate runs high.
SEARCH_FEE = {"openai": 0.0, "perplexity": 0.0025, "gemini": 0.014, "anthropic": 0.01}

SYSTEM = (
    "You are a helpful search assistant. When answering, cite specific companies, websites, and sources "
    "when relevant. Include URLs when you can."
)
PERPLEXITY_SYSTEM = "You are a helpful search assistant. Provide detailed answers with sources."
GEMINI_REDIRECT_HOST = "vertexaisearch.cloud.google.com"


@dataclass
class PlatformAnswer:
    text: str
    citations: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    searches: int = 0
    model: str = ""
    #: The platform's own figure for the call, where it gives one.
    cost_usd: float | None = None


class PlatformError(Exception):
    """The platform answered with an error, or did not answer."""


def api_key(platform: str) -> str:
    settings = get_settings()
    return {
        "openai": settings.openai_api_key,
        "perplexity": settings.perplexity_api_key,
        "gemini": settings.gemini_api_key,
        "anthropic": settings.anthropic_api_key,
    }[platform].strip()


def model(platform: str) -> str:
    return (getattr(get_settings(), f"llm_model_{platform}", "") or "").strip() or DEFAULT_MODELS[platform]


def enabled_platforms() -> list[str]:
    return [p for p in PLATFORMS if api_key(p)]


def readings_for(platform: str, *, memory: bool = True) -> tuple[str, ...]:
    """The ways a platform can be asked. `memory=False` leaves the memory reading out, for a client that has it off."""
    return (SEARCH,) if platform == "perplexity" or not memory else (MEMORY, SEARCH)


def cost_usd(platform: str, input_tokens: int, output_tokens: int, searches: int = 0, model_name: str | None = None) -> float:
    rate_in, rate_out = RATES.get(model_name or model(platform)) or RATES[DEFAULT_MODELS[platform]]
    return round(input_tokens / 1e6 * rate_in + output_tokens / 1e6 * rate_out + searches * SEARCH_FEE[platform], 6)


def _is_maps_link(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.netloc.lower()
    return host.startswith("maps.google.") or host == "maps.app.goo.gl" or (".google." in f".{host}" and parts.path.startswith("/maps"))


def clean_sources(urls: list[Any]) -> list[str]:
    """Sources as a person would follow them: no map links, no tracking tag, each once, in the order given."""
    seen: dict[str, None] = {}
    for url in urls:
        if not isinstance(url, str) or not url.startswith("http") or _is_maps_link(url):
            continue
        parts = urlsplit(url)
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "utm_source"])
        seen[urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))] = None
    return list(seen)


def _post(url: str, *, headers: dict[str, str], body: dict[str, Any], label: str) -> dict[str, Any]:
    """POST with a few retries on throttling and server errors."""
    last = ""
    for attempt in range(RETRIES):
        try:
            response = httpx.post(url, headers=headers, json=body, timeout=TIMEOUT_SECONDS)
        except httpx.HTTPError as exc:
            last = f"{label}: {exc}"
        else:
            if response.status_code < 400:
                return response.json()
            detail = response.text[:300]
            last = f"{label} {response.status_code}: {detail}"
            if response.status_code not in (408, 429) and response.status_code < 500:
                break
        time.sleep(1.5 * (attempt + 1))
    raise PlatformError(last)


def _openai(prompt: str, key: str, reading: str) -> PlatformAnswer:
    body: dict[str, Any] = {"model": model("openai"), "instructions": SYSTEM, "input": prompt, "max_output_tokens": MAX_TOKENS}
    if reading == SEARCH:
        body["tools"] = [{"type": "web_search"}]
    raw = _post("https://api.openai.com/v1/responses", headers={"Authorization": f"Bearer {key}"}, body=body, label="OpenAI")
    usage = raw.get("usage") or {}
    items = raw.get("output") or []
    parts = [c for item in items if item.get("type") == "message" for c in item.get("content") or []]
    return PlatformAnswer(
        text="".join(c.get("text") or "" for c in parts),
        citations=clean_sources([a.get("url") for c in parts for a in c.get("annotations") or [] if a.get("type") == "url_citation"]),
        input_tokens=usage.get("input_tokens") or 0,
        output_tokens=usage.get("output_tokens") or 0,
        searches=sum(1 for item in items if item.get("type") == "web_search_call"),
    )


def _perplexity(prompt: str, key: str, reading: str) -> PlatformAnswer:
    raw = _post(
        "https://api.perplexity.ai/v1/agent",
        headers={"Authorization": f"Bearer {key}"},
        body={"model": model("perplexity"), "instructions": PERPLEXITY_SYSTEM, "input": prompt, "tools": [{"type": "web_search"}], "max_output_tokens": MAX_TOKENS},
        label="Perplexity",
    )
    usage = raw.get("usage") or {}
    items = raw.get("output") or []
    parts = [c for item in items if item.get("type") == "message" for c in item.get("content") or []]
    found = [r.get("url") for item in items if item.get("type") == "search_results" for r in item.get("results") or []]
    cited = [a.get("url") for c in parts for a in c.get("annotations") or []]
    total = (usage.get("cost") or {}).get("total_cost")
    return PlatformAnswer(
        text="".join(c.get("text") or "" for c in parts),
        citations=clean_sources(found or cited),
        input_tokens=usage.get("input_tokens") or 0,
        output_tokens=usage.get("output_tokens") or 0,
        searches=sum(int((d or {}).get("invocation") or 0) for d in (usage.get("tool_calls_details") or {}).values()),
        cost_usd=float(total) if isinstance(total, (int, float)) else None,
    )


def _resolve_gemini_source(chunk: dict[str, Any]) -> str | None:
    """Gemini hands back a Google redirect in place of each source. Follow it one step to the real address."""
    web = chunk.get("web") or {}
    uri = web.get("uri") or ""
    if urlsplit(uri).netloc != GEMINI_REDIRECT_HOST:
        return uri or None
    try:
        target = httpx.head(uri, follow_redirects=False, timeout=15.0).headers.get("location")
    except httpx.HTTPError:
        target = None
    if target:
        return target
    # The redirect would not answer. The chunk's title is the source's domain, which is enough to tell whose site it is.
    title = (web.get("title") or "").strip().lower()
    return f"https://{title}" if title and " " not in title and "." in title else None


def _gemini(prompt: str, key: str, reading: str) -> PlatformAnswer:
    body: dict[str, Any] = {
        "contents": [{"parts": [{"text": f"{SYSTEM}\n\n{prompt}"}]}],
        # Left to itself the model spends most of its allowance thinking, and the answer comes back empty or cut short.
        "generationConfig": {"maxOutputTokens": MAX_TOKENS, "thinkingConfig": {"thinkingLevel": "low"}},
    }
    if reading == SEARCH:
        body["tools"] = [{"google_search": {}}]
    raw = _post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model('gemini')}:generateContent",
        headers={"x-goog-api-key": key},
        body=body,
        label="Gemini",
    )
    usage = raw.get("usageMetadata") or {}
    candidate = (raw.get("candidates") or [{}])[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    grounding = candidate.get("groundingMetadata") or {}
    chunks = grounding.get("groundingChunks") or []
    sources: list[Any] = []
    if chunks:
        with ThreadPoolExecutor(max_workers=8) as pool:
            sources = list(pool.map(_resolve_gemini_source, chunks))
    return PlatformAnswer(
        text="".join(p.get("text", "") for p in parts if not p.get("thought")),
        citations=clean_sources(sources),
        input_tokens=(usage.get("promptTokenCount") or 0) + (usage.get("toolUsePromptTokenCount") or 0),
        output_tokens=(usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0),
        searches=len(grounding.get("webSearchQueries") or []),
    )


def _anthropic(prompt: str, key: str, reading: str) -> PlatformAnswer:
    body: dict[str, Any] = {"model": model("anthropic"), "max_tokens": MAX_TOKENS, "messages": [{"role": "user", "content": f"{SYSTEM}\n\n{prompt}"}]}
    if reading == SEARCH:
        body["tools"] = [{"type": "web_search_20250305", "name": "web_search", "max_uses": ANTHROPIC_MAX_SEARCHES}]
    raw = _post("https://api.anthropic.com/v1/messages", headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, body=body, label="Anthropic")
    usage = raw.get("usage") or {}
    blocks = [b for b in raw.get("content") or [] if b.get("type") == "text"]
    return PlatformAnswer(
        text="".join(b.get("text", "") for b in blocks),
        citations=clean_sources([c.get("url") for b in blocks for c in b.get("citations") or []]),
        input_tokens=usage.get("input_tokens") or 0,
        output_tokens=usage.get("output_tokens") or 0,
        searches=(usage.get("server_tool_use") or {}).get("web_search_requests") or 0,
    )


_CALLS: dict[str, Callable[[str, str, str], PlatformAnswer]] = {
    "openai": _openai,
    "perplexity": _perplexity,
    "gemini": _gemini,
    "anthropic": _anthropic,
}


def ask(platform: str, prompt: str, reading: str = SEARCH) -> PlatformAnswer:
    """One prompt on one platform. `reading` is "search" (web search on) or "memory" (off)."""
    key = api_key(platform)
    if not key:
        raise PlatformError(f"No API key for {DISPLAY[platform]} on this install")
    if reading not in readings_for(platform):
        raise PlatformError(f"{DISPLAY[platform]} has no {reading} reading")
    answer = _CALLS[platform](prompt, key, reading)
    answer.model = model(platform)
    return answer


def write(platform: str, prompt: str) -> PlatformAnswer:
    """Use a platform as a writer, not as something being measured: no web search where it can be left off."""
    return ask(platform, prompt, MEMORY if MEMORY in readings_for(platform) else SEARCH)
