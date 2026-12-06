import os
import sqlite3

# Locally the file sits next to the code (backend/annotations.db). In production
# ANNOTATIONS_DB_PATH points it at a persistent volume, e.g. /data/annotations.db.
_DEFAULT_PATH = os.path.join(os.path.dirname(__file__), "..", "annotations.db")


def db_path() -> str:
    return os.getenv("ANNOTATIONS_DB_PATH") or _DEFAULT_PATH


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(db_path())
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS annotations (
            id          TEXT PRIMARY KEY,
            user_id     TEXT NOT NULL,
            timestamp   TEXT NOT NULL,
            category    TEXT NOT NULL,
            value       TEXT NOT NULL,
            notes       TEXT,
            created_at  TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()
