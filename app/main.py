"""Threads News — FastAPI app. LLM-driven Threads digest webapp."""
import asyncio
import json
import os

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from . import db, settings, pipeline, trending, wordcloud, articles, article_writer
from .pipeline import STAGES, STAGE_LABELS

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE, "data")
RAW_DIR = os.path.join(DATA_DIR, "raw")
os.makedirs(RAW_DIR, exist_ok=True)
DB_PATH = os.path.join(BASE, "threads_news.db")
db.init_db(DB_PATH)

# Public origin used for share links / Open Graph tags. Set PUBLIC_BASE
# (e.g. https://news.example.com) when running behind a reverse proxy or tunnel.
PUBLIC_BASE_DEFAULT = os.environ.get("PUBLIC_BASE_DEFAULT", "")

app = FastAPI(title="Threads News")

_buffers: dict[str, list[str]] = {}


def _index() -> str:
    path = os.path.join(BASE, "templates", "index.html")
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


@app.get("/", response_class=HTMLResponse)
def index():
    return _index()


@app.get("/run/{run_id}", response_class=HTMLResponse)
def run_page(run_id: int, request: Request):
    """Serve the SPA shell, but with per-run Open Graph tags so shared links unfurl."""
    html = _index()
    row = db.get_run(DB_PATH, run_id)
    if not row:
        return html

    d = json.loads(row)
    url = f"{_public_base(request)}/run/{run_id}"
    query = (d.get("query") or "Threads News").strip()
    title = f"{query} — Threads News"
    posts = int(d.get("total_posts") or 0)
    replies = int(d.get("total_replies") or 0)
    likes = int(d.get("total_likes") or 0)

    def _n(v: int) -> str:
        return f"{v:,}".replace(",", ".")

    desc = f"{_n(posts)} post · {_n(replies)} replies · {_n(likes)} likes dari Threads"
    if d.get("keywords"):
        try:
            kws = json.loads(d["keywords"] or "[]")
            if isinstance(kws, list) and kws:
                desc = f"Keyword: {', '.join(map(str, kws[:4]))} · {desc}"
        except json.JSONDecodeError:
            pass

    og = (
        f'<meta property="og:type" content="article">'
        f'<meta property="og:site_name" content="Threads News">'
        f'<meta property="og:title" content="{_attr(title)}">'
        f'<meta property="og:description" content="{_attr(desc)}">'
        f'<meta property="og:url" content="{_attr(url)}">'
        f'<meta name="twitter:card" content="summary_large_image">'
        f'<meta name="twitter:title" content="{_attr(title)}">'
        f'<meta name="twitter:description" content="{_attr(desc)}">'
        f'<link rel="canonical" href="{_attr(url)}">'
    )
    html = html.replace("<title>Threads News</title>", f"<title>{_attr(title)}</title>{og}", 1)
    return html


def _attr(s: str) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _public_base(request: Request) -> str:
    """Public origin, honouring the Cloudflare tunnel in front of us.

    Order: PUBLIC_BASE env var -> public default -> X-Forwarded-* headers ->
    request host. The default matters because sharing a link while browsing the
    LAN IP must still produce the public domain.
    """
    forced = (os.environ.get("PUBLIC_BASE") or PUBLIC_BASE_DEFAULT or "").rstrip("/")
    if forced:
        return forced
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
    ).split(",")[0].strip()
    return f"{proto}://{host}"


@app.get("/history", response_class=HTMLResponse)
def history_page():
    return _index()


