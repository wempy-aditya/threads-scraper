"""OpenAI-compatible LLM client + keyword extraction + analysis.

Falls back to local heuristics when LLM not configured.
"""
import json
import os
import re

import httpx

from . import settings

STOPWORDS_ID = {
    "yang", "di", "dan", "atau", "apa", "bagaimana", "kenapa", "kapan", "di mana",
    "hari", "ini", "tadi", "kemarin", "sedang", "lagi", "terjadi", "seputar",
    "tentang", "soal", "dengan", "untuk", "dari", "ke", "pada", "adalah",
    "sebutkan", "tampilkan", "cari", "tolong", "minta", "info", "informasi",
    "beritanya", "kabar", "terbaru", "hari", "ini", "pagi", "malam", "siang",
    "sore", "the", "a", "an", "what", "is", "happening", "today", "about",
    "yg", "sg", "singapura", "sgp",
}


def _cfg() -> tuple[str, str, str, float]:
    s = settings._load()
    url = (s.get("api_url") or "").rstrip("/")
    key = s.get("api_key") or ""
    model = s.get("model") or ""
    temp = s.get("temperature")
    try:
        temp = float(temp) if temp is not None else 0.3
    except Exception:
        temp = 0.3
    if url and not url.endswith("/chat/completions"):
        if url.endswith("/v1"):
            url = url + "/chat/completions"
        else:
            url = url + "/v1/chat/completions"
    return url, key, model, temp


def _chat(messages: list[dict], max_tokens: int = 2048) -> str | None:
    url, key, model, temp = _cfg()
    if not url or not model:
        return None
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body = {"model": model, "messages": messages, "temperature": temp, "max_tokens": max_tokens}
    with httpx.Client(timeout=120) as client:
        resp = client.post(url, json=body, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    return data["choices"][0]["message"]["content"]


# ---- keyword extraction --------------------------------------------------

KEYWORD_SYSTEM = (
    "You turn a natural-language news query (often Indonesian) into Threads search keywords.\n"
    "Rules:\n"
    "- Output ONLY JSON, no markdown, no extra text.\n"
    "- Shape: {\"keywords\": [\"kw1\", \"kw2\", ...], \"reason\": \"one sentence\"}\n"
    "- 2-4 keywords, each 1-3 words, in the language of the content (often Indonesian/English mix).\n"
    "- Keywords should be specific topics/entities, not generic words like 'hari ini'.\n"
    "- Prefer terms people would hashtag on Threads."
)


def extract_keywords(query: str) -> tuple[list[str], str, str]:
    """Return (keywords, source, error). source is 'llm' or 'local-fallback'."""
    err = ""
    try:
        out = _chat(
            [
                {"role": "system", "content": KEYWORD_SYSTEM},
                {"role": "user", "content": query},
            ],
            max_tokens=1024,
        )
        if out:
            # tolerate code fences
            out = re.sub(r"^```(?:json)?\s*|\s*```$", "", out.strip(), flags=re.DOTALL)
            data = json.loads(out)
            kws = [str(k).strip() for k in data.get("keywords", []) if str(k).strip()]
            if kws:
                return kws[:4], "llm", ""
            err = "LLM keyword output empty or unparseable"
    except Exception as e:
        err = str(e)
        print(f"[llm keywords fallback] {e}")
    # local fallback: strip stopwords, take longest remaining words
    words = re.findall(r"[A-Za-zÀ-ÿ0-9#]{2,}", query.lower())
    kept = [w for w in words if w not in STOPWORDS_ID]
    if not kept:
        kept = words[:3] or [query.strip()[:40]]
    # group into 1-2 phrases
    kws = []
    if len(kept) >= 2:
        kws.append(" ".join(kept[:2]))
    kws.extend(kept[:2])
    # dedupe
    seen = set()
    uniq = []
    for k in kws:
        kl = k.lower()
        if kl not in seen:
            seen.add(kl)
            uniq.append(k)
    return uniq[:3] or [query.strip()], "local-fallback", err


# ---- analysis ------------------------------------------------------------

ANALYSIS_SYSTEM = (
    "You are a news summarizer for Threads (Meta) posts. Input is JSON of threads "
    "(posts with text, author, stats, timestamps, media type).\n"
    "Rules:\n"
    "- Answer in Indonesian (the user writes in Indonesian).\n"
    "- Output in Markdown only.\n"
    "- Start with a 2-3 sentence summary of the news.\n"
    "- Then sections: ## Ringkasan, ## Poin-poin Penting (bullet list), "
    "## Sentimen & Tren (qualitative, based on stats), ## Tautan (pick 5-10 most relevant post links).\n"
    "- Use only facts from the input. Do not invent numbers. "
    "If a number is not in input, say so.\n"
    "- Keep it concise but complete. Max ~600 words."
)


def _compact_threads(raw: dict, max_posts: int = 60) -> list[dict]:
    sources = []
    if isinstance(raw, dict) and "queries" in raw:
        sources = list((raw.get("queries") or {}).values())
    else:
        sources = [raw]
    threads = []
    for src in sources:
        if not isinstance(src, dict) or "error" in src and not (src.get("top") or src.get("recent")):
            continue
        for key in ("top", "recent"):
            for t in (((src or {}).get(key) or {}).get("threads", []) or []):
                for p in t.get("posts", []) or []:
                    threads.append(p)
                    if len(threads) >= max_posts:
                        break
                if len(threads) >= max_posts:
                    break
        if len(threads) >= max_posts:
            break
    out = []
    for p in threads:
        out.append(
            {
                "id": p.get("id"),
                "link": p.get("link"),
                "author": (p.get("author") or {}).get("username"),
                "published_at": p.get("published_at"),
                "type": p.get("type"),
                "text": (p.get("text") or "")[:800],
                "stats": p.get("stats"),
            }
        )
    return out


def analyze(query: str, keywords: list[str], raw: dict, replies_summary: dict | None = None) -> tuple[str, str, str]:
    """Return (markdown, source, error). source is 'llm' or 'local-fallback'."""
    err = ""
    posts = _compact_threads(raw)
    payload = {"query": query, "keywords": keywords, "posts": posts}
    if replies_summary:
        payload["replies"] = replies_summary
    try:
        out = _chat(
            [
                {"role": "system", "content": ANALYSIS_SYSTEM},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            max_tokens=4096,
        )
        if out and out.strip():
            return out, "llm", ""
        err = "LLM analysis output empty"
    except Exception as e:
        err = str(e)
        print(f"[llm analyze fallback] {e}")
    # local fallback: template summary
    total = len(posts)
    lines = [
        f"# Ringkasan — {query}",
        "",
        f"**LLM tidak terkonfigurasi** — ini ringkasan otomatis dari {total} post Threads.",
        "",
        "## Poin-poin Penting",
        "",
    ]
    for p in posts[:10]:
        text = (p.get("text") or "").replace("\n", " ")[:160]
        author = p.get("author") or "anon"
        link = p.get("link") or ""
        lines.append(f"- @{author}: {text} — [{link}]({link})")
    lines += ["", "## Tautan", ""]
    for p in posts[:10]:
        lines.append(f"- [{p.get('link')}]({p.get('link')})")
    return "\n".join(lines), "local-fallback", err
