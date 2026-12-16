"""API FastAPI e servizio del frontend."""

from __future__ import annotations

import logging
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import audio, config, db, gemini, jobs, service, storage_gc, tts

log = logging.getLogger(__name__)

ALLOWED_AUDIO = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".webm", ".wma"}
MAX_UPLOAD_BYTES = 100 * 1024 * 1024


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    jobs.manager.recover()
    # Sweep orfani allo startup: nessun job è attivo (recover li ha chiusi),
    # quindi è il momento sicuro per cancellare ciò che il DB non referenzia.
    try:
        storage_gc.gc_storage()
    except Exception:  # noqa: BLE001 - la GC non deve impedire l'avvio
        log.warning("storage gc iniziale fallita", exc_info=True)
    # carica il modello all'avvio: la prima riga non paga più il caricamento
    if (config.MODEL_DIR / "model.safetensors").exists():
        tts.load_in_background()
    yield


app = FastAPI(title="VoiceCloner", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def fail(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


# --------------------------------------------------------------------------
# Stato
# --------------------------------------------------------------------------


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/status")
def status() -> dict:
    return {
        **config.public_status(),
        "engine": tts.engine_status(),
        "gpu": tts.gpu_info(),
        "prompt_cache_size": tts.prompt_cache_size(),
    }


@app.post("/api/model/load")
def model_load() -> dict:
    tts.load_in_background()
    return tts.engine_status()


class PromptCacheSize(BaseModel):
    size: int = Field(ge=tts.PROMPT_CACHE_MIN, le=tts.PROMPT_CACHE_MAX)


@app.post("/api/engine/prompt-cache-size")
def set_prompt_cache_size(body: PromptCacheSize) -> dict:
    return {"prompt_cache_size": tts.set_prompt_cache_size(body.size)}


@app.post("/api/admin/gc")
def run_gc() -> dict:
    """Pulizia manuale dei file orfani (la stessa sweep dell'avvio)."""
    return storage_gc.gc_storage()


class GeminiKeyUpdate(BaseModel):
    api_key: str = Field(default="", max_length=512)


@app.post("/api/settings/gemini-key")
def set_gemini_key(body: GeminiKeyUpdate) -> dict:
    """Salva la chiave Gemini in config.json (solo backend).

    Stringa vuota = rimuove la chiave. La chiave non viene mai restituita:
    la risposta espone solo se è configurata.
    """
    try:
        config.set_secret("gemini_api_key", body.api_key)
    except Exception as exc:  # noqa: BLE001
        raise fail(exc)
    return {"gemini_ready": config.gemini_key() is not None}


class TokenizerTest(BaseModel):
    voice_id: str | None = None


@app.post("/api/engine/tokenizer/test")
def tokenizer_test(body: TokenizerTest | None = None) -> dict:
    voice = None
    if body and body.voice_id:
        voice = db.row("SELECT * FROM voices WHERE id = ?", (body.voice_id,))
        if not voice:
            raise HTTPException(404, "voce inesistente")
    if not voice:
        voice = db.row(
            "SELECT * FROM voices WHERE master_path IS NOT NULL ORDER BY created_at DESC LIMIT 1"
        )
    if not voice or not voice.get("master_path"):
        raise HTTPException(400, "nessuna voce con master: crea prima un master")
    try:
        return tts.test_tokenizer(
            config.ROOT / voice["master_path"], config.DATA_DIR / "tmp" / "tokenizer-test.wav"
        )
    except Exception as exc:  # noqa: BLE001
        raise fail(exc)


@app.get("/api/engine/tokenizer/test.wav")
def tokenizer_test_audio() -> FileResponse:
    path = config.DATA_DIR / "tmp" / "tokenizer-test.wav"
    if not path.exists():
        raise HTTPException(404, "prova non ancora eseguita")
    return FileResponse(path, media_type="audio/wav")


# --------------------------------------------------------------------------
# Voci
# --------------------------------------------------------------------------


class VoiceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class VoiceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    ref_text: str | None = None
    normalize: bool | None = None


class SegmentToggle(BaseModel):
    enabled: bool


class ReorderPayload(BaseModel):
    ids: list[str]


@app.get("/api/voices")
def list_voices() -> list[dict]:
    return [service.voice_payload(v) for v in db.rows("SELECT * FROM voices ORDER BY created_at")]


@app.post("/api/voices")
def create_voice(body: VoiceCreate) -> dict:
    voice_id = db.new_id()
    stamp = db.now_iso()
    db.execute(
        "INSERT INTO voices (id, name, ref_text, normalize, created_at, updated_at) VALUES (?, ?, '', 1, ?, ?)",
        (voice_id, body.name.strip(), stamp, stamp),
    )
    return service.voice_payload(db.row("SELECT * FROM voices WHERE id = ?", (voice_id,)))


@app.patch("/api/voices/{voice_id}")
def update_voice(voice_id: str, body: VoiceUpdate) -> dict:
    voice = db.row("SELECT * FROM voices WHERE id = ?", (voice_id,))
    if not voice:
        raise HTTPException(404, "voce inesistente")
    ref_text_changed = (
        body.ref_text is not None
        and body.ref_text.strip() != (voice.get("ref_text") or "").strip()
    )
    old_fingerprint = None
    if ref_text_changed and voice.get("master_sha"):
        old_fingerprint = service.voice_fingerprint(voice)

    updates: list[str] = []
    params: list[object] = []
    if body.name is not None:
        updates.append("name = ?")
        params.append(body.name.strip())
    if body.ref_text is not None:
        updates.append("ref_text = ?")
        params.append(body.ref_text.strip())
    if body.normalize is not None:
        updates.append("normalize = ?")
        params.append(1 if body.normalize else 0)

    if updates:
        updates.append("updated_at = ?")
        params.append(db.now_iso())
        params.append(voice_id)
        db.execute(f"UPDATE voices SET {', '.join(updates)} WHERE id = ?", tuple(params))

    refreshed = db.row("SELECT * FROM voices WHERE id = ?", (voice_id,))
    if ref_text_changed and old_fingerprint:
        # La trascrizione cambia il fingerprint: elimina la cache che usa quello vecchio.
        tts.invalidate_voice(old_fingerprint)
    if ref_text_changed:
        service.resync_voice_projects(voice_id, refreshed)
    return service.voice_payload(refreshed)


@app.delete("/api/voices/{voice_id}")
def delete_voice(voice_id: str) -> dict:
    voice = db.row("SELECT * FROM voices WHERE id = ?", (voice_id,))
    if not voice:
        raise HTTPException(404, "voce inesistente")
    if voice.get("master_sha"):
        tts.invalidate_voice(service.voice_fingerprint(voice))
    service.resync_voice_projects(voice_id, None)
    db.execute("UPDATE projects SET voice_id = NULL WHERE voice_id = ?", (voice_id,))
    db.execute("DELETE FROM voice_segments WHERE voice_id = ?", (voice_id,))
    db.execute("DELETE FROM voices WHERE id = ?", (voice_id,))
    shutil.rmtree(service.voice_dir(voice_id), ignore_errors=True)
    return {"ok": True}


@app.post("/api/voices/{voice_id}/segments")
def upload_segments(voice_id: str, files: list[UploadFile] = File(...)) -> dict:
    # def (non async): copia su disco e ffprobe sono bloccanti, meglio nel
    # threadpool FastAPI che sull'event loop.
    voice = db.row("SELECT * FROM voices WHERE id = ?", (voice_id,))
    if not voice:
        raise HTTPException(404, "voce inesistente")

    folder = service.voice_dir(voice_id) / "segments"
    folder.mkdir(parents=True, exist_ok=True)
    position = db.row(
        "SELECT COALESCE(MAX(position), -1) AS max FROM voice_segments WHERE voice_id = ?",
        (voice_id,),
    )["max"]

    added: list[dict] = []
    for upload in files:
        suffix = Path(upload.filename or "audio.wav").suffix.lower()
        if suffix not in ALLOWED_AUDIO:
            raise HTTPException(400, f"formato non supportato: {suffix or 'sconosciuto'}")

        segment_id = db.new_id()
        target = folder / f"{segment_id}{suffix}"
        written = 0
        with target.open("wb") as handle:
            while chunk := upload.file.read(1024 * 1024):
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    handle.close()
                    target.unlink(missing_ok=True)
                    raise HTTPException(413, f"file troppo grande (max {MAX_UPLOAD_BYTES // (1024 * 1024)} MB): {upload.filename}")
                handle.write(chunk)

        try:
            duration = audio.probe_duration(target)
        except Exception:
            target.unlink(missing_ok=True)
            raise HTTPException(400, f"file audio non leggibile: {upload.filename}")

        position += 1
        db.execute(
            "INSERT INTO voice_segments (id, voice_id, path, original_name, position, enabled, duration, created_at) "
            "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
            (
                segment_id,
                voice_id,
                str(target.relative_to(config.ROOT)),
                upload.filename or target.name,
                position,
                duration,
                db.now_iso(),
            ),
        )
        added.append(db.row("SELECT * FROM voice_segments WHERE id = ?", (segment_id,)))

    return {"added": added, "voice": service.voice_payload(db.row("SELECT * FROM voices WHERE id = ?", (voice_id,)))}


@app.delete("/api/voices/{voice_id}/segments/{segment_id}")
def delete_segment(voice_id: str, segment_id: str) -> dict:
    segment = db.row(
        "SELECT * FROM voice_segments WHERE id = ? AND voice_id = ?", (segment_id, voice_id)
    )
    if not segment:
        raise HTTPException(404, "segmento inesistente")
    path = config.ROOT / segment["path"]
    path.unlink(missing_ok=True)
    db.execute("DELETE FROM voice_segments WHERE id = ?", (segment_id,))
    service.remove_segment_work(voice_id, segment_id)
    return {"ok": True}


@app.patch("/api/voices/{voice_id}/segments/{segment_id}")
def toggle_segment(voice_id: str, segment_id: str, body: SegmentToggle) -> dict:
    segment = db.row(
        "SELECT id FROM voice_segments WHERE id = ? AND voice_id = ?", (segment_id, voice_id)
    )
    if not segment:
        raise HTTPException(404, "segmento inesistente")
    db.execute(
        "UPDATE voice_segments SET enabled = ? WHERE id = ? AND voice_id = ?",
        (1 if body.enabled else 0, segment_id, voice_id),
    )
    return {"ok": True}


@app.post("/api/voices/{voice_id}/segments/reorder")
def reorder_segments(voice_id: str, body: ReorderPayload) -> dict:
    if not db.row("SELECT id FROM voices WHERE id = ?", (voice_id,)):
        raise HTTPException(404, "voce inesistente")
    if len(set(body.ids)) != len(body.ids):
        raise HTTPException(400, "segmenti duplicati nel riordino")
    stmt = "UPDATE voice_segments SET position = ? WHERE id = ? AND voice_id = ?"
    with db.connect() as conn:
        for index, segment_id in enumerate(body.ids):
            conn.execute(stmt, (index, segment_id, voice_id))
    return {"ok": True}


@app.post("/api/voices/{voice_id}/master")
def make_master(voice_id: str) -> dict:
    try:
        service.build_master(voice_id)
    except Exception as exc:  # noqa: BLE001
        raise fail(exc)
    return service.voice_payload(db.row("SELECT * FROM voices WHERE id = ?", (voice_id,)))


@app.post("/api/voices/{voice_id}/transcribe")
def transcribe_voice(voice_id: str) -> dict:
    voice = db.row("SELECT * FROM voices WHERE id = ?", (voice_id,))
    if not voice:
        raise HTTPException(404, "voce inesistente")
    if not voice.get("master_path"):
        raise HTTPException(400, "crea prima il master della voce")
    try:
        text = gemini.transcribe(config.ROOT / voice["master_path"])
    except Exception as exc:  # noqa: BLE001
        raise fail(exc)

    # Come in PATCH /voices: il ref_text cambia fingerprint e prompt in cache.
    old_fingerprint = service.voice_fingerprint(voice) if voice.get("master_sha") else None
    db.execute(
        "UPDATE voices SET ref_text = ?, updated_at = ? WHERE id = ?",
        (text, db.now_iso(), voice_id),
    )
    refreshed = db.row("SELECT * FROM voices WHERE id = ?", (voice_id,))
    if old_fingerprint:
        tts.invalidate_voice(old_fingerprint)
    service.resync_voice_projects(voice_id, refreshed)
    return service.voice_payload(refreshed)


@app.get("/api/voices/{voice_id}/master/audio")
def voice_master_audio(voice_id: str) -> FileResponse:
    voice = db.row("SELECT * FROM voices WHERE id = ?", (voice_id,))
    if not voice or not voice.get("master_path"):
        raise HTTPException(404, "master inesistente")
    path = config.ROOT / voice["master_path"]
    if not path.exists():
        raise HTTPException(404, "file master mancante")
    return FileResponse(path, media_type="audio/wav", filename="master.wav")


@app.get("/api/voices/{voice_id}/segments/{segment_id}/audio")
def segment_audio(voice_id: str, segment_id: str) -> FileResponse:
    segment = db.row(
        "SELECT * FROM voice_segments WHERE id = ? AND voice_id = ?", (segment_id, voice_id)
    )
    if not segment:
        raise HTTPException(404, "segmento inesistente")
    path = config.ROOT / segment["path"]
    if not path.exists():
        raise HTTPException(404, "file mancante")
    return FileResponse(path)


# --------------------------------------------------------------------------
# Progetti
# --------------------------------------------------------------------------


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    voice_id: str | None = None


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    voice_id: str | None = None
    language: Literal["it", "en", "es", "fr", "de", "pt", ""] | None = None
    num_step: int | None = Field(default=None, ge=4, le=64)
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
    gap_ms: int | None = Field(default=None, ge=0, le=3000)


class BulkLines(BaseModel):
    text: str


class LineCreate(BaseModel):
    text: str = ""


class LineUpdate(BaseModel):
    text: str


class GenerateRequest(BaseModel):
    mode: Literal["missing", "all", "line"] = "missing"
    line_id: str | None = None


def project_response(project_id: str, job_row: dict | None = None) -> dict:
    project = service.get_project(project_id)
    payload = service.project_payload(project)
    payload["job"] = job_row if job_row is not None else jobs.manager.active_job(project_id)
    payload["last_job"] = db.row(
        "SELECT * FROM jobs WHERE project_id = ? ORDER BY created_at DESC LIMIT 1", (project_id,)
    )
    return payload


@app.get("/api/projects")
def list_projects() -> list[dict]:
    return [
        service.project_counts(project)
        for project in db.rows("SELECT * FROM projects ORDER BY created_at DESC")
    ]


@app.post("/api/projects")
def create_project(body: ProjectCreate) -> dict:
    if body.voice_id and not db.row("SELECT id FROM voices WHERE id = ?", (body.voice_id,)):
        raise HTTPException(400, "voce inesistente")
    project_id = db.new_id()
    stamp = db.now_iso()
    db.execute(
        "INSERT INTO projects (id, name, voice_id, language, num_step, speed, gap_ms, created_at, updated_at) "
        "VALUES (?, ?, ?, 'it', 32, 1.0, 400, ?, ?)",
        (project_id, body.name.strip(), body.voice_id, stamp, stamp),
    )
    return project_response(project_id)


@app.get("/api/projects/{project_id}")
def get_project(project_id: str) -> dict:
    try:
        return project_response(project_id)
    except service.ServiceError as exc:
        raise HTTPException(404, str(exc))


@app.patch("/api/projects/{project_id}")
def update_project(project_id: str, body: ProjectUpdate) -> dict:
    try:
        previous = service.get_project(project_id)
    except service.ServiceError as exc:
        raise HTTPException(404, str(exc))

    # exclude_unset (non exclude_none): voice_id=null deve poter scollegare
    # la voce dal progetto, è un valore esplicito non un campo assente.
    changes = body.model_dump(exclude_unset=True)
    fields: list[str] = []
    params: list[object] = []
    for name, value in changes.items():
        fields.append(f"{name} = ?")
        params.append(value)
    if body.voice_id is not None:
        voice = db.row("SELECT * FROM voices WHERE id = ?", (body.voice_id,))
        if not voice:
            raise HTTPException(400, "voce inesistente")
    if fields:
        fields.append("updated_at = ?")
        params.append(db.now_iso())
        params.append(project_id)
        db.execute(f"UPDATE projects SET {', '.join(fields)} WHERE id = ?", tuple(params))

    output_settings = ("voice_id", "language", "speed", "num_step")
    if any(name in changes and changes[name] != previous.get(name) for name in output_settings):
        project = service.get_project(project_id)
        voice = db.row("SELECT * FROM voices WHERE id = ?", (project.get("voice_id"),))
        for line in db.rows("SELECT * FROM lines WHERE project_id = ? ORDER BY seq", (project_id,)):
            service.resync_line_state(line, project, voice)
    return project_response(project_id)


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str) -> dict:
    try:
        service.get_project(project_id)
    except service.ServiceError as exc:
        raise HTTPException(404, str(exc))
    db.execute("DELETE FROM lines WHERE project_id = ?", (project_id,))
    db.execute("DELETE FROM jobs WHERE project_id = ?", (project_id,))
    db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    shutil.rmtree(service.project_dir(project_id), ignore_errors=True)
    return {"ok": True}


# --------------------------------------------------------------------------
# Righe
# --------------------------------------------------------------------------


@app.post("/api/projects/{project_id}/lines/bulk")
def bulk_lines(project_id: str, body: BulkLines) -> dict:
    try:
        service.get_project(project_id)
        texts = body.text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        service.set_lines(project_id, texts)
    except service.ServiceError as exc:
        raise fail(exc)
    return project_response(project_id)


@app.post("/api/projects/{project_id}/lines")
def add_line(project_id: str, body: LineCreate) -> dict:
    try:
        service.get_project(project_id)
        text = body.text.replace("\r", "").strip()
        next_seq = db.row(
            "SELECT COALESCE(MAX(seq), -1) + 1 AS next FROM lines WHERE project_id = ?",
            (project_id,),
        )["next"]
        db.execute(
            "INSERT INTO lines (id, project_id, seq, text, status, updated_at) VALUES (?, ?, ?, ?, 'idle', ?)",
            (db.new_id(), project_id, next_seq, text, db.now_iso()),
        )
        service.touch_project(project_id)
    except service.ServiceError as exc:
        raise fail(exc)
    return project_response(project_id)


@app.patch("/api/lines/{line_id}")
def update_line(line_id: str, body: LineUpdate) -> dict:
    line = db.row("SELECT * FROM lines WHERE id = ?", (line_id,))
    if not line:
        raise HTTPException(404, "riga inesistente")
    text = body.text.replace("\r", "").strip()
    if not text:
        return delete_line(line_id)
    old_sha = line.get("audio_sha")
    db.execute(
        "UPDATE lines SET text = ?, status = 'idle', error = NULL, audio_sha = NULL, duration = NULL, updated_at = ? "
        "WHERE id = ?",
        (text, db.now_iso(), line_id),
    )
    project = service.get_project(line["project_id"])
    voice = db.row("SELECT * FROM voices WHERE id = ?", (project.get("voice_id"),))
    refreshed = db.row("SELECT * FROM lines WHERE id = ?", (line_id,))
    service.resync_line_state(refreshed, project, voice)
    service.cleanup_orphan(line["project_id"], old_sha)
    return project_response(line["project_id"])


@app.delete("/api/lines/{line_id}")
def delete_line(line_id: str) -> dict:
    line = db.row("SELECT * FROM lines WHERE id = ?", (line_id,))
    if not line:
        raise HTTPException(404, "riga inesistente")
    project_id = line["project_id"]
    old_sha = line.get("audio_sha")
    db.execute("DELETE FROM lines WHERE id = ?", (line_id,))
    service.cleanup_orphan(project_id, old_sha)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id FROM lines WHERE project_id = ? ORDER BY seq", (project_id,)
        ).fetchall()
        for index, item in enumerate(rows):
            conn.execute("UPDATE lines SET seq = ? WHERE id = ?", (index, item["id"]))
    return project_response(project_id)


