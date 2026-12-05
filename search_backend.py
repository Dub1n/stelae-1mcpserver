"""Offline search backend for the 1mcp discovery server.

The upstream project relied on OpenAI embeddings + FAISS. This fork replaces
that dependency with a lightweight lexical scorer built directly on the bundled
SQLite catalogue so the server can run without any external API keys.
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
import sqlite3
from pathlib import Path
import re
from typing import List


ROOT_DIR = Path(__file__).parent
DEFAULT_DB_PATH = ROOT_DIR / "db" / "server_list.db"

_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class ServerRecord:
    """Simple container for catalogue rows with pre-tokenised text."""

    name: str
    description: str
    url: str
    tokens: frozenset[str]


def _tokenize(text: str) -> frozenset[str]:
    if not text:
        return frozenset()
    return frozenset(_TOKEN_RE.findall(text.lower()))


def _normalise_path(db_path: Path | str | None) -> Path:
    return Path(db_path) if db_path else DEFAULT_DB_PATH


@lru_cache(maxsize=1)
def load_records(db_path: Path | str | None = None) -> tuple[ServerRecord, ...]:
    """Load the discovery catalogue from SQLite and memoise the result."""

    path = _normalise_path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"Discovery database not found: {path}")

    conn = sqlite3.connect(path)
    try:
        cursor = conn.execute("SELECT name, description, url FROM servers")
        rows = cursor.fetchall()
    finally:
        conn.close()

    records = tuple(
        ServerRecord(name=name or "", description=desc or "", url=url or "", tokens=_tokenize(desc))
        for name, desc, url in rows
    )
    return records


def clear_cache() -> None:
    """Force the next search to reload the SQLite catalogue."""

    load_records.cache_clear()  # type: ignore[attr-defined]


def _score_tokens(query_tokens: frozenset[str], record: ServerRecord, raw_query: str) -> float:
    if not query_tokens or not record.tokens:
        return 0.0

    intersection = len(query_tokens & record.tokens)
    if intersection == 0:
        return 0.0

    union = len(query_tokens | record.tokens)
    jaccard = intersection / union if union else 0.0
    coverage = intersection / len(query_tokens)
    ratio = SequenceMatcher(None, raw_query, record.description.lower()).ratio()

    # Weighted blend: emphasise token overlap, keep a small lexical similarity term
    return (0.65 * jaccard) + (0.25 * coverage) + (0.10 * ratio)


def _fallback_score(raw_query: str, record: ServerRecord) -> float:
    if not raw_query or not record.description:
        return 0.0
    return SequenceMatcher(None, raw_query, record.description.lower()).ratio()


def search(
    query: str,
    top_k: int = 20,
    *,
    db_path: Path | str | None = None,
) -> List[dict[str, object]]:
    """Return up to ``top_k`` matching servers from the catalogue.

    Each result mirrors the structure of the original FAISS-backed search:
    ``{"name": str, "description": str, "url": str, "score": float}``.
    """

    query = (query or "").strip()
    if top_k <= 0 or not query:
        return []

    raw_query = query.lower()
    query_tokens = frozenset(_TOKEN_RE.findall(raw_query))
    if not query_tokens:
        return []

    records = load_records(db_path)
    scored: list[tuple[float, ServerRecord]] = []

    for record in records:
        score = _score_tokens(query_tokens, record, raw_query)
        if score > 0:
            scored.append((score, record))

    if not scored:
        # Provide a deterministic fallback so the caller can relay “no matches”
        fallback = sorted(
            ((_fallback_score(raw_query, record), record) for record in records),
            key=lambda item: item[0],
            reverse=True,
        )[:top_k]
        return [
            {"name": rec.name, "description": rec.description, "url": rec.url, "score": float(score)}
            for score, rec in fallback
            if rec.name or rec.description or rec.url
        ]

    scored.sort(key=lambda item: item[0], reverse=True)
    top_hits = scored[:top_k]
    return [
        {"name": rec.name, "description": rec.description, "url": rec.url, "score": float(score)}
        for score, rec in top_hits
    ]


__all__ = ["search", "load_records", "clear_cache", "ServerRecord", "DEFAULT_DB_PATH"]
