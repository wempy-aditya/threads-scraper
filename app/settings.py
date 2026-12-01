"""LLM settings: persisted in SQLite (llm_settings table), editable via UI.

No hardcoded keys. If not set, pipeline falls back to a local keyword
heuristic (strip stopwords) so the app still works offline/demo.
"""
import json
import os

from . import db

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE, "threads_news.db")


def _load() -> dict:
    try:
        return db.load_settings(DB_PATH)
    except Exception:
        return {"api_url": "", "api_key": "", "model": "", "temperature": 0.3}


def masked() -> dict:
    s = _load()
    key = s.get("api_key") or ""
    return {
        "api_url": s.get("api_url") or "",
        "model": s.get("model") or "",
        "temperature": s.get("temperature") if s.get("temperature") is not None else 0.3,
        "api_key_set": bool(key),
        "api_key_hint": (key[:4] + "••••" + key[-2:]) if len(key) >= 6 else ("••••" if key else ""),
    }


def save(data: dict):
    # never overwrite a stored key with empty string unless explicitly cleared
    current = _load()
    new = dict(current)
    if "api_url" in data:
        new["api_url"] = data["api_url"]
    if "model" in data:
        new["model"] = data["model"]
    if "temperature" in data:
        try:
            new["temperature"] = float(data["temperature"])
        except Exception:
            pass
    if "api_key" in data and data["api_key"]:
        new["api_key"] = data["api_key"]
    db.save_settings(DB_PATH, new)
