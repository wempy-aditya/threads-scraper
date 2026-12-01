"""News-article composer built on top of the existing LLM client.

The LLM acts as the AUTHOR of a news article: it reads the Threads data as
reporting material, then writes its own narrative prose. It must NOT produce a
list of citations or a post-by-post recap.
"""
import json
import re

from . import llm

ARTICLE_SYSTEM = """Kamu adalah wartawan senior di media digital Indonesia. Kamu menulis artikel, bukan merangkum forum.

Kamu diberi DATA MENTAH hasil pemantauan Threads (teks post, akun, jumlah like/reply/repost, dan satu ringkasan analitis). Anggap itu sebagai bahan laporan/wawancara. Tugasmu: TULIS ARTIKEL BERITA ORISINIL dalam Bahasa Indonesia, dengan suaramu sendiri sebagai penulis.

## Yang WAJIB dilakukan
- Tulis narasi jurnalistik yang mengalir: paragraf utuh, kalimat sambung, transisi wajar. Bukan daftar, bukan bullet, bukan "post @x mengatakan..., post @y mengatakan...".
- SINTESIS, jangan sitasi satu-satu. Kalau 20 akun mengeluhkan hal yang sama, tulis "keluhan senada datang dari puluhan akun" lalu cukup 1-2 contoh konkret, bukan enumerasi semua akun.
- Maksimal DUA kutipan langsung di seluruh artikel, dan hanya kalau benar-benar kuat. Selebihnya parafrase.
- Paling banyak sebut 4-5 nama akun di seluruh artikel. Jangan menulis deretan @username.
- Jangan menyalin kalimat post apa adanya ke badan artikel. Parafrase dulu.
- Sebut angka HANYA yang ada di data. Jangan mengarang statistik, tanggal, atau kutipan pejabat.
- Kalau data hanya berisi opini warganet, tulis sebagai "warganet menilai", bukan sebagai fakta.

## Yang DILARANG
- JANGAN membahas proses teknis pemantauan: jangan tulis "kata kunci yang dipakai", "pencarian ini", "data yang dihimpun", "tidak ada post yang memuat kata kunci", "dalam pantauan kami", atau sejenisnya. Pembaca ingin berita, bukan laporan sistem.
- JANGAN menulis "Artikel ini disusun oleh AI" atau menyebut model/LLM di badan artikel.
- JANGAN mengarang kutipan pejabat, institusi, atau angka resmi yang tidak ada di data.
- JANGAN menutup artikel dengan ringkasan yang mengulang isi ("Dapat disimpulkan bahwa...").

## Gaya bahasa
- Sedikit hiperbola dan menegangkan di judul + dua paragraf pertama, seperti media digital arus utama.
- Setelah itu nada bertanggung jawab: tetap dramatis, tapi tidak menuduh dan tidak mengklaim yang tidak ada di data.
- Kalimat bervariasi panjang-pendek. Hindari bahasa robot, hindari "Dalam era digital", hindari "dapat disimpulkan".

## Struktur output (Markdown, tanpa penjelasan lain)
Baris 1: `# JUDUL` (maks 14 kata, memancing tapi akurat)
Baris 2: `> DECK` (satu kalimat 20-30 kata)
Lalu: paragraf pembuka (lead) 2-3 kalimat — langsung ke inti, jangan basa-basi.
Lalu: 3-4 subjudul `## ` , masing-masing 1-2 paragraf naratif.
Lalu: satu paragraf penutup yang memberi konteks lebih luas atau pertanyaan terbuka.
Baris terakhir: `*Disusun dari <N> post dan <R> komentar publik di Threads.*`

Panjang 500-750 kata. Output HARUS dimulai dengan `# `."""

# Strips the citation-heavy patterns the model falls back into.
HANDLE_RE = re.compile(r"@[A-Za-z0-9_.]{2,}")


def _compact_posts(raw: dict, top_posts: list, limit: int = 28) -> tuple[list[dict], list[str]]:
    """Return (posts, themes). Posts stay short — the LLM needs themes, not essays."""
    out, seen = [], set()

    def push(p: dict):
        text = (p.get("text") or "").strip()
        if not text:
            return
        key = p.get("id") or text[:50]
        if key in seen:
            return
        seen.add(key)
        stats = p.get("stats") or {}
        out.append(
            {
                "text": text[:420],
                "likes": int(stats.get("like_count") or 0),
                "replies": int(stats.get("reply_count") or 0),
                "reposts": int(stats.get("repost_count") or 0),
            }
        )

    for p in top_posts or []:
        push({"text": p.get("text"), "stats": p.get("stats") or {}, "id": p.get("id")})
        if len(out) >= 10:
            break

    data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
    queries = data.get("queries") if isinstance(data, dict) else None
    sources = list(queries.values()) if isinstance(queries, dict) else [data]
    for src in sources:
        if not isinstance(src, dict):
            continue
        for key in ("top", "recent"):
            for t in (src.get(key) or {}).get("threads", []) or []:
                for p in t.get("posts", []) or []:
                    if len(out) >= limit:
                        return out, []
                    push({"id": p.get("id"), "text": p.get("text"), "stats": p.get("stats") or {}})

    return out, []