@app.post("/api/projects/{project_id}/clear")
def clear_project(project_id: str) -> dict:
    try:
        service.get_project(project_id)
    except service.ServiceError as exc:
        raise HTTPException(404, str(exc))
    db.execute("DELETE FROM lines WHERE project_id = ?", (project_id,))
    service.clear_project_audio(project_id)
    return project_response(project_id)


# --------------------------------------------------------------------------
# Generazione
# --------------------------------------------------------------------------


def _missing_line_ids(project_id: str) -> list[str]:
    project = service.get_project(project_id)
    voice = db.row("SELECT * FROM voices WHERE id = ?", (project.get("voice_id"),))
    lines = db.rows("SELECT * FROM lines WHERE project_id = ? ORDER BY seq", (project_id,))
    ids: list[str] = []
    for line in lines:
        if not line["text"].strip():
            continue
        refreshed = service.resync_line_state(line, project, voice)
        sha = refreshed.get("audio_sha")
        if sha and service.line_audio_path(project_id, sha).exists():
            continue
        ids.append(line["id"])
    return ids


@app.post("/api/projects/{project_id}/generate")
def generate(project_id: str, body: GenerateRequest) -> dict:
    try:
        if body.mode == "line" and not body.line_id:
            raise service.ServiceError("riga non valida")
        if body.mode == "line":
            row = db.row("SELECT * FROM lines WHERE id = ? AND project_id = ?", (body.line_id, project_id))
            if not row or not row["text"].strip():
                raise service.ServiceError("riga non valida")
            line_ids = [body.line_id]
        elif body.mode == "all":
            lines = db.rows(
                "SELECT id, text FROM lines WHERE project_id = ? ORDER BY seq", (project_id,)
            )
            line_ids = [line["id"] for line in lines if line["text"].strip()]
        else:
            line_ids = _missing_line_ids(project_id)
        force = body.mode in ("all", "line")
        job = jobs.manager.enqueue(project_id, line_ids, kind=body.mode, force=force)
    except service.ServiceError as exc:
        raise fail(exc)
    except Exception as exc:  # noqa: BLE001
        raise fail(exc)
    return project_response(project_id, job)


