from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest
import requests

from maintain import maintain_db
import scrape


FIXTURES = Path(__file__).parent / "fixtures"


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


def _fixture_response(name: str) -> _Response:
    return _Response((FIXTURES / name).read_text(encoding="utf-8"))


def test_current_public_source_layouts_are_parsed_without_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_urls: list[str] = []

    def get(url: str, **kwargs: object) -> _Response:
        assert "Authorization" not in kwargs.get("headers", {})
        assert kwargs.get("auth") is scrape.NO_AUTH
        assert kwargs.get("allow_redirects") is False
        seen_urls.append(url)
        if "punkpeye" in url:
            return _fixture_response("punkpeye_readme.md")
        if "wong2" in url:
            return _fixture_response("wong2_readme.md")
        raise AssertionError(f"unexpected source URL: {url}")

    monkeypatch.setattr(scrape.requests, "get", get)

    entries = scrape.read_servers_from_lines(scrape.get_all_sources())

    assert {(name, url) for name, _, url in entries} == {
        ("catalog/example", "https://github.com/catalog/example"),
        ("1mcpserver", "https://github.com/particlefuture/1mcpserver"),
    }
    assert len(seen_urls) == 2
    assert all("metorial" not in url for url in seen_urls)


def test_source_outage_does_not_skip_healthy_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def down() -> list[str]:
        raise requests.Timeout("controlled outage")

    monkeypatch.setattr(scrape, "get_source1", down)
    monkeypatch.setattr(
        scrape,
        "get_source3",
        lambda: ["- [three](https://example.com/three) - Three"],
    )

    entries = scrape.read_servers_from_lines(scrape.get_all_sources())

    assert {name for name, _, _ in entries} == {"three"}


def test_all_sources_down_is_a_refresh_failure_not_an_empty_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def down() -> list[str]:
        raise requests.Timeout("controlled outage")

    monkeypatch.setattr(scrape, "get_source1", down)
    monkeypatch.setattr(scrape, "get_source3", down)

    with pytest.raises(RuntimeError, match="all catalog sources"):
        scrape.get_all_sources()


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://github.com/example/repo", True),
        ("http://example.com/mcp", True),
        ("javascript:alert(1)", False),
        ("file:///etc/passwd", False),
        ("ftp://example.com/server", False),
        ("https://user:secret@example.com/server", False),
        ("https://user@example.com/server", False),
        ("https://example.com:99999/server", False),
    ],
)
def test_catalog_urls_are_inert_http_urls(url: str, expected: bool) -> None:
    entries = scrape.read_servers_from_lines([f"- [server]({url}) - A server"])

    assert bool(entries) is expected


def test_maintenance_validates_metadata_without_network_requests(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "catalog.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE servers (name TEXT, url TEXT UNIQUE)")
        conn.executemany(
            "INSERT INTO servers (name, url) VALUES (?, ?)",
            [
                ("valid", "https://example.com/mcp"),
                ("userinfo", "https://user:secret@example.com/mcp"),
            ],
        )

    assert maintain_db(db_path) == ["https://user:secret@example.com/mcp"]

    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT name FROM servers").fetchall() == [
            ("valid",),
            ("userinfo",),
        ]


def test_readme_source_requests_never_include_github_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def get(url: str, **kwargs: object) -> _Response:
        assert "Authorization" not in kwargs.get("headers", {})
        assert kwargs.get("auth") is scrape.NO_AUTH
        assert kwargs.get("allow_redirects") is False
        return _fixture_response(
            "punkpeye_readme.md" if "punkpeye" in url else "wong2_readme.md"
        )

    monkeypatch.setattr(scrape.requests, "get", get)
    scrape.get_source1()
    scrape.get_source3()
    prepared = requests.Request(
        "GET",
        "https://raw.githubusercontent.com/",
        auth=scrape.NO_AUTH,
    ).prepare()
    assert "Authorization" not in prepared.headers
