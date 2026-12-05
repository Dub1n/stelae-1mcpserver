import logging
import sqlite3
from pathlib import Path

from catalog_db import BUNDLED_DB_PATH
from scrape import DB_PATH, is_inert_http_url

logger = logging.getLogger(__name__)


def maintain_db(db_path):
    path = Path(db_path).expanduser()
    if not path.exists():
        path = BUNDLED_DB_PATH
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        invalid_urls = [
            url
            for (url,) in conn.execute("SELECT url FROM servers").fetchall()
            if not is_inert_http_url(url)
        ]
        if invalid_urls:
            logger.warning("Found %d catalog entries with invalid URLs", len(invalid_urls))
        return invalid_urls
    finally:
        conn.close()


if __name__ == '__main__':
    maintain_db(DB_PATH)
