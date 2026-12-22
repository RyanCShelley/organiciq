"""Crawl identity retains distinctions that reporting URLs deliberately erase."""
from urllib.parse import unquote_plus, urlsplit, urlunsplit

from app.core.urls import normalize_url

_TRACKING = frozenset({"gclid", "dclid", "fbclid", "msclkid", "gbraid", "wbraid", "mc_cid", "mc_eid"})


def _tracking(part: str) -> bool:
    name = unquote_plus(part.partition("=")[0]).lower()
    return name.startswith("utm_") or name in _TRACKING


def crawl_key(url: str) -> str:
    """Keep the reporting host and slash convention, but preserve path case and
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
    return urlunsplit((base.scheme, base.netloc, original.path.rstrip("/") or "/", query, ""))
