"""Percorsi e configurazione dell'applicazione.

Le chiavi API vivono in ``config.json`` (gitignored) e non devono mai essere
restituite al frontend né scritte nei log.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]

DATA_DIR = ROOT / "data"
PROJECTS_DIR = DATA_DIR / "projects"
VOICES_DIR = DATA_DIR / "voices"
EXPORTS_DIR = DATA_DIR / "exports"

MODELS_DIR = ROOT / "models"
MODEL_DIR = MODELS_DIR / "OmniVoice"

DB_PATH = DATA_DIR / "app.db"
CONFIG_PATH = ROOT / "config.json"
FRONTEND_DIST = ROOT / "frontend" / "dist"

SAMPLE_RATE = 24_000
EXPORT_SAMPLE_RATE = 44_100
EXPORT_BITRATE = "192k"
GEMINI_MODEL = "gemini-flash-lite-latest"

for folder in (DATA_DIR, PROJECTS_DIR, VOICES_DIR, EXPORTS_DIR, MODELS_DIR):
    folder.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def app_config() -> dict:
    """Legge config.json una sola volta. Non loggare mai il risultato."""
    if not CONFIG_PATH.exists():
        return {}
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        log.warning("config.json non valido o illeggibile: configurazione ignorata")
        return {}
    return raw if isinstance(raw, dict) else {}


def secret(name: str) -> str | None:
    value = app_config().get(name)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def set_secret(name: str, value: str) -> bool:
    """Scrive (o rimuove con stringa vuota) una chiave in config.json.

    Scrittura atomica (file temporaneo + replace), cache invalidata.
    Il valore non viene mai loggato né restituito al frontend.
    """
    data: dict = {}
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
        except Exception:
            data = {}
    cleaned = value.strip()
    if cleaned:
        data[name] = cleaned
    else:
        data.pop(name, None)
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(CONFIG_PATH)
    app_config.cache_clear()
    ffmpeg_bin.cache_clear()
    ffprobe_bin.cache_clear()
    return bool(cleaned)


def gemini_key() -> str | None:
    return secret("gemini_api_key")


def hf_token() -> str | None:
    return secret("HF_TOKEN")


@lru_cache(maxsize=1)
def ffmpeg_bin() -> str:
    configured = app_config().get("ffmpeg_path")
    if isinstance(configured, str) and Path(configured).exists():
        return configured
    found = shutil.which("ffmpeg")
    if found:
        return found
    fallback = Path(r"D:\ffmpeg\bin\ffmpeg.exe")
    if fallback.exists():
        return str(fallback)
    return "ffmpeg"


@lru_cache(maxsize=1)
def ffprobe_bin() -> str:
    ffmpeg = Path(ffmpeg_bin())
    candidate = ffmpeg.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
    if candidate.exists():
        return str(candidate)
    found = shutil.which("ffprobe")
    return found or "ffprobe"


def public_status() -> dict:
    """Informazioni esponibili al frontend: nessun segreto."""
    return {
        "model_dir": str(MODEL_DIR),
        "model_present": (MODEL_DIR / "model.safetensors").exists(),
        "gemini_ready": gemini_key() is not None,
        "ffmpeg": ffmpeg_bin(),
        "sample_rate": SAMPLE_RATE,
        "export_sample_rate": EXPORT_SAMPLE_RATE,
        "export_bitrate": EXPORT_BITRATE,
        "gemini_model": GEMINI_MODEL,
    }
