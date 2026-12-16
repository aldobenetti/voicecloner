"""Integrazione con Gemini: trascrizione riferimenti e normalizzazione testo."""

from __future__ import annotations

import base64
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from . import audio, config

_client: httpx.Client | None = None


def _http() -> httpx.Client:
    """Client condiviso (thread-safe): niente handshake TLS per chiamata."""
    global _client
    if _client is None:
        _client = httpx.Client(timeout=120.0)
    return _client


class GeminiError(RuntimeError):
    pass


def _endpoint() -> str:
    return (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{config.GEMINI_MODEL}:generateContent"
    )


def _call(parts: list[dict], *, json_mode: bool = False, max_tokens: int = 4096, timeout: float = 120.0) -> str:
    key = config.gemini_key()
    if not key:
        raise GeminiError("gemini_api_key assente in config.json")

    payload: dict = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": max_tokens},
    }
    if json_mode:
        payload["generationConfig"]["responseMimeType"] = "application/json"

    try:
        response = _http().post(
            _endpoint(),
            headers={"x-goog-api-key": key, "content-type": "application/json"},
            content=json.dumps(payload).encode("utf-8"),
            timeout=timeout,
        )
    except httpx.HTTPError as exc:
        raise GeminiError(f"rete: {exc.__class__.__name__}") from exc

    if response.status_code >= 400:
        try:
            detail = response.json().get("error", {}).get("message", "")
        except Exception:
            detail = response.text[:200]
        raise GeminiError(f"HTTP {response.status_code}: {detail}")

    try:
        data = response.json()
        candidates = data.get("candidates") or []
        if not candidates:
            reason = data.get("promptFeedback", {}).get("blockReason", "nessun candidato")
            raise GeminiError(str(reason))
        chunks = candidates[0].get("content", {}).get("parts", [])
        return "".join(part.get("text", "") for part in chunks).strip()
    except GeminiError:
        raise
    except Exception as exc:
        raise GeminiError(f"risposta non valida: {exc.__class__.__name__}") from exc


def transcribe(path: Path) -> str:
    """Trascrive un audio di riferimento. Il file viene prima compattato in MP3 16 kHz."""
    with tempfile.TemporaryDirectory() as tmp:
        compact = Path(tmp) / "ref.mp3"
        audio._run(
            [
                config.ffmpeg_bin(),
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(path),
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "64k",
                str(compact),
            ]
        )
        encoded = base64.b64encode(compact.read_bytes()).decode("ascii")

    prompt = (
        "Trascrivi alla lettera il parlato di questo audio. "
        "Scrivi numeri, date, orari e somme in forma parlata, come vengono pronunciati "
        "(es. 'venticinque euro e cinquanta', 'diciotto e trenta', 'quattordici dicembre'), "
        "senza simboli di valuta e senza cifre. "
        "Rispondi solo con la trascrizione, senza timestamp, senza etichette di parlante, "
        "senza virgolette e senza commenti. Mantieni la lingua originale e la punteggiatura. "
        "Se non c'è parlato, rispondi con una stringa vuota."
    )
    text = _call(
        [
            {"text": prompt},
            {"inline_data": {"mime_type": "audio/mp3", "data": encoded}},
        ],
        max_tokens=2048,
    )
    return text.strip().strip('"')


NORMALIZE_PROMPT = (
    "Sei un preprocessore per un sistema text-to-speech. "
    "Riscrivi ogni riga dell'array JSON mettendo in forma parlata SOLO i numeri, "
    "le date, gli orari, le valute, le percentuali, le unità di misura e le sigle "
    "che verrebbero lette male (es. '25,50 €' -> 'venticinque euro e cinquanta', "
    "'14/12/2026' -> 'quattordici dicembre duemilaventisei', '3°' -> 'terzo'). "
    "Non cambiare nient'altro: stesse parole, stessa lingua, stessa punteggiatura, "
    "stesso numero di righe e stesso ordine. Non aggiungere, togliere o spiegare nulla. "
    "Rispondi esclusivamente con JSON valido nella forma {\"lines\": [\"...\", \"...\"]}."
)


def _normalize_batch(batch: list[str], hint: str) -> list[str]:
    payload = json.dumps(batch, ensure_ascii=False)
    raw = _call(
        [{"text": NORMALIZE_PROMPT + hint + "\n\nRighe:\n" + payload}],
        json_mode=True,
        max_tokens=8192,
    )
    try:
        data = json.loads(raw)
        normalized = data["lines"] if isinstance(data, dict) else data
        if not isinstance(normalized, list) or len(normalized) != len(batch):
            raise ValueError("conteggio righe non coerente")
        return [str(item).strip() if str(item).strip() else original for item, original in zip(normalized, batch)]
    except Exception:
        # fallback: una riga per chiamata, così un batch storto non blocca tutto
        normalized = []
        for line in batch:
            one = _call(
                [
                    {
                        "text": NORMALIZE_PROMPT
                        + hint
                        + "\n\nRighe:\n"
                        + json.dumps([line], ensure_ascii=False)
                    }
                ],
                json_mode=True,
                max_tokens=2048,
            )
            try:
                parsed = json.loads(one)
                value = parsed["lines"][0] if isinstance(parsed, dict) else parsed[0]
                normalized.append(str(value).strip() or line)
            except Exception:
                normalized.append(line)
        return normalized


def normalize_lines(lines: list[str], language: str | None = None, batch_size: int = 20) -> list[str]:
    """Normalizza i numeri nel testo. Restituisce una lista della stessa lunghezza.

    I batch girano in parallelo limitato (4 worker): con centinaia di righe
    la versione sequenziale era dominata dalla latenza di rete.
    """
    if not lines:
        return []

    hint = f" Lingua del testo: {language}." if language else ""
    batches = [lines[start : start + batch_size] for start in range(0, len(lines), batch_size)]
    if len(batches) == 1:
        return _normalize_batch(batches[0], hint)
    with ThreadPoolExecutor(max_workers=4) as pool:
        parts = list(pool.map(lambda batch: _normalize_batch(batch, hint), batches))
    return [line for part in parts for line in part]
