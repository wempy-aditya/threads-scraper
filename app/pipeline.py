"""Pipeline orchestrator: emit(stage, detail, payload) for SSE progress.

Stages:
  keyword  -> LLM extract keywords
  scrape   -> threads library search top+recent
  replies  -> fetch replies for a sample of top posts
  save_raw -> persist raw JSON to data/raw/<id>.json
  stats    -> compute aggregates for charts
  analyze  -> LLM summarise
  save_db  -> persist run row
  done
"""
import json
import os
import time

from . import db, llm, scraper_service

STAGES = ["keyword", "scrape", "replies", "save_raw", "stats", "analyze", "save_db", "done"]
STAGE_LABELS = {
    "keyword": "Memproses query → keyword",
    "scrape": "Scraping Threads (top + recent)",
    "replies": "Mengambil komentar post teratas",
    "save_raw": "Menyimpan raw JSON",
    "stats": "Menghitung statistik",
    "analyze": "Analisa LLM → ringkasan",
    "save_db": "Menyimpan ke database",
    "done": "Selesai",
}


def _aggregate_stats(raw: dict, replies: dict) -> dict:
    posts = []
    seen = set()
    sources = []
    if isinstance(raw, dict) and "queries" in raw:
        sources = list((raw.get("queries") or {}).values())
    else:
        sources = [raw]
    for src in sources:
        if not isinstance(src, dict) or "error" in src and not (src.get("top") or src.get("recent")):
            continue
        for key in ("top", "recent"):
            for t in (((src or {}).get(key) or {}).get("threads", []) or []):
                for p in t.get("posts", []) or []:
                    pid = p.get("id")
                    if pid in seen:
                        continue
                    seen.add(pid)
                    posts.append(p)

    total_posts = len(posts)
    total_replies = sum((p.get("stats") or {}).get("reply_count") or 0 for p in posts)
    total_likes = sum((p.get("stats") or {}).get("like_count") or 0 for p in posts)
    total_reposts = sum((p.get("stats") or {}).get("repost_count") or 0 for p in posts)
    total_quotes = sum((p.get("stats") or {}).get("quote_count") or 0 for p in posts)

    authors: dict[str, int] = {}
    media_types: dict[str, int] = {}
    for p in posts:
        a = (p.get("author") or {}).get("username") or "anon"
        authors[a] = authors.get(a, 0) + 1
        m = p.get("type") or "unknown"
        media_types[m] = media_types.get(m, 0) + 1

    authors_sorted = dict(sorted(authors.items(), key=lambda x: -x[1])[:10])
    top_posts = sorted(
        posts,
        key=lambda p: ((p.get("stats") or {}).get("like_count") or 0) + ((p.get("stats") or {}).get("reply_count") or 0),
        reverse=True,
    )[:10]

    top_posts_min = [
        {
            "id": p.get("id"),
            "link": p.get("link"),
            "author": (p.get("author") or {}).get("username"),
            "text": (p.get("text") or "")[:280],
            "published_at": p.get("published_at"),
            "stats": p.get("stats"),
        }
        for p in top_posts
    ]

    return {
        "total_posts": total_posts,
        "total_replies": total_replies,
        "total_likes": total_likes,
        "total_reposts": total_reposts,
        "total_quotes": total_quotes,
        "authors": authors_sorted,
        "media_types": media_types,
        "top_posts": top_posts_min,
    }


def run_pipeline(run_id: str, query: str, emit, raw_dir: str, db_path: str):
    rid = int(run_id)
    db.update_run(db_path, rid, status="running")

    try:
        # 1. keywords
        emit("keyword", f"Query: {query}")
        keywords, kw_source, kw_err = llm.extract_keywords(query)
        emit("keyword", f"Keyword: {', '.join(keywords)} ({kw_source})", {"keywords": keywords, "source": kw_source, "error": kw_err})

        # 2. scrape (top + recent per keyword)
        emit("scrape", "Mencari post Threads...")
        raw_all = {"queries": {}}
        for kw in keywords:
            emit("scrape", f"Scrape: {kw} (top+recent)")
            try:
                raw_all["queries"][kw] = scraper_service.search(kw)
            except Exception as e:
                raw_all["queries"][kw] = {"error": str(e)}
        emit("scrape", "Scrape selesai", {})

        # 3. replies for top posts
        emit("replies", "Mengambil komentar...")
        # gather reply candidates from first successful keyword scrape
        first_raw = {"top": {"threads": []}, "recent": {"threads": []}}
        for candidate in raw_all["queries"].values():
            if isinstance(candidate, dict) and "error" not in candidate:
                first_raw = candidate
                break
        pids = scraper_service.post_ids_of({"top": first_raw.get("top", {}), "recent": first_raw.get("recent", {})}, limit=5)
        replies = {}
        if pids:
            replies = scraper_service.get_replies_sample(pids, max_posts=5)
        emit("replies", f"Komentar diambil dari {len(replies)} post", {"reply_posts": len(replies)})

        raw_enriched = {"query": query, "keywords": keywords, "data": raw_all, "replies": replies}
        stats = _aggregate_stats(raw_all, replies)

        # 4. save raw JSON
        emit("save_raw", "Menyimpan raw JSON...")
        os.makedirs(raw_dir, exist_ok=True)
        raw_file = os.path.join(raw_dir, f"{run_id}.json")
        with open(raw_file, "w", encoding="utf-8") as f:
            json.dump(raw_enriched, f, ensure_ascii=False, indent=2)
        emit("save_raw", f"Raw: {raw_file}", {"raw_file": raw_file})

        # 5. stats
        emit("stats", "Menghitung statistik...", stats)
        db.update_run(
            db_path,
            rid,
            keywords=json.dumps(keywords, ensure_ascii=False),
            keyword_source=kw_source,
            keyword_error=kw_err,
            llm_model=(llm._cfg()[2] or ""),
            llm_endpoint=(llm._cfg()[0] or ""),
            raw_file=raw_file,
            total_posts=stats["total_posts"],
            total_replies=stats["total_replies"],
            total_likes=stats["total_likes"],
            total_reposts=stats["total_reposts"],
            total_quotes=stats["total_quotes"],
            authors=json.dumps(stats["authors"], ensure_ascii=False),
            media_types=json.dumps(stats["media_types"], ensure_ascii=False),
            top_posts=json.dumps(stats["top_posts"], ensure_ascii=False),
        )

        # 6. analyze
        emit("analyze", "Analisa LLM...")
        md, src, err = llm.analyze(query, keywords, raw_all, {"count": len(replies)})

        # 7. save db
        emit("save_db", "Menyimpan hasil...")
        db.update_run(db_path, rid, analysis_markdown=md, analysis_source=src, analysis_error=err, status="done")
        emit("done", "Pipeline selesai", {"run_id": run_id, "markdown_chars": len(md), "analysis_source": src})

    except Exception as e:
        import traceback

        traceback.print_exc()
        db.update_run(db_path, rid, status="error", error=str(e))
        emit("error", str(e), {"error": str(e)})
