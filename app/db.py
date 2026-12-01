"""Async-friendly SQLite layer (sync sqlite3, called via asyncio.to_thread)."""
import json
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    query TEXT NOT NULL,
    keywords TEXT,
    keyword_source TEXT,
    keyword_error TEXT,
    analysis_source TEXT,
    analysis_error TEXT,
    llm_model TEXT,
    llm_endpoint TEXT,
    raw_file TEXT,
    total_posts INTEGER DEFAULT 0,
    total_replies INTEGER DEFAULT 0,
    total_likes INTEGER DEFAULT 0,
    total_reposts INTEGER DEFAULT 0,
    total_quotes INTEGER DEFAULT 0,
    authors TEXT,
    media_types TEXT,
    top_posts TEXT,
    analysis_markdown TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at);
CREATE TABLE IF NOT EXISTS llm_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    api_url TEXT,
    api_key TEXT,
    model TEXT,
    temperature REAL
);
"""

DB_PATH = None  # set by main


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str):
    conn = _connect(db_path)
    conn.executescript(SCHEMA)
    # lightweight migration for existing DBs
    for col, ddl in {
        "keyword_error": "ALTER TABLE runs ADD COLUMN keyword_error TEXT",
        "analysis_source": "ALTER TABLE runs ADD COLUMN analysis_source TEXT",
        "analysis_error": "ALTER TABLE runs ADD COLUMN analysis_error TEXT",
    }.items():
        cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
        if col not in cols:
            conn.execute(ddl)
    conn.commit()
    conn.close()


def create_run(db_path: str, query: str) -> tuple[str, int]:
    init_db(db_path)
    ts = time.time()
    conn = _connect(db_path)
    cur = conn.execute("INSERT INTO runs (created_at, status, query) VALUES (?, 'pending', ?)", (ts, query))
    rid = cur.lastrowid
    conn.commit()
    conn.close()
    return str(rid), ts


def update_run(db_path: str, run_id: int, **fields):
    conn = _connect(db_path)
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [run_id]
        conn.execute(f"UPDATE runs SET {sets} WHERE id = ?", vals)
        conn.commit()
    conn.close()


def get_run(db_path: str, run_id: int) -> str | None:
    conn = _connect(db_path)
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    conn.close()
    if not row:
        return None
    return json.dumps(dict(row), ensure_ascii=False)


def list_runs(
    db_path: str,
    q: str = "",
    sort: str = "newest",
    status: str = "",
    limit: int = 200,
) -> list[str]:
    init_db(db_path)
    where, params = [], []
    if q:
        where.append("(query LIKE ? OR keywords LIKE ?)")
        params += [f"%{q}%", f"%{q}%"]
    if status:
        where.append("status = ?")
        params.append(status)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    order = {
        "newest": "created_at DESC",
        "oldest": "created_at ASC",
        "posts": "total_posts DESC, created_at DESC",
        "likes": "total_likes DESC, created_at DESC",
        "replies": "total_replies DESC, created_at DESC",
        "query": "query COLLATE NOCASE ASC",
    }.get(sort, "created_at DESC")
    conn = _connect(db_path)
    rows = conn.execute(
        f"SELECT * FROM runs {clause} ORDER BY {order} LIMIT ?", (*params, limit)
    ).fetchall()
    conn.close()
    return [json.dumps(dict(r), ensure_ascii=False) for r in rows]


def delete_runs(db_path: str, ids: list[int]) -> dict:
    """Delete runs + their raw JSON files. Returns {'deleted': n, 'files': [...]}"""
    import os

    init_db(db_path)
    conn = _connect(db_path)
    files = []
    for rid in ids:
        row = conn.execute("SELECT raw_file FROM runs WHERE id = ?", (rid,)).fetchone()
        if row and row["raw_file"]:
            files.append(row["raw_file"])
    placeholders = ",".join("?" for _ in ids)
    cur = conn.execute(f"DELETE FROM runs WHERE id IN ({placeholders})", ids)
    deleted = cur.rowcount
    conn.commit()
    conn.close()

    removed = []
    for f in files:
        try:
            if f and os.path.isfile(f):
                os.remove(f)
                removed.append(f)
        except OSError:
            pass
    return {"deleted": deleted, "files_removed": len(removed)}


def save_settings(db_path: str, data: dict):
    init_db(db_path)
    conn = _connect(db_path)
    conn.execute(
        "INSERT INTO llm_settings (id, api_url, api_key, model, temperature) VALUES (1, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET api_url=excluded.api_url, api_key=excluded.api_key, "
        "model=excluded.model, temperature=excluded.temperature",
        (data.get("api_url"), data.get("api_key"), data.get("model"), data.get("temperature")),
    )
    conn.commit()
    conn.close()


def load_settings(db_path: str) -> dict:
    init_db(db_path)
    conn = _connect(db_path)
    row = conn.execute("SELECT * FROM llm_settings WHERE id = 1").fetchone()
    conn.close()
    if not row:
        return {"api_url": "", "api_key": "", "model": "", "temperature": 0.3}
    return dict(row)
