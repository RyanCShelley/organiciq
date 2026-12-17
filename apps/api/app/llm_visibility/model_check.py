"""Are the models a run asks still the ones each platform offers, and has a newer one in the same line come out?

Each provider lists the models a key can use. This reads those lists and says two things: a model we ask is gone, or
a newer one of the same line is there. It changes nothing. A model swap moves every figure, so it is a decision for a
person, made on a known date, by setting LLM_MODEL_<PLATFORM> in the API's environment.

It cannot see a provider renaming its everyday line outright (Google's "Flash" becoming "Hydrogen"), and Perplexity
publishes no list. Those two stay a manual check against the provider's own pages.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.llm_visibility import platforms

TIMEOUT_SECONDS = 30.0
#: How each platform names one line of models: text before the version, and text after it.
_LINE = {
    "openai": re.compile(r"^(gpt-)(\d+(?:\.\d+)*)(-[a-z]+)$"),
    "gemini": re.compile(r"^(gemini-)(\d+(?:\.\d+)*)(-[a-z]+)$"),
    "anthropic": re.compile(r"^(claude-[a-z]+-)(\d+(?:-\d{1,2})*)()$"),
}


@dataclass
class Finding:
    platform: str
    model: str
    #: retired (the model we ask is not offered any more) | newer (a later one in the same line is)
    kind: str
    newer: str | None = None

    @property
    def what(self) -> str:
        name = platforms.DISPLAY[self.platform]
        if self.kind == "retired":
            return f"{name} is asked with {self.model}, which the provider no longer lists."
        return f"{name} is asked with {self.model}; {self.newer} is now available."

    @property
    def fix(self) -> str:
        env = f"LLM_MODEL_{self.platform.upper()}"
        if self.kind == "retired":
            return f"Check which model the {platforms.DISPLAY[self.platform]} app runs now and set {env} to it."
        return f"If the {platforms.DISPLAY[self.platform]} app has moved to it, set {env}={self.newer}. Figures will shift on that date."


def _get(url: str, headers: dict[str, str]) -> dict[str, Any]:
    response = httpx.get(url, headers=headers, timeout=TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()


def offered(platform: str) -> list[str] | None:
    """The model names the platform's key can use, or None where there is no list to read."""
    key = platforms.api_key(platform)
    if not key or platform == "perplexity":
        return None
    if platform == "openai":
        return [m["id"] for m in _get("https://api.openai.com/v1/models", {"Authorization": f"Bearer {key}"}).get("data", [])]
    if platform == "gemini":
        raw = _get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000", {"x-goog-api-key": key})
        return [m["name"].removeprefix("models/") for m in raw.get("models", [])]
    raw = _get("https://api.anthropic.com/v1/models?limit=1000", {"x-api-key": key, "anthropic-version": "2023-06-01"})
    return [m["id"] for m in raw.get("data", [])]


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.split(r"[.-]", text))


def compare(platform: str, model: str, names: list[str]) -> Finding | None:
    """What the provider's list says about the model we ask. Pure, so it is tested without a network."""
    if model not in names:
        return Finding(platform, model, "retired")
    pattern = _LINE.get(platform)
    ours = pattern.match(model) if pattern else None
    if not ours:
        return None
    later = [
        (_version(m.group(2)), name)
        for name in names
        if (m := pattern.match(name)) and (m.group(1), m.group(3)) == (ours.group(1), ours.group(3)) and _version(m.group(2)) > _version(ours.group(2))
    ]
    return Finding(platform, model, "newer", max(later)[1]) if later else None


def check() -> list[Finding]:
    """One finding per platform that needs a look. A provider that does not answer is skipped, not reported."""
    out: list[Finding] = []
    for platform in platforms.enabled_platforms():
        try:
            names = offered(platform)
        except (httpx.HTTPError, KeyError, ValueError):
            continue
        if names is None:
            continue
        finding = compare(platform, platforms.model(platform), names)
        if finding:
            out.append(finding)
    return out
