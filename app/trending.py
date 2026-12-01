"""Trending topics leaderboard — computed once per day (Asia/Jakarta), cached in SQLite.

Signal: Threads tag pages expose "N recent threads" per tag, which is a velocity
proxy. We score candidate topics by recent volume + total size + engagement of
their top posts, then keep the top N.
"""
import json
import math
import os
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from threads import discovery, refs  # noqa: E402

WIB = ZoneInfo("Asia/Jakarta")

# Generic words that are not real "topics" — they dominate raw volume.
BLOCK = {
    "viral", "trending", "fyp", "berita", "news", "update", "info", "indonesia",
    "indonesia viral", "threads", "thread", "postingan", "konten", "fyp indonesia",
    # ambiguous single words that would dominate ranking without meaning much
    "ai", "demo", "artis", "crypto",
}

# Seed candidates: Indonesian current-affairs / entertainment / sports / tech.
SEEDS = [
    "karhutla", "prabowo", "jokowi", "anies", "ganjar", "riza patria",
    "kpk", "dpr", "demo", "bbm", "subsidi", "rupiah", "ihsg", "inflasi",
    "ria ricis", "raffi ahmad", "kiky saputri", "artis", "selebgram",
    "timnas indonesia", "liga indonesia", "pssi", "bulutangkis",
    "gempa", "banjir", "kebakaran", "cuaca ekstrem", "bmkg",
    "bitcoin", "crypto", "saham", "ai", "iphone", "startup",
]


