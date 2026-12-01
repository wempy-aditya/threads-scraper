"""Article generation — compose a news-style article from an existing run's result.

One article per run (cached in SQLite). Regenerating overwrites it.
The LLM settings already configured in the app are reused (app.llm).
"""
import json
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    run_id INTEGER PRIMARY KEY,
    created_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    title TEXT,
    deck TEXT,
    body_md TEXT,
    model TEXT,
    endpoint TEXT,
    error TEXT,
    source TEXT
);
"""


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init(db_path: str):
    conn = _conn(db_path)
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()


def get(db_path: str, run_id: int) -> dict | None:
    init(db_path)
    conn = _conn(db_path)
    row = conn.execute("SELECT * FROM articles WHERE run_id = ?", (run_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def save(db_path: str, run_id: int, **fields):
    init(db_path)
    cols = {
        "created_at": time.time(),
        "status": "done",
        "title": "",
        "deck": "",
        "body_md": "",
        "model": "",
        "endpoint": "",
        "error": "",
        "source": "",
    }
    cols.update(fields)
    conn = _conn(db_path)
    conn.execute(
        """INSERT INTO articles (run_id, created_at, status, title, deck, body_md, model, endpoint, error, source)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(run_id) DO UPDATE SET
             created_at=excluded.created_at,
             status=excluded.status,
             title=excluded.title,
             deck=excluded.deck,
             body_md=excluded.body_md,
             model=excluded.model,
             endpoint=excluded.endpoint,
             error=excluded.error,
             source=excluded.source""",
        (
            run_id,
            cols["created_at"],
            cols["status"],
            cols["title"],
            cols["deck"],
            cols["body_md"],
            cols["model"],
            cols["endpoint"],
            cols["error"],
            cols["source"],
        ),
    )
    conn.commit()
    conn.close()


def delete(db_path: str, run_id: int):
    init(db_path)
    conn = _conn(db_path)
    conn.execute("DELETE FROM articles WHERE run_id = ?", (run_id,))
    conn.commit()
    conn.close()


def _load_raw(raw_file: str) -> dict:
    if not raw_file:
        return {}
    try:
        with open(raw_file, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