@app.get("/run/{run_id}/article", response_class=HTMLResponse)
def article_page(run_id: int, request: Request):
    """Article view — its own page so the result page stays a data view."""
    html = _index()
    row = db.get_run(DB_PATH, run_id)
    if not row:
        return html
    d = json.loads(row)
    art = articles.get(DB_PATH, run_id) or {}
    title = (art.get("title") or d.get("query") or "Artikel").strip()
    deck = (art.get("deck") or "").strip()
    url = f"{_public_base(request)}/run/{run_id}/article"
    full_title = f"{title} — Threads News"
    og = (
        f'<meta property="og:type" content="article">'
        f'<meta property="og:site_name" content="Threads News">'
        f'<meta property="og:title" content="{_attr(full_title)}">'
        f'<meta property="og:description" content="{_attr(deck or title)}">'
        f'<meta property="og:url" content="{_attr(url)}">'
        f'<meta name="twitter:card" content="summary_large_image">'
        f'<meta name="twitter:title" content="{_attr(full_title)}">'
        f'<meta name="twitter:description" content="{_attr(deck or title)}">'
        f'<link rel="canonical" href="{_attr(url)}">'
    )
    return html.replace("<title>Threads News</title>", f"<title>{_attr(full_title)}</title>{og}", 1)


@app.get("/trending", response_class=HTMLResponse)
def trending_page():
    return _index()


@app.get("/api/trending")
async def api_trending(refresh: int = 0):
    """Today's trending board. Cached per WIB day; ?refresh=1 recomputes.

    If today's cache is missing (first visit of the day) a background job starts
    and this returns status='running' so the UI can poll.
    """
    day = trending.today_key()
    cached = await asyncio.to_thread(trending.get, DB_PATH, day)
    if cached and cached.get("status") == "done" and not refresh:
        return {"day": day, "status": "done", "cached": True,
                "generated_at": cached.get("generated_at"), "items": cached.get("items") or []}

    if refresh or not cached or cached.get("status") != "running":
        await asyncio.to_thread(trending.save, DB_PATH, day, "running", [], "")
        asyncio.create_task(_trending_job(day))

    return {"day": day, "status": "running", "cached": False,
            "generated_at": cached.get("generated_at") if cached else None,
            "items": (cached or {}).get("items") or []}


async def _trending_job(day: str):
    try:
        await asyncio.to_thread(trending.compute, DB_PATH, day, 10, None)
    except Exception as e:  # noqa: BLE001 - surface to UI instead of crashing task
        await asyncio.to_thread(trending.save, DB_PATH, day, "error", [], str(e)[:300])


@app.get("/api/settings")
def api_get_settings():
    return settings.masked()


@app.post("/api/settings")
async def api_post_settings(payload: dict):
    allowed = {"api_url", "api_key", "model", "temperature"}
    cleaned = {k: v for k, v in (payload or {}).items() if k in allowed}
    settings.save(cleaned)
    return settings.masked()


@app.get("/api/history")
def api_history(q: str = "", sort: str = "newest", status: str = "", limit: int = 200):
    return [json.loads(r) for r in db.list_runs(DB_PATH, q=q, sort=sort, status=status, limit=limit)]


@app.post("/api/history/delete")
async def api_history_delete(payload: dict):
    ids = (payload or {}).get("ids") or []
    clean = []
    for i in ids:
        try:
            clean.append(int(i))
        except (TypeError, ValueError):
            pass
    if not clean:
        return JSONResponse({"error": "ids kosong"}, status_code=400)
    result = await asyncio.to_thread(db.delete_runs, DB_PATH, clean)
    return result


@app.get("/api/run/{run_id}")
def api_run(run_id: int):
    row = db.get_run(DB_PATH, run_id)
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)
    return json.loads(row)


@app.get("/api/run/{run_id}/words")
def api_run_words(run_id: int, limit: int = 70):
    """Word frequencies over the FULL raw scrape (not just the top 10 posts)."""
    row = db.get_run(DB_PATH, run_id)
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)
    d = json.loads(row)
    return {"words": wordcloud.compute(d.get("raw_file") or "", limit=limit)}


@app.get("/api/run/{run_id}/article")
def api_get_article(run_id: int):
    art = articles.get(DB_PATH, run_id)
    if not art:
        return {"exists": False}
    art["exists"] = True
    return art


