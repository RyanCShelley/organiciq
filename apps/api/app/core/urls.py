import re
from urllib.parse import urlsplit, urlunsplit

_LANDING_SENTINELS = {"(not set)", "(not provided)", "(none)", ""}
_SCHEME_PREFIX_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")


def normalize_url(raw: str) -> str:
    """Canonical URL for cross-source joins.

    Handles protocol, www, trailing slash, query, fragment, and host case.
    Path case is lowercased; original URL must still be stored separately as raw_url.
    """
    if not raw:
        return ""

    value = raw.strip()
    if not value:
        return ""

    if "://" not in value:
        value = f"https://{value}"

    try:
        parts = urlsplit(value)
        scheme = (parts.scheme or "https").lower()
        if scheme not in {"http", "https"}:
            scheme = "https"

        host = (parts.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]

        netloc = host
        if parts.port and parts.port not in {80, 443}:
            netloc = f"{host}:{parts.port}"
    except ValueError:
        return ""

    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    path = path.lower()

    # Drop query and fragment for canonical page identity.
    return urlunsplit((scheme, netloc, path, "", ""))


def url_variants(raw: str) -> list[str]:
    """Candidate URL representations (canonical, raw, trailing-slash, www, scheme) for DB matching."""
    text = (raw or "").strip()
    if not text:
        return []
    try:
        parts = urlsplit(text if "://" in text else f"https://{text}")
        _ = parts.port
    except ValueError:
        return []
    norm = normalize_url(text) or text
    variants: set[str] = {text, norm}
    for candidate in (text, norm):
        if candidate.endswith("/"):
            trimmed = candidate.rstrip("/")
            if trimmed and trimmed not in ("http:", "https:"):
                variants.add(trimmed)
        elif "?" not in candidate and "#" not in candidate:
            variants.add(f"{candidate}/")
    try:
        parts = urlsplit(norm)
    except ValueError:
        return []
    if parts.scheme in ("http", "https") and parts.netloc:
        host = parts.netloc
        hosts = {host, f"www.{host}" if not host.startswith("www.") else host[4:]}
        path = parts.path or "/"
        paths = {path, ""} if path == "/" else {path.rstrip("/"), f"{path.rstrip('/')}/"}
        for scheme in ("https", "http"):
            for h in hosts:
                for p in paths:
                    variants.add(f"{scheme}://{h}{p}")
    return list(variants)


def rewrite_url_host(raw_url: str, target_host: str) -> str:
    """Replace the URL host with target_host, preserving path/query/fragment."""
    host = (target_host or "").strip()
    if not host:
        return raw_url
    if "://" in host:
        host = urlsplit(host).hostname or host
    host = host.lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return raw_url

    value = (raw_url or "").strip()
    if not value:
        return raw_url
    if "://" not in value:
        value = f"https://{value}"

    parts = urlsplit(value)
    scheme = (parts.scheme or "https").lower()
    if scheme not in {"http", "https"}:
        scheme = "https"
    return urlunsplit((scheme, host, parts.path or "/", parts.query, parts.fragment))


def normalize_landing_page(raw: str, domain: str | None = None) -> str:
    """Canonical landing page. GA4 often returns a path; prefix with client domain when present."""
    value = (raw or "").strip()
    if value.lower() in _LANDING_SENTINELS:
        return value.lower()
    if value.startswith("/"):
        host = _host_only(domain)
        if host:
            return normalize_url(f"https://{host}{value}")
        path = value.lower()
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        return path
    return normalize_url(value)


def _host_only(value: str | None) -> str:
    """The bare host from anything domain-shaped.

    A client's path scope lives in its own field, but a path has been typed into
    the domain before now — and silently joining it onto a GA4 path produced
    `/section/section/page`, which still looks like a URL. Taking only the host
    makes that impossible.
    """
    host = (value or "").strip().lower()
    if not host:
        return ""
    if "://" in host:
        host = urlsplit(host).hostname or ""
    else:
        host = host.split("/", 1)[0]
    return host.removeprefix("www.").strip().strip(".")


