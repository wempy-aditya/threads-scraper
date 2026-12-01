# Threads News

Webapp digest Threads: ketik pertanyaan bebas → LLM mengubahnya jadi keyword →
scraper mengambil post + komentar Threads → LLM meringkas jadi markdown + chart →
dirender realtime (SSE) → tersimpan di SQLite sebagai history yang bisa dibuka lagi.

Fitur utama:

- **Pencarian LLM-driven** — pertanyaan bahasa natural diubah jadi keyword Threads
- **Realtime progress** — SSE per tahap (keyword → scrape → replies → simpan → analisa → DB)
- **Visualisasi** — bar chart author, doughnut tipe media, word cloud interaktif
- **Leaderboard trending harian** — top 10 topik, cache per hari WIB, tombol refresh
- **Generate artikel berita** — LLM menulis artikel gaya jurnalis dari hasil pencarian
- **History** — arsip dengan search, sort, filter status, dan hapus massal
- **Share** — tombol bagikan + Open Graph per hasil dan per artikel

## Stack

- Backend: FastAPI + uvicorn, SQLite, `httpx`
- Scraper: [omkarcloud/threads-scraper](https://github.com/omkarcloud/threads-scraper) dipakai
  sebagai **library** (import `threads/`), bukan service HTTP terpisah
- Frontend: satu file `templates/index.html` (vanilla JS + Chart.js + wordcloud2.js + marked)
- LLM: endpoint OpenAI-compatible apa pun (OpenAI, 9router, Ollama lokal, dsb.)

## Instalasi

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Menjalankan

```bash
python run.py            # bind 0.0.0.0:8085
```

Buka http://127.0.0.1:8085 — lalu isi Settings dengan API URL, API key, dan model
(endpoint harus OpenAI-compatible).

Port bisa diganti lewat env `PORT`. Untuk produksi di belakang reverse proxy/tunnel,
set `PUBLIC_BASE=https://domain-kamu` supaya link share dan Open Graph memakai domain
publik, bukan IP LAN.

## Endpoint

| Method | Path | Keterangan |
|---|---|---|
| GET | `/` | landing + preview trending + riwayat terakhir |
| GET | `/trending` | leaderboard topik harian |
| GET | `/history` | arsip hasil pencarian |
| GET | `/run/{id}` | hasil analisa (chart, word cloud, markdown, top posts) |
| GET | `/run/{id}/article` | artikel berita hasil generate |
| POST | `/api/run` | mulai pencarian baru → `{run_id}` |
| GET | `/api/run/{id}` | detail run |
| GET | `/api/run/{id}/events` | progress SSE |
| GET | `/api/run/{id}/words` | frekuensi kata untuk word cloud |
| GET/POST/DELETE | `/api/run/{id}/article` | baca / tulis / hapus artikel |
| GET | `/api/history` | daftar arsip (`q`, `sort`, `status`, `limit`) |
| POST | `/api/history/delete` | hapus arsip + raw JSON |
| GET | `/api/trending` | trending hari ini (`?refresh=1` untuk hitung ulang) |
| GET/POST | `/api/settings` | konfigurasi LLM |
| GET | `/health` | health check |

## Struktur

```
app/
  main.py            routes + background jobs
  pipeline.py        orchestrator: keyword → scrape → replies → stats → analyze → DB
  llm.py             client OpenAI-compatible + fallback lokal
  scraper_service.py wrapper library threads
  db.py              schema runs + llm_settings, CRUD, filter/sort/delete
  settings.py        settings LLM di SQLite
  trending.py        leaderboard topik harian (cache per hari WIB)
  wordcloud.py       frekuensi kata dari seluruh raw scrape
  articles.py        penyimpanan artikel
  article_writer.py  prompt + composer artikel berita
templates/index.html single-page UI
threads/             library scraper (MIT, lihat LICENSE)
data/raw/            raw JSON per run (tidak di-commit)
```

## Catatan

- API key disimpan di SQLite lokal (`threads_news.db`) dan **tidak** ikut ke repo.
- Raw hasil scrape disimpan sebagai file `data/raw/<id>.json`; DB hanya menyimpan path.
- Tidak ada autentikasi — ini tool personal, jalankan di jaringan tepercaya atau di
  belakang tunnel dengan akses terbatas.

## Lisensi

MIT — lihat [LICENSE](LICENSE). Library `threads/` berasal dari
[omkarcloud/threads-scraper](https://github.com/omkarcloud/threads-scraper)
(MIT, Copyright (c) 2026 Chetan Jain).