@app.post("/api/run/{run_id}/article")
async def api_generate_article(run_id: int, payload: dict | None = None):
    """Generate (or regenerate) a news article for a finished run."""
    row = db.get_run(DB_PATH, run_id)
    if not row:
        return JSONResponse({"error": "run tidak ditemukan"}, status_code=404)
    run_row = json.loads(row)
    if run_row.get("status") != "done":
        return JSONResponse({"error": "run belum selesai"}, status_code=409)

    force = bool((payload or {}).get("force"))
    existing = articles.get(DB_PATH, run_id)
    if existing and existing.get("status") == "done" and existing.get("body_md") and not force:
        existing["exists"] = True
        existing["cached"] = True
        return existing

    # Article writing takes 30-120 s. Run it in the background and let the
    # client poll, so the request never times out at the proxy.
    articles.save(DB_PATH, run_id, status="running")
    asyncio.create_task(_article_job(run_id, run_row))
    return {"status": "running", "exists": True, "run_id": run_id}


async def _article_job(run_id: int, run_row: dict):
    def work():
        from . import llm as _llm

        try:
            cfg = _llm._cfg()
            model, endpoint = (cfg[2] or ""), (cfg[0] or "")
        except Exception:
            model, endpoint = "", ""

        raw = articles._load_raw(run_row.get("raw_file") or "")
        data, err = article_writer.compose(run_row, raw)
        if err or not data.get("body_md"):
            fb = article_writer.fallback(run_row)
            articles.save(
                DB_PATH,
                run_id,
                status="done",
                title=fb["title"],
                deck=fb["deck"],
                body_md=fb["body_md"],
                model=model,
                endpoint=endpoint,
                error=err or "fallback",
                source="local-fallback",
            )
            return
        articles.save(
            DB_PATH,
            run_id,
            status="done",
            title=data.get("title") or "",
            deck=data.get("deck") or "",
            body_md=data.get("body_md") or "",
            model=model,
            endpoint=endpoint,
            error="",
            source="llm",
        )

    try:
        await asyncio.to_thread(work)
    except Exception as e:  # noqa: BLE001 - never let the task die silently
        articles.save(DB_PATH, run_id, status="error", error=str(e)[:300])


@app.delete("/api/run/{run_id}/article")
def api_delete_article(run_id: int):
    articles.delete(DB_PATH, run_id)
    return {"deleted": True}


@app.post("/api/run")
async def api_run(payload: dict):
    query = ((payload or {}).get("query") or "").strip()
    if not query:
        return JSONResponse({"error": "query kosong"}, status_code=400)
    run_id, _ = await asyncio.to_thread(db.create_run, DB_PATH, query)
    _buffers[run_id] = []
    asyncio.create_task(_drive(run_id, query))
    return {"run_id": run_id}


async def _drive(run_id: str, query: str):
    def emit(stage: str, detail: str = "", payload: dict | None = None):
        event = {"stage": stage, "detail": detail, "payload": payload or {}}
        _buffers.setdefault(run_id, []).append(json.dumps(event, ensure_ascii=False))

    await asyncio.to_thread(pipeline.run_pipeline, run_id, query, emit, RAW_DIR, DB_PATH)


@app.get("/api/run/{run_id}/events")
async def api_run_events(run_id: str):
    async def gen():
        idx = 0
        last_status = None
        while True:
            buf = _buffers.get(run_id, [])
            while idx < len(buf):
                yield f"data: {buf[idx]}\n\n"
                idx += 1
            row = db.get_run(DB_PATH, int(run_id))
            if row:
                d = json.loads(row)
                st = d.get("status")
                if st in ("done", "error"):
                    # replay any buffered leftovers, then close
                    buf = _buffers.get(run_id, [])
                    while idx < len(buf):
                        yield f"data: {buf[idx]}\n\n"
                        idx += 1
                    return
            await asyncio.sleep(0.6)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/health")
def health():
    return {"status": "ok", "stages": STAGES, "stages_labels": STAGE_LABELS}