def normalize_path_prefix(value: str | None) -> str | None:
    """Canonical path scope, or None for a whole site.

    Accepts the shapes a person types: `unmanned`, `/unmanned/`, or a full URL.
    Returns a lowercase path with a leading slash and no trailing one, matching
    how `normalize_url` stores paths so the two can be compared directly.
    """
    text = (value or "").strip()
    if not text:
        return None
    if "://" in text:
        text = urlsplit(text).path
    text = text.split("?", 1)[0].split("#", 1)[0]
    text = "/" + text.strip("/").lower()
    return None if text == "/" else text


def url_in_scope(normalized_url: str, prefix: str | None) -> bool:
    """Whether a URL belongs to a client scoped to `prefix`.

    A prefix matches its own page and anything beneath it, but not a sibling
    that merely starts with the same letters: `/unmanned` must not claim
    `/unmanned-sales`. Comparing on a path boundary is what makes that hold.
    """
    if not prefix:
        return True
    if not normalized_url:
        return False
    path = urlsplit(normalized_url).path.lower().rstrip("/") or "/"
    return path == prefix or path.startswith(f"{prefix}/")


#: Names that only mean something inside a network. A crawl of one of these
#: would be a request from the worker to its own neighbours.
_INTERNAL_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".corp", ".intranet")


def public_host_or_error(value: str | None) -> str | None:
    """None when `value` names a public site, otherwise why it does not.

    A domain or sitemap URL is something a person typed and the crawler then
    fetches from a process that holds every key. This is the early, readable
    refusal; the crawler's transport makes the same decision again on every
    request, because a name can resolve somewhere else later.
    """
    import ipaddress
    import socket

    text = (value or "").strip()
    if not text:
        return None
    if "\x00" in text:
        return "is not a valid web address"
    scheme_match = _SCHEME_PREFIX_RE.match(text)
    if (
        scheme_match
        and "://" not in text
        and not re.match(r"^[^/:]+:\d+(?:[/?#]|$)", text)
    ):
        return f"“{scheme_match.group(1).lower()}” is not a web address"
    try:
        parts = urlsplit(text if "://" in text else f"https://{text}")
        host = (parts.hostname or "").lower().rstrip(".")
        _ = parts.port
    except ValueError:
        return "is not a valid web address"
    if parts.scheme not in ("http", "https"):
        return f"“{parts.scheme}” is not a web address"
    if parts.username or parts.password:
        return "must not contain a username or password"
    if not host:
        return "has no host"
    if host == "localhost" or host.endswith(_INTERNAL_SUFFIXES) or "." not in host and ":" not in host:
        return f"“{host}” is not a public site"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # Reject non-canonical / octal / hex / short IPv4 literals (e.g. 0177.0.0.1, 0x7f.0.0.1, 127.1, 08.0.0.1).
        try:
            socket.inet_aton(host)
            return f"“{host}” is not a canonical public address"
        except OSError:
            pass
        if re.fullmatch(r"(?:0[xX][0-9a-fA-F]+|[0-9]+)(?:\.(?:0[xX][0-9a-fA-F]+|[0-9]+)){0,3}", host):
            return f"“{host}” is not a canonical public address"
        return None
    if not ip.is_global or ip.is_multicast:
        return f"{host} is a private or reserved address"
    return None


_PAGINATION = re.compile(r"(^|/)(page/\d+|page-\d+|p/\d+)/?$", re.I)
_PAGINATION_QUERY = re.compile(r"(^|&)(page|paged|pg|p)=\d+(&|$)", re.I)


def is_pagination(url: str) -> bool:
    """A numbered page of a list (/author/x/page/2, ?page=3): it repeats its list's template, so it is not judged on its own."""
    parts = urlsplit(url or "")
    return bool(_PAGINATION.search(parts.path) or _PAGINATION_QUERY.search(parts.query))
