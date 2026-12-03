"""Deterministic multilingual (Vietnamese + English) sparse BM25 vectorizer.

Pure technical module inside `app.rag` (stdlib only, zero infrastructure imports):
- Uses deterministic `hashlib.blake2b` (32-bit unsigned index) — never Python's
  salted `hash()` — so sparse indices are 100% stable across process restarts.
- Preserves technical identifiers & codes verbatim (e.g. `NV004`, `KB027`,
  `SOP-SEC-01`, `LLM_MODEL`, `2312.10997`, `CORP-NET`).
- Dual-tokenizes Vietnamese words (indexes both NFC diacritic surface and
  ASCII-folded diacriticless surface, including `đ -> d`) so diacriticless
  queries (`vi_no_diacritics`) match diacritic Vietnamese chunks cleanly.
- Filters high-frequency Vietnamese and English stopwords.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import re
import unicodedata

# Preserve compound technical identifiers (codes with hyphens/underscores/dots/colons
# like SOP-SEC-01, LLM_MODEL, CORP-NET, arXiv:2312.10997, v2) as well as Unicode words.
_TOKEN_RE = re.compile(
    r"[0-9A-Za-zÀ-ỹ]+(?:[._:/-][0-9A-Za-zÀ-ỹ]+)*",
    re.UNICODE,
)

# Split sub-parts of compound tokens (e.g., `arxiv:2312.10997` -> `arxiv`, `2312.10997`, `2312`, `10997`)
_SUBPART_RE = re.compile(r"[:/_-]+")

# Keep indices inside signed 31-bit safe range (Qdrant supports u32, keeping <= 2^31-1 avoids any signed/unsigned quirks)
_SPARSE_INDEX_MASK = 0x7FFFFFFF

_STOPWORDS_EN: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "by",
        "can", "could", "did", "do", "does", "for", "from", "had", "has",
        "have", "how", "if", "in", "into", "is", "it", "its", "may", "must",
        "not", "of", "on", "or", "should", "that", "the", "their", "them",
        "there", "these", "they", "this", "to", "was", "were", "what",
        "when", "where", "which", "who", "why", "will", "with", "would",
    }
)

# Stopwords in both diacritic and ASCII-folded Vietnamese forms
_STOPWORDS_VI: frozenset[str] = frozenset(
    {
        "ai", "bao", "bi", "bị", "bởi", "boi", "cac", "các", "can", "cần",
        "cho", "co", "có", "con", "còn", "cua", "của", "cung", "cũng",
        "da", "đã", "dang", "đang", "de", "để", "den", "đến", "do", "đó",
        "duoc", "được", "gi", "gì", "hay", "hay", "hien", "hiện", "hoac",
        "hoặc", "khi", "khong", "không", "la", "là", "lai", "lại", "len",
        "lên", "ma", "mà", "may", "mấy", "moi", "mỗi", "mot", "một", "nao",
        "nào", "nay", "này", "neu", "nếu", "nhieu", "nhiêu", "nhiều", "nhu", "như",
        "nhung", "những", "noi", "nơi", "o", "ở", "phai", "phải", "qua",
        "ra", "sau", "se", "sẽ", "tai", "tại", "theo", "the", "thế", "thi",
        "thì", "trong", "tu", "từ", "va", "và", "vao", "vào", "ve", "về",
        "vi", "vì", "voi", "với",
    }
)

_STOPWORDS: frozenset[str] = _STOPWORDS_EN | _STOPWORDS_VI


def fold_vietnamese_ascii(text: str) -> str:
    """Strip Vietnamese diacritics and map `đ/Đ -> d` deterministically."""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFD", replaced)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return unicodedata.normalize("NFC", stripped)


def _is_technical_identifier(token: str) -> bool:
    """Return True if token contains digits or identifier separators (`-`, `_`, `.`, `:`)."""
    return any(ch.isdigit() or ch in "-_.:" for ch in token)


def _weighted_tokens_for_bm25(text: str) -> list[tuple[str, float]]:
    """Tokenize text into `(token, weight)` pairs preserving total mass = 1.0 per word.

    When a Vietnamese token has diacritics (`thông`), splitting its mass across
    `(diacritic, 0.5)` and `(ascii_folded, 0.5)` prevents Vietnamese words from
    receiving 2x weight relative to ASCII technical identifiers (`NV004`, `KB027`).
    """
    if not text:
        return []
    normalized = unicodedata.normalize("NFC", text).lower()
    raw_tokens = _TOKEN_RE.findall(normalized)
    out: list[tuple[str, float]] = []

    for tok in raw_tokens:
        if len(tok) < 2 and not tok.isdigit():
            continue

        is_tech = _is_technical_identifier(tok)
        if not is_tech and tok in _STOPWORDS:
            continue

        folded = fold_vietnamese_ascii(tok)
        if folded != tok and (is_tech or folded not in _STOPWORDS):
            out.append((tok, 0.5))
            out.append((folded, 0.5))
        else:
            out.append((tok, 1.0))

        # Also emit sub-tokens of compound identifiers at 0.5 weight
        if is_tech and _SUBPART_RE.search(tok):
            for part in _SUBPART_RE.split(tok):
                if len(part) >= 2 and part != tok and (part.isdigit() or part not in _STOPWORDS):
                    out.append((part, 0.5))

    return out


def tokenize_for_bm25(text: str) -> list[str]:
    """Tokenize Vietnamese/English text for deterministic BM25 sparse vectors."""
    return [tok for tok, _w in _weighted_tokens_for_bm25(text)]


def token_to_sparse_index(token: str) -> int:
    """Map a normalized token string to a deterministic 31-bit unsigned integer index."""
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=4).digest()
    return int.from_bytes(digest, byteorder="big", signed=False) & _SPARSE_INDEX_MASK


def text_to_sparse_vector(
    text: str,
    *,
    is_query: bool = False,
    k1: float = 1.2,
    b: float = 0.75,
    avgdl: float = 80.0,
) -> tuple[list[int], list[float]]:
    """Convert text into Qdrant-compatible `(indices, values)` Okapi BM25 sparse vector.

    Designed to pair with Qdrant `SparseVectorParams(modifier=Modifier.IDF)`.
    - For documents (`is_query=False`): applies Okapi BM25 TF saturation &
      document-length normalization (`k1=1.2, b=0.75, avgdl=80`).
    - For queries (`is_query=True`): preserves per-token mass (`0.5` for split
      Vietnamese dual tokens, `1.0` for exact ASCII/code tokens).
    """
    weighted = _weighted_tokens_for_bm25(text)
    if not weighted:
        return [], []

    tf_by_idx: dict[int, float] = {}
    q_weight_by_idx: dict[int, float] = {}
    total_mass = 0.0
    for tok, weight in weighted:
        idx = token_to_sparse_index(tok)
        tf_by_idx[idx] = tf_by_idx.get(idx, 0.0) + weight
        q_weight_by_idx[idx] = max(q_weight_by_idx.get(idx, 0.0), weight)
        total_mass += weight

    sorted_indices = sorted(tf_by_idx.keys())
    if is_query:
        values = [round(q_weight_by_idx[idx], 6) for idx in sorted_indices]
    else:
        denom_base = k1 * (1.0 - b + b * (total_mass / max(1.0, avgdl)))
        values = [
            round((tf_by_idx[idx] * (k1 + 1.0)) / (tf_by_idx[idx] + denom_base), 6)
            for idx in sorted_indices
        ]
    return sorted_indices, values