@app.post("/api/projects/{project_id}/stop")
def stop_generation(project_id: str) -> dict:
    try:
        jobs.manager.cancel(project_id)
    except service.ServiceError as exc:
        raise fail(exc)
    return project_response(project_id)


@app.get("/api/lines/{line_id}/audio")
def line_audio(line_id: str) -> FileResponse:
    line = db.row("SELECT * FROM lines WHERE id = ?", (line_id,))
    if not line or not line.get("audio_sha"):
        raise HTTPException(404, "audio non disponibile")
    path = service.line_audio_path(line["project_id"], line["audio_sha"])
    if not path.exists():
        raise HTTPException(404, "audio non disponibile")
    return FileResponse(path, media_type="audio/wav")


# --------------------------------------------------------------------------
# Normalizzazione ed export
# --------------------------------------------------------------------------


@app.post("/api/projects/{project_id}/normalize")
def normalize_project(project_id: str) -> dict:
    try:
        project = service.get_project(project_id)
        lines = db.rows("SELECT * FROM lines WHERE project_id = ? ORDER BY seq", (project_id,))
        texts = [line["text"] for line in lines]
        if not any(text.strip() for text in texts):
            raise service.ServiceError("il testo è vuoto")
        normalized = gemini.normalize_lines(texts, project.get("language"))
        service.set_lines(project_id, normalized)
    except service.ServiceError as exc:
        raise fail(exc)
    except Exception as exc:  # noqa: BLE001
        raise fail(exc)
    return project_response(project_id)


@app.post("/api/projects/{project_id}/export")
def export(project_id: str) -> dict:
    try:
        result = service.export_project(project_id)
    except service.ServiceError as exc:
        raise fail(exc)
    except Exception as exc:  # noqa: BLE001
        raise fail(exc)
    return result


@app.get("/api/projects/{project_id}/export/latest")
def export_latest(project_id: str) -> FileResponse:
    folder = service.project_dir(project_id) / "exports"
    files = list(folder.glob("*.mp3")) if folder.exists() else []
    if not files:
        raise HTTPException(404, "nessun export disponibile")
    # Per mtime, non per nome: rinominare il progetto non deve confondere
    # l'ordinamento (il nome file contiene il nome progetto).
    latest = max(files, key=lambda p: p.stat().st_mtime)
    return FileResponse(latest, media_type="audio/mpeg", filename=latest.name)


# --------------------------------------------------------------------------
# Frontend statico (build Vite)
# --------------------------------------------------------------------------

if config.FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIST), html=True), name="frontend")
