"""Deteksi judul berita duplikat/near-duplicate sebelum panggilan AI."""

import re
from dataclasses import dataclass

_SOURCE_SUFFIX_RE = re.compile(
    r"\s+[-|–—]\s+"
    r"(?:CNBC Indonesia|Kontan(?:\.co\.id)?|Bisnis(?:\.com)?|IDX|BEI|Google News)"
    r"\s*$",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_TICKER_RE = re.compile(r"\b[A-Z]{4,5}\b")

_STOPWORDS = frozenset({
    "di", "ke", "dari", "yang", "dan", "untuk", "ini", "itu", "akan", "bisa",
    "jadi", "pada", "dengan", "oleh", "dalam", "adalah", "sebagai", "juga",
    "sudah", "belum", "masih", "agar", "atau", "karena", "soal", "terkait",
    "hingga", "sampai", "bagi", "para", "sang", "si", "the", "of", "to", "in",
    "on", "for", "and", "with", "a", "an", "per", "nya", "pun", "tak",
    "tidak", "lebih", "saat", "kini", "baru",
})

_COMMON_ACRONYMS = frozenset({
    "IHSG", "BEI", "IDX", "RUPS", "OJK", "BUMN", "MSCI", "FTSE", "FOMC",
    "PEFINDO", "JAKARTA", "SAHAM", "BURSA", "EMITEN", "DIVIDEN", "PASAR",
    "MODAL", "BANK", "NEWS", "VIDEO", "FOTO", "LIVE", "BISNIS", "KONTAN",
    "CNBC", "INDONESIA", "WALL", "STREET", "ASIA", "RUPIAH", "EMAS",
})


@dataclass(frozen=True)
class TitleFingerprint:
    tokens: frozenset
    numbers: frozenset
    tickers: frozenset


def _strip_source_suffix(title: str) -> str:
    return _SOURCE_SUFFIX_RE.sub("", str(title or "").strip()).strip()


def normalize_title(title: str) -> str:
    """Judul lowercase tanpa suffix sumber dan tanda baca."""
    text = _strip_source_suffix(title)
    text = _NON_ALNUM_RE.sub(" ", text.lower())
    return " ".join(text.split())


def title_fingerprint(title: str) -> TitleFingerprint:
    raw = _strip_source_suffix(title)
    tokens = frozenset(
        token for token in normalize_title(raw).split()
        if token not in _STOPWORDS and (len(token) > 1 or token.isdigit())
    )
    numbers = frozenset(token for token in tokens if token.isdigit())
    if raw.isupper():
        tickers = frozenset()
    else:
        tickers = frozenset(
            match.group(0)
            for match in _TICKER_RE.finditer(raw)
            if match.group(0) not in _COMMON_ACRONYMS
        )
    return TitleFingerprint(tokens=tokens, numbers=numbers, tickers=tickers)


def is_similar_title(
    first: TitleFingerprint,
    second: TitleFingerprint,
    threshold: float = 0.8,
) -> bool:
    """True bila dua judul kemungkinan berita yang sama (parafrase/sumber beda)."""
    if not first.tokens or not second.tokens:
        return False
    # Angka berbeda (mis. "7 emiten" vs "10 emiten") atau ticker beda -> bukan duplikat
    if first.numbers and second.numbers and first.numbers != second.numbers:
        return False
    if first.tickers and second.tickers and not (first.tickers & second.tickers):
        return False
    intersection = len(first.tokens & second.tokens)
    union = len(first.tokens | second.tokens)
    if union == 0:
        return False
    overlap = intersection / min(len(first.tokens), len(second.tokens))
    jaccard = intersection / union
    return overlap >= threshold and jaccard >= threshold - 0.15


def has_similar_title(
    fingerprint: TitleFingerprint,
    existing: list,
    threshold: float = 0.8,
) -> bool:
    return any(is_similar_title(fingerprint, other, threshold) for other in existing)