def today_key() -> str:
    return datetime.now(WIB).strftime("%Y-%m-%d")


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init(db_path: str):
    conn = _conn(db_path)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS trending (
               day TEXT PRIMARY KEY,
               generated_at REAL,
               status TEXT NOT NULL DEFAULT 'running',
               items TEXT,
               error TEXT
           )"""
    )
    conn.commit()
    conn.close()


def get(db_path: str, day: str | None = None) -> dict | None:
    init(db_path)
    day = day or today_key()
    conn = _conn(db_path)
    row = conn.execute("SELECT * FROM trending WHERE day = ?", (day,)).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    try:
        d["items"] = json.loads(d.get("items") or "[]")
    except json.JSONDecodeError:
        d["items"] = []
    return d


def save(db_path: str, day: str, status: str, items: list | None = None, error: str = ""):
    init(db_path)
    conn = _conn(db_path)
    conn.execute(
        """INSERT INTO trending (day, generated_at, status, items, error)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(day) DO UPDATE SET
             generated_at=excluded.generated_at,
             status=excluded.status,
             items=excluded.items,
             error=excluded.error""",
        (day, time.time(), status, json.dumps(items or [], ensure_ascii=False), error),
    )
    conn.commit()
    conn.close()


def clear(db_path: str, day: str | None = None):
    init(db_path)
    day = day or today_key()
    conn = _conn(db_path)
    conn.execute("DELETE FROM trending WHERE day = ?", (day,))
    conn.commit()
    conn.close()


def _seed_keywords(db_path: str, days: int = 7, limit: int = 20) -> list[str]:
    """Pull distinct keywords from recent runs so the board follows what user reads."""
    try:
        conn = _conn(db_path)
        cutoff = time.time() - days * 86400
        rows = conn.execute(
            "SELECT keywords FROM runs WHERE created_at >= ? AND keywords IS NOT NULL "
            "ORDER BY created_at DESC LIMIT 60",
            (cutoff,),
        ).fetchall()
        conn.close()
    except sqlite3.Error:
        return []
    out, seen = [], set()
    for r in rows:
        try:
            kws = json.loads(r["keywords"] or "[]")
        except json.JSONDecodeError:
            continue
        if not isinstance(kws, list):
            continue
        for kw in kws:
            if not isinstance(kw, str):
                continue
            kw = kw.strip()
            low = kw.lower()
            if not kw or low in BLOCK or low in seen or len(kw) < 3:
                continue
            seen.add(low)
            out.append(kw)
            if len(out) >= limit:
                return out
    return out


def _fetch(seed: str) -> dict | None:
    """Fetch one tag: thread counts + top posts engagement."""
    try:
        tag = refs.resolve_tag(seed)
        res = discovery.search_tag(tag)
    except Exception as e:  # noqa: BLE001 - upstream is flaky, skip candidate
        return {"name": seed, "error": str(e)[:160]}

    info = res.get("tag") or {}
    threads = res.get("threads") or []
    name = info.get("name") or seed
    if name.strip().lower() in BLOCK:
        return None

    best, engagement = None, 0
    for t in threads[:5]:
        for p in (t.get("posts") or [])[:1]:
            s = p.get("stats") or {}
            score = sum(
                int(s.get(k) or 0)
                for k in ("like_count", "reply_count", "repost_count", "quote_count")
            )
            engagement += score
            if best is None or score > best.get("score", -1):
                best = {
                    "score": score,
                    "author": (p.get("author") or {}).get("username") or "",
                    "text": (p.get("text") or "").strip()[:180],
                    "link": p.get("link") or "",
                    "likes": int(s.get("like_count") or 0),
                    "replies": int(s.get("reply_count") or 0),
                    "reposts": int(s.get("repost_count") or 0),
                }

    return {
        "name": name,
        "link": info.get("link") or "",
        "thread_count": info.get("thread_count"),
        "recent_thread_count": info.get("recent_thread_count"),
        "engagement": engagement,
        "sample": (best or {}).get("text") or "",
        "sample_author": (best or {}).get("author") or "",
        "sample_link": (best or {}).get("link") or "",
        "sample_likes": (best or {}).get("likes") or 0,
        "sample_replies": (best or {}).get("replies") or 0,
    }


def _rank(rows: list[dict]) -> list[dict]:
    ok = [r for r in rows if r and not r.get("error")]
    if not ok:
        return []

    max_recent = max((r.get("recent_thread_count") or 0) for r in ok) or 1
    max_total = max((r.get("thread_count") or 0) for r in ok) or 1
    max_eng = max((r.get("engagement") or 0) for r in ok) or 1
    log_max = math.log10(max_total + 1) or 1

    for r in ok:
        recent = r.get("recent_thread_count") or 0
        total = r.get("thread_count") or 0
        eng = r.get("engagement") or 0
        recent_n = recent / max_recent if recent else 0.0
        total_n = math.log10(total + 1) / log_max if total else 0.0
        eng_n = eng / max_eng if eng else 0.0
        # velocity dominates; size and engagement break ties
        r["score"] = round(0.55 * recent_n + 0.25 * total_n + 0.20 * eng_n, 4)

    ok.sort(key=lambda r: (r["score"], r.get("recent_thread_count") or 0), reverse=True)
    for i, r in enumerate(ok, 1):
        r["rank"] = i
    return ok


def compute(db_path: str, day: str | None = None, limit: int = 10, on_progress=None) -> list[dict]:
    """Scrape candidate tags, score them, persist, return ranked items."""
    day = day or today_key()
    seeds = list(dict.fromkeys(SEEDS + _seed_keywords(db_path)))
    if on_progress:
        on_progress(f"Memeriksa {len(seeds)} kandidat topik…")

    rows = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for i, r in enumerate(ex.map(_fetch, seeds), 1):
            rows.append(r)
            if on_progress and (i % 5 == 0 or i == len(seeds)):
                on_progress(f"{i}/{len(seeds)} kandidat diperiksa…")

    ranked = _rank(rows)[:limit]
    save(db_path, day, "done", ranked)
    return ranked


def ensure_today(db_path: str, force: bool = False) -> dict:
    """Return today's cached board, computing it if missing/forced/stale-day."""
    day = today_key()
    if force:
        clear(db_path, day)
    existing = get(db_path, day)
    if existing and existing.get("status") == "done" and not force:
        return existing
    return {
        "day": day,
        "status": existing.get("status") if existing else "missing",
        "generated_at": existing.get("generated_at") if existing else None,
        "items": existing.get("items") if existing else [],
    }
