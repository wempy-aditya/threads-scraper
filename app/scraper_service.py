"""Thin wrapper around the threads scraper library (imported directly).

Uses: threads.discovery.search_posts (top + recent) and threads.posts.get_replies
for a sample of posts to enrich with comments.
"""
import sys
import os

# make `threads` package importable (it lives at project root)
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from threads import discovery, posts  # noqa: E402


def search(query: str) -> dict:
    """Run top + recent search for each keyword, dedupe posts by id."""
    top = discovery.search_posts(query, sort="top")
    recent = discovery.search_posts(query, sort="recent")
    return {"top": top, "recent": recent}


def get_replies_sample(post_ids: list[str], max_posts: int = 8) -> dict:
    out = {}
    for pid in post_ids[:max_posts]:
        if not pid:
            continue
        try:
            out[pid] = posts.get_replies(pid)
        except Exception as e:
            out[pid] = {"error": str(e)}
    return out


def post_ids_of(raw: dict, limit: int = 8) -> list[str]:
    ids = []
    seen = set()
    for key in ("top", "recent"):
        for t in (raw.get(key) or {}).get("threads", []):
            for p in t.get("posts", []):
                pid = p.get("id")
                if pid and pid not in seen:
                    seen.add(pid)
                    ids.append(pid)
                    if len(ids) >= limit:
                        return ids
    return ids
