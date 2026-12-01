"""Word-frequency extraction for the word cloud.

Runs on the full raw scrape (`data/raw/<id>.json`), not just the 10 top posts
shown in the UI, so the cloud reflects the whole conversation.
"""
import json
import os
import re
from collections import Counter

STOP_ID = set(
    """yang di dan atau apa bagaimana kenapa kapan dimana mana hari ini tadi kemarin
    sedang lagi terjadi seputar tentang soal dengan untuk dari ke pada adalah sebutkan
    tampilkan cari tolong minta info informasi beritanya kabar terbaru pagi malam siang
    sore saya kamu dia mereka kita anda ini itu tersebut telah sudah akan bisa dapat
    harus lebih sangat hanya juga karena agar supaya jika kalau tetapi tapi namun oleh
    dalam antara melalui kepada menjadi merupakan belum tidak bahkan masih terus cukup
    saja para bagi terhadap sebagai secara seperti misalnya yaitu maka sehingga setelah
    sebelum saat ketika sejak hingga sampai semua setiap banyak sedikit beberapa ada
    tidaknya ialah pun lah kah nya ku mu dll dsb ybs tsb serta kata katanya muncul memuat
    menyebut menyatakan mengaku menurut bilang ujar jelas terkait beragam berbagai
    sejumlah puluhan ratusan ribuan juta triliun miliar persen orang tahun bulan minggu
    hari jam waktu kini sekarang nanti lalu kemarin besok awal akhir tengah atas bawah
    luar depan belakang sendiri sama lain berbeda sesuai tanpa sementara selama langsung
    kembali pernah baru lama cepat lambat besar kecil tinggi rendah kurang utama tepat
    tetap fokus cara buat bikin nggak gak enggak boleh mungkin pasti justru malah cuma
    sekedar sekadar begini begitu gini gitu demikian berikut sedangkan padahal melainkan
    meskipun walaupun bahwa bukan halaman tautan link sumber akun post postingan thread
    threads komentar reply replies like likes repost reposts share konten caption video
    foto gambar user username author penulis netizen warganet viral trending fyp berita
    news update bernada berengagement dominan negatif positif tertinggi terendah klaim
    data angka resmi input sebelumnya mayoritas minoritas publik politik politiknya isu
    kasus satunya salah satu secara nya tuh sih dong deh yah kok lah kah pun jgn tpi tlg
    dlm negri gak udah aja juga kalo kalau biar sama semua bisa jadi ada yang""".split()
)

STOP_EN = set(
    """the a an and or to of is are was were in on at for with this that it as by from
    be have has had will would can could should may might must shall there their they
    them then than what when where which who how why not no yes if but so because about
    into over under more most some any all each other such only own same very just also
    even still his her its our your my me we you he she do does did done been being
    dont doesn't didn't can't won't isn't aren't im ive thats what's""".split()
)

URL_RE = re.compile(
    r"(https?://\S+|www\.\S+|\b[\w.-]+\.(?:com|id|net|org|co|io|ly|me|tv|app|link|gl|be|xyz|info|site|online)\b\S*)",
    re.I,
)
MENTION_RE = re.compile(r"@[\w.]+")
MD_RE = re.compile(r"[*_`~>|\[\](){}]+")
EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE00-\uFE0F\U0001F1E6-\U0001F1FF\u2b00-\u2bff]"
)
WORD_RE = re.compile(r"[a-z][a-z'-]{2,}")


def clean(text: str) -> str:
    s = str(text or "")
    s = URL_RE.sub(" ", s)
    s = MENTION_RE.sub(" ", s)
    s = MD_RE.sub(" ", s)
    s = s.replace("#", " ")
    s = EMOJI_RE.sub(" ", s)
    s = re.sub(r"(.)\1{2,}", r"\1\1", s)  # wkwkwk -> wkwk
    return s.lower()


def tokens(text: str) -> list[str]:
    out = []
    for w in WORD_RE.findall(clean(text)):
        w = w.strip("-'")
        if len(w) < 3:
            continue
        if w in STOP_ID or w in STOP_EN:
            continue
        if len(set(w)) == 1:                 # aaa
            continue
        if len(w) >= 4 and w[:2] * (len(w) // 2) == w[: (len(w) // 2) * 2]:  # ababab
            continue
        out.append(w)
    return out


def _iter_posts(raw: dict):
    """Yield every post dict from a raw scrape payload (all keywords, top+recent)."""
    data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
    queries = data.get("queries") if isinstance(data, dict) else None
    sources = list(queries.values()) if isinstance(queries, dict) else [data]
    for src in sources:
        if not isinstance(src, dict):
            continue
        for key in ("top", "recent"):
            for t in (src.get(key) or {}).get("threads", []) or []:
                for p in t.get("posts", []) or []:
                    if isinstance(p, dict):
                        yield p
    # replies carry the conversation too
    for rep in (raw.get("replies") or {}).values():
        if not isinstance(rep, dict):
            continue
        for t in rep.get("threads", []) or []:
            for p in t.get("posts", []) or []:
                if isinstance(p, dict):
                    yield p


def compute(raw_file: str, limit: int = 70, min_count: int = 2) -> list[list]:
    if not raw_file or not os.path.isfile(raw_file):
        return []
    try:
        with open(raw_file, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []

    counts: Counter[str] = Counter()
    seen: set[str] = set()
    for p in _iter_posts(raw):
        pid = p.get("id")
        if pid and pid in seen:
            continue
        if pid:
            seen.add(pid)
        text = p.get("text") or ""
        author = (p.get("author") or {}).get("username") or ""
        counts.update(tokens(text))
        if author:  # handle handles separately so they don't inflate word counts
            pass

    if not counts:
        return []

    # require repetition when there is enough data, else fall back to raw counts
    repeated = [(w, c) for w, c in counts.items() if c >= min_count]
    items = repeated if len(repeated) >= 25 else list(counts.items())
    items.sort(key=lambda x: (-x[1], x[0]))
    return [[w, c] for w, c in items[:limit]]
