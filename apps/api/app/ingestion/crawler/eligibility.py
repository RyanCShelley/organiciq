"""Which observed pages can fairly be compared for search improvements."""

import re
from urllib.parse import urlsplit

from app.core.urls import is_pagination


def utility_page(url: str) -> bool:
    """Private flows, not public landing pages containing words like 'accounting'."""
    path = urlsplit(url).path.strip("/").lower()
    return path in {"cart", "basket", "checkout", "my-account", "account", "login", "wp-login.php",
                    "sma-login", "account/login", "account/register", "account/recover"} or path.startswith("checkout/")


def expected_noindex(url: str) -> bool:
    """An archive exclusion alone does not justify a task to remove noindex."""
    path = urlsplit(url).path.strip("/").lower()
    return utility_page(url) or bool(re.fullmatch(r"(?:blog/)?(?:author|category|tag)/[^/]+", path))


def validated_alias(url: str, canonical: str | None, pages: dict) -> bool:
    """Require direct, same-site, matching evidence before grouping an alternate.

    A canonical declaration is a hint. Unread targets, chains, loops, redirects,
    noindex, and unrelated product variants do not establish an equivalent page.
    """
    if not canonical or canonical == url or urlsplit(url).hostname != urlsplit(canonical).hostname:
        return False
    # A bad canonical shared by two different products must not hide the second product.
    path, preferred = urlsplit(url).path, urlsplit(canonical).path
    if "/products/" in path and "/products/" in preferred:
        if path.rsplit("/products/", 1)[1].rstrip("/") != preferred.rsplit("/products/", 1)[1].rstrip("/"):
            return False
    source, target = pages.get(url), pages.get(canonical)
    if not source or not target or not target.indexable or target.canonical_url != canonical:
        return False
    for page in (source, target):
        if page.status_code != 200 or page.blocked_by_robots or page.soft_404 or not (page.title or "").strip():
            return False
    if source.description is None or target.description is None:
        return False
    return (source.title.strip() == target.title.strip()
            and source.description.strip() == target.description.strip())


def metadata_candidate(url: str) -> bool:
    return not is_pagination(url) and not utility_page(url)
