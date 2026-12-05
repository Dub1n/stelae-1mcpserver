from __future__ import annotations

import sqlite3
from pathlib import Path

import search_backend
from search_backend import load_records, search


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


def test_load_records_observes_updates_from_another_process(tmp_path: Path) -> None:
    db_path = _build_catalog(tmp_path)
    assert len(load_records(db_path)) == 3

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO servers (name, description, url) VALUES (?, ?, ?)",
            ("calendar", "Schedule calendar events", "https://example.com/calendar"),
        )

    assert {record.name for record in load_records(db_path)} == {
        "filesystem",
        "ripgrep",
        "weather",
        "calendar",
    }
    assert search("calendar schedule", db_path=db_path)[0]["name"] == "calendar"


def test_missing_default_runtime_database_uses_bundled_read_only_seed(
    tmp_path: Path, monkeypatch
) -> None:
    runtime_path = tmp_path / "state" / "catalog.db"
    monkeypatch.setattr(search_backend, "DEFAULT_DB_PATH", runtime_path)

    records = load_records()

    assert records == load_records(search_backend.BUNDLED_DB_PATH)
    assert not runtime_path.exists()
