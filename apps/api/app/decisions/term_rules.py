"""Rules about search terms that hold whatever page they are judged for.

A strategist reviewing four real growth actions found terms the engine should never have put forward: a "best ..." search as a
title target on a single product page, a term the client's brand rules forbid, an exam question pasted in whole as an FAQ entry,
and "best tanning oil" reported missing from a title that read "Buy Best Tanning Oils". Each rule here answers one of those.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

#: Searches that ask for a comparison or a round-up. An article answers them; a page that sells one thing does not.
_LISTICLE = re.compile(
    r"(^|\s)(best|top(\s+\d+)?|\d+\s+best|vs\.?|versus|reviews?|alternatives?|compar(e|ed|ison|isons)|cheapest|ranked|rankings?)(\s|$)", re.I
)
#: An FAQ question longer than this is a pasted exam or prompt, not something a customer asks.
MAX_QUESTION_WORDS = 20
#: A question-shaped search needs this many impressions before it is offered as an FAQ entry.
MIN_QUESTION_IMPRESSIONS = 20
#: A search ranking beyond this is not one the page "already ranks for": wording in a title will not bring it to page one.
MAX_PHRASING_POSITION = 30.0
#: A search the page ranks this well for is one its title must go on saying.
PROTECT_POSITION = 10.0


def key(term: str) -> str:
    return " ".join((term or "").lower().split())


def is_listicle(term: str) -> bool:
    """A comparison or round-up search: "best tanning oil", "x vs y", "top 10 ...", "... reviews"."""
    return bool(_LISTICLE.search(key(term)))


def _words(value: str) -> list[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value or "").casefold())


def _stem(word: str) -> str:
    """Enough to see "oils" and "oil", "contractors" and "contractor", "companies" and "company" as one word. Not a stemmer."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("es") and word[-3] in "sxz":
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def says(term: str, text: str | None) -> bool:
    """Whether the text uses the term as a phrase, counting a plural as the same word."""
    needle, haystack = [_stem(w) for w in _words(term)], [_stem(w) for w in _words(text or "")]
    return bool(needle) and any(haystack[i:i + len(needle)] == needle for i in range(len(haystack) - len(needle) + 1))


def clean_excluded(terms: Iterable[str] | None) -> list[str]:
    """The excluded words and phrases, lower-cased, once each, longest first."""
    return sorted({key(t) for t in terms or [] if key(t)}, key=len, reverse=True)


def excluded_by(term: str, excluded: Iterable[str] | None) -> str | None:
    """The excluded word or phrase this term contains, if any. "natural" excludes "natural tanning oil", not "naturally"."""
    padded = f" {' '.join(_words(term))} "
    for phrase in clean_excluded(excluded):
        if f" {' '.join(_words(phrase))} " in padded:
            return phrase
    return None


def usable_question(question: str, impressions: int | None = None) -> bool:
    """Whether a question is worth offering as an FAQ entry: short enough to be a real question, and searched enough to matter.

    `impressions` is given for a search this page shows for; a question from the results page or a paired prompt has none.
    """
    words = _words(question)
    if not words or len(words) > MAX_QUESTION_WORDS:
        return False
    return impressions is None or impressions >= MIN_QUESTION_IMPRESSIONS
