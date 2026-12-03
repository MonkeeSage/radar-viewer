"""Fuzzy matching for the station picker."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TypeVar

T = TypeVar("T")


def _word_start(text: str, i: int) -> bool:
    return i == 0 or not text[i - 1].isalnum()


def score(term: str, text: str) -> int | None:
    """How well one search term matches text; None if it doesn't.

    The term's characters must appear in text in order, case aside. A run of
    them in a row scores higher than scattered ones, and more again at the
    start of a word, so "fort" ranks "Fort Worth" above "Frederick Port".
    """
    term, text = term.lower(), text.lower()
    if not term:
        return 0
    i = text.find(term)
    if i >= 0:
        # Prefer a match at a word start, then one nearer the beginning.
        whole = 100 + 10 * len(term)
        start = next(
            (j for j in range(i, len(text)) if text.startswith(term, j) and _word_start(text, j)),
            None,
        )
        if start is not None:
            return whole + 50 - min(start, 40)
        return whole - min(i, 40)
    total = 0
    pos = 0
    prev = -2
    for ch in term:
        i = text.find(ch, pos)
        if i < 0:
            return None
        total += 1 + 5 * (i == prev + 1) + 3 * _word_start(text, i) - min(i - pos, 3)
        prev, pos = i, i + 1
    return total


def rank(query: str, items: Iterable[T], text: Callable[[T], str]) -> list[T]:
    """The items matching every word of query, best first.

    Ties keep the order given; an empty query matches everything.
    """
    terms = query.split()
    scored = []
    for n, item in enumerate(items):
        haystack = text(item)
        total = 0
        for term in terms:
            s = score(term, haystack)
            if s is None:
                break
            total += s
        else:
            scored.append((-total, n, item))
    scored.sort(key=lambda entry: entry[:2])
    return [item for *_, item in scored]
