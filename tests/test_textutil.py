from __future__ import annotations

from remora.textutil import clip, normalize_ocr_text, tokenize, top_terms


def test_normalize_ocr_text_collapses_whitespace_and_form_feed() -> None:
    raw = "  hello\x0c\n\n world\t from\t remora  "
    assert normalize_ocr_text(raw) == "hello world from remora"


def test_clip_keeps_short_text_unchanged() -> None:
    assert clip("short", limit=10) == "short"


def test_clip_truncates_and_adds_ellipsis() -> None:
    result = clip("abcdefghij", limit=8)
    assert result == "abcde..."


def test_tokenize_drops_stopwords_and_short_tokens() -> None:
    text = "This is a new API test for remora_v2 and useful docs"
    assert tokenize(text) == ["api", "test", "remora_v2", "useful", "docs"]


def test_top_terms_counts_tokens_across_texts() -> None:
    texts = [
        "write tests for remora",
        "tests improve remora quality",
        "quality tests matter",
    ]
    assert top_terms(texts, limit=3) == ["tests", "remora", "quality"]
