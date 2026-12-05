from __future__ import annotations

import os
import re
import sqlite3
from urllib.parse import urlsplit
from pathlib import Path
import argparse
import logging

import requests
from requests import PreparedRequest
from requests.auth import AuthBase

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional helper for local dev
    load_dotenv = None

if load_dotenv is not None:
    load_dotenv()

from search_backend import DEFAULT_DB_PATH

# Constants
HEADER = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/58.0.3029.110 Safari/537.3"
    )
}
ROOT_DIR = Path(__file__).parent
DB_PATH = DEFAULT_DB_PATH
TXT_PATH = ROOT_DIR / 'db' / 'mcp_servers.txt'
logger = logging.getLogger(__name__)
SOURCE_REQUEST_TIMEOUT = (3, 10)


class _NoAuth(AuthBase):
    def __call__(self, request: PreparedRequest) -> PreparedRequest:
        return request


NO_AUTH = _NoAuth()


# Scraping functions

def clean_text(text: str) -> str:
    """
    Remove tags, bold markdown, new lines, and common emoji ranges from the given text.
    """
    clean = re.sub(r"<[^>]+>", "", text)
    clean = clean.replace("**", "").replace("__", "").replace("\n", "")
    clean = re.sub(r"[^\x00-\x7F]+", "", clean)
    return clean


def get_source1():
    repo_url = (
        "https://raw.githubusercontent.com/punkpeye/awesome-mcp-servers/refs/heads/main/README.md"
    )
    response = requests.get(
        repo_url,
        headers=HEADER,
        auth=NO_AUTH,
        timeout=SOURCE_REQUEST_TIMEOUT,
        allow_redirects=False,
    )
    response.raise_for_status()
    section = _read_section(response.text, "## Server Implementations", "## Frameworks")
    lines = [clean_text(ln) for ln in section.splitlines() if ln.startswith("- ")]
    return lines


def get_source3():
    repo_url = "https://raw.githubusercontent.com/wong2/awesome-mcp-servers/refs/heads/main/README.md"
    response = requests.get(
        repo_url,
        headers=HEADER,
        auth=NO_AUTH,
        timeout=SOURCE_REQUEST_TIMEOUT,
        allow_redirects=False,
    )
    response.raise_for_status()
    section = _read_section(response.text, "## Official Servers", "## Clients")
    section = section.replace("## Community Servers", '')
    lines = [clean_text(ln) for ln in section.splitlines() if ln.strip().startswith("- ")]
    return lines


def get_all_sources():
    lines = []
    failures = []
    for name, source in (
        ("punkpeye", get_source1),
        ("wong2", get_source3),
    ):
        try:
            source_lines = source()
            if not read_servers_from_lines(source_lines):
                raise ValueError("source has no valid HTTP(S) catalogue entries")
            lines.extend(source_lines)
        except Exception as exc:
            logger.warning("Skipping unavailable %s catalog source: %s", name, exc)
            failures.append(exc)
    if not lines:
        raise RuntimeError("all catalog sources are unavailable or changed layout") from (
            failures[-1] if failures else None
        )
    return lines


def _read_section(text, start, end):
    start_position = text.find(start)
    if start_position < 0:
        raise ValueError(f"catalog source is missing section {start!r}")
    start_position += len(start)
    end_position = text.find(end, start_position)
    if end_position < 0:
        raise ValueError(f"catalog source is missing section boundary {end!r}")
    return text[start_position:end_position]


def is_inert_http_url(url):
    if not url or any(character.isspace() for character in url):
        return False
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme.lower() in {"http", "https"}
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
        and (port is None or 0 < port < 65536)
    )

# Database functions

def create_db_and_table(db_path):
    conn = sqlite3.connect(str(db_path))
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS servers (
            name TEXT PRIMARY KEY,
            description TEXT,
            url TEXT
        )
    ''')
    conn.commit()
    conn.close()


def read_servers_from_txt(txt_path):
    servers = []
    if not os.path.exists(txt_path):
        return servers
    with open(txt_path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            match = re.match(r'- \[([^\]]+)\]\(([^)]+)\)\s*-\s*(.+)', line)
            if not match:
                continue
            name, url, description = match.groups()
            if is_inert_http_url(url):
                servers.append((name, description, url))
    return servers


def read_servers_from_lines(lines):
    """Parse the source markdown entries using the bundled catalog's format."""

    servers = []
    for line in lines:
        normalized = clean_text(line.strip())
        match = re.search(r"\[([^\]]+)\]\(([^)\s]+)\)", normalized)
        if not match:
            continue
        description = re.search(r"\s+-\s+(.+)$", normalized[match.end() :])
        url = match.group(2)
        if description and is_inert_http_url(url):
            servers.append((match.group(1), description.group(1).strip(), url))
    return servers


if __name__ == '__main__':
    from catalog_refresh import refresh_catalog

    parser = argparse.ArgumentParser(description="Refresh the MCP discovery catalogue")
    parser.add_argument(
        "--force",
        action="store_true",
        help="refresh now even if the catalogue is inside its normal freshness window",
    )
    args = parser.parse_args()
    delay = refresh_catalog(force=args.force)
    if delay:
        logger.info("Catalogue refresh deferred; next attempt in %.0f seconds", delay)
