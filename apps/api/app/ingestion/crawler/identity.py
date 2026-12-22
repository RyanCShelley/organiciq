"""Crawl identity retains distinctions that reporting URLs deliberately erase."""
from collections import Counter
from urllib.parse import unquote_plus, urlsplit, urlunsplit

from app.core.urls import normalize_url

_TRACKING = frozenset({
    "gclid", "dclid", "fbclid", "msclkid", "gbraid", "wbraid", "mc_cid", "mc_eid",
    "__hstc", "__hssc", "__hsfp",
})


def _tracking(part: str) -> bool:
    name = unquote_plus(part.partition("=")[0]).lower()
    return name.startswith("utm_") or name in _TRACKING


def crawl_key(url: str) -> str:
    """Default snapshot and reporting key for URLs without a competing slash spelling."""
    return _key(url, preserve_slash=False)


def request_key(url: str) -> str:
    """Before a fetch, /item and /item/ may return different HTTP responses."""
    return _key(url, preserve_slash=True)


def _key(url: str, *, preserve_slash: bool) -> str:
    """Keep the reporting host convention, but preserve path case and
    query order, repeated keys and encoding. Never issue a request to this key
    in place of the discovered URL.
    """
    normalized = normalize_url(url)
    if not normalized:
        return ""
    base = urlsplit(normalized)
    value = url.strip()
    original = urlsplit(value if "://" in value else f"https://{value}")
    query = "&".join(part for part in original.query.split("&") if not _tracking(part))
    path = original.path if preserve_slash else original.path.rstrip("/")
    return urlunsplit((base.scheme, base.netloc, path or "/", query, ""))


def snapshot_keys(requests: set[str]) -> dict[str, str]:
    """Preserve slash variants only where collapsing them would conflate observations."""
    compact = {key: crawl_key(key) for key in requests}
    counts = Counter(compact.values())
    return {key: key if counts[base] > 1 else base for key, base in compact.items()}