def _themes(analysis: str, limit: int = 8) -> list[str]:
    """Pull section headings out of the stored analysis as topic hints."""
    heads = re.findall(r"^#{2,3}\s+(.+)$", analysis or "", re.M)
    return [h.strip() for h in heads if h.strip()][:limit]


def compose(run_row: dict, raw: dict) -> tuple[dict, str]:
    """Return ({title, deck, body_md, source}, error)."""
    query = (run_row.get("query") or "").strip()
    analysis = run_row.get("analysis_markdown") or ""
    try:
        keywords = json.loads(run_row.get("keywords") or "[]")
    except json.JSONDecodeError:
        keywords = []
    try:
        top_posts = json.loads(run_row.get("top_posts") or "[]")
    except json.JSONDecodeError:
        top_posts = []

    posts, _ = _compact_posts(raw, top_posts)
    if not posts and not analysis:
        return {}, "Tidak ada data post untuk dijadikan artikel."

    stats = {
        "total_post": int(run_row.get("total_posts") or 0),
        "total_komentar": int(run_row.get("total_replies") or 0),
        "total_likes": int(run_row.get("total_likes") or 0),
        "total_reposts": int(run_row.get("total_reposts") or 0),
    }

    # Escalating attempts: some reasoning models return empty output on big prompts.
    attempts = (
        {"posts": posts[:28], "analysis": analysis[:2200], "budget": 8192},
        {"posts": posts[:16], "analysis": analysis[:1200], "budget": 6144},
        {"posts": posts[:8], "analysis": "", "budget": 4096},
    )

    last_err = ""
    for i, cfg in enumerate(attempts, 1):
        payload = {
            "topik": query,
            "keyword": keywords,
            "statistik": stats,
            "petunjuk_tema": _themes(analysis),
            "ringkasan_analitis": cfg["analysis"],
            "data_post": cfg["posts"],
        }
        try:
            out = llm._chat(
                [
                    {"role": "system", "content": ARTICLE_SYSTEM},
                    {
                        "role": "user",
                        "content": (
                            "Bahan laporan berikut berasal dari pemantauan Threads. "
                            "Tulis artikelnya sekarang.\n\n"
                            + json.dumps(payload, ensure_ascii=False)
                        ),
                    },
                ],
                max_tokens=cfg["budget"],
            )
        except Exception as e:  # noqa: BLE001 - surfaced to the UI
            last_err = f"{type(e).__name__}: {e}"
            continue

        if out and out.strip():
            parsed = _split(out.strip())
            parsed["body_md"] = _strip_meta(parsed["body_md"])
            if len(parsed["body_md"].split()) >= 120:
                return parsed, ""
            last_err = f"Artikel terlalu pendek ({len(parsed['body_md'].split())} kata)"
        else:
            last_err = f"LLM mengembalikan output kosong (percobaan {i})"

    return {}, last_err


def _strip_meta(md: str) -> str:
    """Drop paragraphs that leak the monitoring pipeline into the article."""
    banned = (
        "kata kunci", "pencarian ini", "data yang dihimpun", "dalam pantauan",
        "hasil pantauan", "artikel ini disusun", "disusun oleh ai", "model llm",
        "post yang dipantau", "tidak ada satu pun post",
    )
    keep = []
    for block in md.split("\n\n"):
        low = block.lower()
        if any(b in low for b in banned):
            continue
        keep.append(block)
    return "\n\n".join(keep).strip()


def _split(md: str) -> dict:
    """Pull title (#) and deck (>) out of the markdown, keep the rest as body."""
    lines = md.splitlines()
    title, deck, body = "", "", []
    for line in lines:
        s = line.strip()
        if not title and s.startswith("# "):
            title = s[2:].strip().strip("*_ ")
            continue
        if not deck and s.startswith(">"):
            deck = s.lstrip(">").strip()
            continue
        body.append(line)

    body_md = "\n".join(body).strip()
    if not title:
        for line in body:
            s = line.strip()
            if s and not s.startswith(("*", ">")):
                title = s.lstrip("#").strip()[:120]
                break
    return {"title": title, "deck": deck, "body_md": body_md, "source": "llm"}


def fallback(run_row: dict) -> dict:
    """Deterministic article from the stored analysis, used when the LLM fails."""
    query = run_row.get("query") or "Threads"
    analysis = run_row.get("analysis_markdown") or ""
    posts = int(run_row.get("total_posts") or 0)
    likes = int(run_row.get("total_likes") or 0)

    def _n(v: int) -> str:
        return f"{v:,}".replace(",", ".")

    title = f"Ramai di Threads: {query}"
    deck = f"{_n(posts)} post dan {_n(likes)} likes membahas {query} dalam beberapa jam terakhir."
    body = analysis or "_Belum ada analisis._"
    tail = f"\n\n*Disusun dari {_n(posts)} post publik di Threads.*"
    return {"title": title, "deck": deck, "body_md": body + tail, "source": "local-fallback"}
