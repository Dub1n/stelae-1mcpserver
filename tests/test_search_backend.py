from __future__ import annotations

import sqlite3
from pathlib import Path

from search_backend import clear_cache, load_records, search


def _build_catalog(tmp_path: Path) -> Path:
    db_path = tmp_path / "servers.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE servers (
                name TEXT,
                description TEXT,
                url TEXT
            )
            """
        )
        conn.executemany(
            "INSERT INTO servers (name, description, url) VALUES (?, ?, ?)",
            [
                ("filesystem", "Read and write files locally", "https://example.com/fs"),
                ("ripgrep", "Search workspace text quickly", "https://example.com/rg"),
                (
                    "weather",
                    "Retrieve weather forecasts for any location",
                    "https://example.com/weather",
                ),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    clear_cache()
    return db_path


def test_load_records(tmp_path: Path) -> None:
    db_path = _build_catalog(tmp_path)

    records = load_records(db_path)
    assert len(records) == 3
    assert {rec.name for rec in records} == {"filesystem", "ripgrep", "weather"}


def test_search_prioritises_token_overlap(tmp_path: Path) -> None:
    db_path = _build_catalog(tmp_path)

    results = search("read files", db_path=db_path)
    assert results
    top_hit = results[0]
    assert top_hit["name"] == "filesystem"
    assert top_hit["url"] == "https://example.com/fs"
    assert top_hit["score"] > 0


def test_search_returns_fallback_when_no_match(tmp_path: Path) -> None:
    db_path = _build_catalog(tmp_path)

    results = search("quantum chess", db_path=db_path, top_k=2)
    assert len(results) == 2
    # No overlap, so fallback relies on lexical similarity — still returns dicts
    assert all("name" in hit and "description" in hit for hit in results)
