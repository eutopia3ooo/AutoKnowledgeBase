"""Local, dictionary-free tokenization. No trained vocabulary or document truncation."""
from __future__ import annotations

import re
import unicodedata

_EAST = r"\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\U00020000-\U000323af"
_PARTS = re.compile(f"([{_EAST}]+)|([^{_EAST}\\W_]+)", re.UNICODE)


def norm(text):
    return unicodedata.normalize("NFKC", text).casefold()


def cut(text, limit=240):
    return " ".join(text.split())[:limit]


def _terms(text, index):
    for m in _PARTS.finditer(norm(text)):
        eastern, word = m.groups()
        if eastern:
            if len(eastern) > 1:
                for n in range(len(eastern) - 1):
                    yield eastern[n:n + 2]
            if index or len(eastern) == 1:
                yield from eastern
        else:
            for n in range(0, len(word), 128):
                yield word[n:n + 128]


def extract(text):
    # Index every position in the source. Repetition alone need not inflate the index.
    return list(dict.fromkeys(_terms(text, True)))


def query_terms(text):
    return list(dict.fromkeys(_terms(text, False)))
