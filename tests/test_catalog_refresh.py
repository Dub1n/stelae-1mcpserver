from __future__ import annotations

import multiprocessing
import os
import sqlite3
import time
from pathlib import Path

import pytest

from catalog_db import BUNDLED_DB_PATH
from catalog_refresh import SUCCESS_INTERVAL_SECONDS, refresh_catalog
import scrape


NEW_ENTRY = "- [test-server](https://example.com/test-server) - Test server for files"


def _names(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {row[0] for row in conn.execute("SELECT name FROM servers")}


def _refresh_times(path: Path) -> dict[str, float]:
    with sqlite3.connect(path) as conn:
        return dict(conn.execute("SELECT name, value FROM catalog_refresh_state"))


def _refresh_in_process(db_path: str, marker_path: str, results) -> None:
    def fetch() -> list[str]:
        fd = os.open(marker_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as marker:
            marker.write("started")
        time.sleep(0.25)
        return [NEW_ENTRY]

    results.put(refresh_catalog(db_path=db_path, source_fetcher=fetch))


def _failing_refresh_in_process(db_path: str, attempts_path: str, results) -> None:
    def fetch() -> list[str]:
        with open(attempts_path, "a", encoding="utf-8") as attempts:
            attempts.write("attempt\n")
        time.sleep(0.25)
        raise TimeoutError("controlled source outage")

    results.put(refresh_catalog(db_path=db_path, source_fetcher=fetch))


def _crash_refresh_after_receipt(db_path: str) -> None:
    def crash() -> list[str]:
        os._exit(23)

    refresh_catalog(
        db_path=db_path,
        source_fetcher=crash,
        clock=lambda: 300_000,
    )


def test_refresh_records_success_and_skips_for_24_hours(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime" / "catalog.db"

    delay = refresh_catalog(
        db_path=db_path,
        source_fetcher=lambda: [NEW_ENTRY],
        clock=lambda: 100_000,
    )

    assert delay == SUCCESS_INTERVAL_SECONDS
    assert "test-server" in _names(db_path)
    assert _refresh_times(db_path)["last_success"] == 100_000
    assert refresh_catalog(
        db_path=db_path,
        source_fetcher=lambda: (_ for _ in ()).throw(AssertionError("must skip")),
        clock=lambda: 100_001,
    ) == SUCCESS_INTERVAL_SECONDS - 1
    assert refresh_catalog(
        db_path=db_path,
        force=True,
        source_fetcher=lambda: [NEW_ENTRY],
        clock=lambda: 100_001,
    ) == SUCCESS_INTERVAL_SECONDS


def test_catalog_entry_urls_are_not_requested(
    tmp_path: Path, monkeypatch
) -> None:
    def unexpected_request(*_args, **_kwargs):
        raise AssertionError("catalogue URLs are metadata, not fetch targets")

    monkeypatch.setattr(scrape.requests, "get", unexpected_request)
    db_path = tmp_path / "catalog.db"

    delay = refresh_catalog(
        db_path=db_path,
        source_fetcher=lambda: [NEW_ENTRY],
    )
    assert SUCCESS_INTERVAL_SECONDS - 1 <= delay <= SUCCESS_INTERVAL_SECONDS
    assert "test-server" in _names(db_path)


def test_refresh_rejects_bundled_database_without_writing() -> None:
    before = BUNDLED_DB_PATH.read_bytes()

    with pytest.raises(ValueError, match="bundled catalog database is read-only"):
        refresh_catalog(
            db_path=BUNDLED_DB_PATH,
            source_fetcher=lambda: (_ for _ in ()).throw(
                AssertionError("must reject before network fetch")
            ),
        )

    assert BUNDLED_DB_PATH.read_bytes() == before


def test_failed_refresh_preserves_snapshot_and_uses_24_hour_attempt_gate(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "catalog.db"
    initial_names = _names(BUNDLED_DB_PATH)
    delay = refresh_catalog(
        db_path=db_path,
        source_fetcher=lambda: (_ for _ in ()).throw(TimeoutError("source blocked")),
        clock=lambda: 200_000,
    )

    assert delay == SUCCESS_INTERVAL_SECONDS
    assert _names(db_path) == initial_names
    assert _refresh_times(db_path)["last_failure"] == 200_000
    assert refresh_catalog(
        db_path=db_path,
        source_fetcher=lambda: (_ for _ in ()).throw(AssertionError("must retry later")),
        clock=lambda: 200_010,
    ) == SUCCESS_INTERVAL_SECONDS - 10
    assert refresh_catalog(
        db_path=db_path,
        source_fetcher=lambda: [NEW_ENTRY],
        clock=lambda: 200_000 + SUCCESS_INTERVAL_SECONDS,
    ) == SUCCESS_INTERVAL_SECONDS


def test_successful_refresh_gate_starts_at_completion(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.db"
    clock_values = iter((500_000, 500_050, 500_050))

    assert refresh_catalog(
        db_path=db_path,
        source_fetcher=lambda: [NEW_ENTRY],
        clock=lambda: next(clock_values),
    ) == SUCCESS_INTERVAL_SECONDS - 50
    assert refresh_catalog(
        db_path=db_path,
        source_fetcher=lambda: (_ for _ in ()).throw(AssertionError("must skip")),
        clock=lambda: 500_051,
    ) == SUCCESS_INTERVAL_SECONDS - 1


def test_refresh_recovers_after_sources_return(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "catalog.db"

    def down() -> list[str]:
        raise TimeoutError("controlled source outage")

    monkeypatch.setattr(scrape, "get_source1", down)
    monkeypatch.setattr(scrape, "get_source3", down)
    assert refresh_catalog(
        db_path=db_path,
        source_fetcher=scrape.get_all_sources,
        clock=lambda: 400_000,
    ) == SUCCESS_INTERVAL_SECONDS
    assert "test-server" not in _names(db_path)
    assert _refresh_times(db_path)["last_failure"] == 400_000

    monkeypatch.setattr(
        scrape,
        "get_source3",
        lambda: ["- [test-server](https://example.com/test-server) - Recovered"],
    )
    assert refresh_catalog(
        db_path=db_path,
        source_fetcher=scrape.get_all_sources,
        clock=lambda: 400_000 + SUCCESS_INTERVAL_SECONDS,
    ) == SUCCESS_INTERVAL_SECONDS
    assert "test-server" in _names(db_path)
    assert "last_failure" not in _refresh_times(db_path)


def test_overlapping_instances_share_one_refresh_attempt(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.db"
    marker_path = tmp_path / "attempted"
    context = multiprocessing.get_context("fork")
    results = context.Queue()
    processes = [
        context.Process(
            target=_refresh_in_process,
            args=(str(db_path), str(marker_path), results),
        )
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=15)

    assert all(process.exitcode == 0 for process in processes)
    refresh_delays = [results.get(timeout=2), results.get(timeout=2)]
    assert marker_path.read_text() == "started"
    assert len(refresh_delays) == 2
    assert all(
        SUCCESS_INTERVAL_SECONDS - 1 <= delay <= SUCCESS_INTERVAL_SECONDS
        for delay in refresh_delays
    )
    assert "test-server" in _names(db_path)


def test_start_receipt_survives_process_crash(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.db"
    context = multiprocessing.get_context("fork")
    process = context.Process(
        target=_crash_refresh_after_receipt,
        args=(str(db_path),),
    )
    process.start()
    process.join(timeout=15)

    assert process.exitcode == 23
    assert _refresh_times(db_path)["last_attempt"] == 300_000
    assert refresh_catalog(
        db_path=db_path,
        source_fetcher=lambda: (_ for _ in ()).throw(AssertionError("must skip")),
        clock=lambda: 300_010,
    ) == SUCCESS_INTERVAL_SECONDS - 10


def test_overlapping_failed_instances_serialize_failure_receipt(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.db"
    attempts_path = tmp_path / "attempts"
    context = multiprocessing.get_context("fork")
    results = context.Queue()
    processes = [
        context.Process(
            target=_failing_refresh_in_process,
            args=(str(db_path), str(attempts_path), results),
        )
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=15)

    assert all(process.exitcode == 0 for process in processes)
    delays = [results.get(timeout=2), results.get(timeout=2)]
    assert all(
        SUCCESS_INTERVAL_SECONDS - 1 <= delay <= SUCCESS_INTERVAL_SECONDS
        for delay in delays
    )
    assert attempts_path.read_text().splitlines() == ["attempt"]
    assert _refresh_times(db_path)["last_failure"] > 0
