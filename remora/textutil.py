from __future__ import annotations

import re
from collections import Counter

STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "has",
    "have",
    "if",
    "in",
    "into",
    "is",
    "it",
    "of",
    "on",
    "or",
    "that",
    "the",
    "to",
    "was",
    "were",
    "will",
    "with",
    "you",
    "your",
    "this",
    "not",
    "but",
    "can",
    "just",
    "new",
    "get",
    "all",
    "out",
    "now",
    "up",
}


def normalize_ocr_text(text: str) -> str:
    cleaned = text.replace("\x0c", " ")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def clip(text: str, limit: int = 200) -> str:
    if len(text) <= limit:
        return text
    return f"{text[: limit - 3].rstrip()}..."


def tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9_\-]{1,}", text.lower())
    return [token for token in tokens if token not in STOP_WORDS and len(token) > 2]


def top_terms(texts: list[str], limit: int = 5) -> list[str]:
    counter: Counter[str] = Counter()
    for text in texts:
        counter.update(tokenize(text))
    return [term for term, _ in counter.most_common(limit)]
