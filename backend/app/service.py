"""Logica applicativa condivisa da API e coda di generazione."""

from __future__ import annotations

import hashlib
import shutil
import time
from pathlib import Path

from . import audio, config, db, tts


class ServiceError(RuntimeError):
    pass


# --------------------------------------------------------------------------
# Voci
# --------------------------------------------------------------------------


def voice_dir(voice_id: str) -> Path:
    return config.VOICES_DIR / voice_id


def master_path(voice_id: str) -> Path:
    return voice_dir(voice_id) / "master.wav"


def voice_fingerprint(voice: dict) -> str:
    if not voice.get("master_sha"):
        raise ServiceError("la voce non ha un master: crealo prima di generare")
    seed = f"{voice['master_sha']}|{voice.get('ref_text') or ''}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def voice_payload(voice: dict) -> dict:
    segments = db.rows(
        "SELECT * FROM voice_segments WHERE voice_id = ? ORDER BY position, created_at",
        (voice["id"],),
    )
    return {
        **voice,
        "segments": segments,
        "has_master": bool(voice.get("master_sha")),
        "ready": bool(voice.get("master_sha") and (voice.get("ref_text") or "").strip()),
    }


def build_master(voice_id: str) -> dict:
    voice = db.row("SELECT * FROM voices WHERE id = ?", (voice_id,))
    if not voice:
        raise ServiceError("voce inesistente")

    segments = db.rows(
        "SELECT * FROM voice_segments WHERE voice_id = ? AND enabled = 1 ORDER BY position, created_at",
        (voice_id,),
    )
    if not segments:
        raise ServiceError("nessun segmento attivo: aggiungi almeno un audio di riferimento")

    workdir = voice_dir(voice_id) / "work"
    workdir.mkdir(parents=True, exist_ok=True)
    normalize = bool(voice.get("normalize", 1))

    parts: list[Path] = []
    variant = "norm" if normalize else "raw"
    for segment in segments:
        source = config.ROOT / segment["path"]
        if not source.exists():
            raise ServiceError(
                f"file del segmento mancante: {segment.get('original_name') or segment['id']}"
            )
        # Riusa la conversione precedente se sorgente e variante (normalize)
        # sono invariati: il nome file codifica la variante, il confronto
        # mtime rileva modifiche alla sorgente.
        converted = workdir / f"{segment['id']}-{variant}.wav"
        if not converted.exists() or converted.stat().st_mtime < source.stat().st_mtime:
            audio.to_24k_mono_wav(source, converted, normalize=normalize)
        parts.append(converted)

    if not parts:
        raise ServiceError("i file dei segmenti non esistono più")

    target = master_path(voice_id)
    duration = audio.concat_wavs(parts, target)
    hasher = hashlib.sha256()
    with target.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(block)
    digest = hasher.hexdigest()

    db.execute(
        "UPDATE voices SET master_path = ?, master_sha = ?, master_duration = ?, updated_at = ? WHERE id = ?",
        (str(target.relative_to(config.ROOT)), digest, duration, db.now_iso(), voice_id),
    )
    tts.clear_prompts()
    refreshed = db.row("SELECT * FROM voices WHERE id = ?", (voice_id,))
    _prune_voice_work(voice_id, refreshed)
    resync_voice_projects(voice_id, refreshed)
    return refreshed


def _prune_voice_work(voice_id: str, voice: dict) -> None:
    """Rimuove le conversioni di segmenti eliminati o della variante
    normalize precedente: restano solo quelle dei segmenti tuttora in DB."""
    workdir = voice_dir(voice_id) / "work"
    if not workdir.exists():
        return
    variant = "norm" if voice.get("normalize", 1) else "raw"
    allowed = {
        f"{row['id']}-{variant}.wav"
        for row in db.rows("SELECT id FROM voice_segments WHERE voice_id = ?", (voice_id,))
    }
    for path in workdir.iterdir():
        if path.is_file() and path.name not in allowed:
            path.unlink(missing_ok=True)


def remove_segment_work(voice_id: str, segment_id: str) -> None:
    """Cancella le conversioni 24 kHz di un segmento eliminato."""
    workdir = voice_dir(voice_id) / "work"
    if not workdir.exists():
        return
    candidates = [workdir / f"{segment_id}.wav", *workdir.glob(f"{segment_id}-*.wav")]
    for path in candidates:
        path.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Progetti e righe
# --------------------------------------------------------------------------


def project_dir(project_id: str) -> Path:
    return config.PROJECTS_DIR / project_id


def line_cache_dir(project_id: str) -> Path:
    return project_dir(project_id) / "cache"


def line_audio_sha(
    text: str,
    fingerprint: str,
    language: str | None,
    speed: float,
    num_step: int = 32,
) -> str:
    # Keep the existing default-step cache keys compatible. Non-default step
    # counts alter the audio and therefore need their own cache entry.
    steps = max(4, int(num_step or 32))
    seed = f"v1|{fingerprint}|{language or 'none'}|{speed:.3f}|{text}"
    if steps != 32:
        seed += f"|steps={steps}"
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()


def line_audio_path(project_id: str, sha: str) -> Path:
    return line_cache_dir(project_id) / f"{sha}.wav"


def _cached_shas(project_id: str) -> set[str]:
    """Sha dei WAV presenti nella cache del progetto: una sola scansione
    directory invece di un exists() per riga."""
    cache = line_cache_dir(project_id)
    if not cache.exists():
        return set()
    return {p.stem for p in cache.iterdir() if p.suffix == ".wav" and p.is_file()}


def line_payload(line: dict, project_id: str, existing_shas: set[str] | None = None) -> dict:
    sha = line.get("audio_sha")
    if existing_shas is not None:
        valid = bool(sha and sha in existing_shas)
    else:
        valid = bool(sha and line_audio_path(project_id, sha).exists())
    return {
        "id": line["id"],
        "seq": line["seq"],
        "text": line["text"],
        "status": "valid" if valid else (line.get("status") or "idle"),
        "error": line.get("error"),
        "duration": line.get("duration"),
        "prompt_seconds": line.get("prompt_seconds"),
        "prompt_cache_hit": bool(line.get("prompt_cache_hit")) if line.get("prompt_cache_hit") is not None else None,
        "infer_seconds": line.get("infer_seconds"),
        "decode_seconds": line.get("decode_seconds"),
        "gen_seconds": line.get("gen_seconds"),
        "valid": valid,
    }


def project_payload(project: dict) -> dict:
    lines = db.rows("SELECT * FROM lines WHERE project_id = ? ORDER BY seq", (project["id"],))
    existing = _cached_shas(project["id"])
    payload_lines = [line_payload(line, project["id"], existing) for line in lines]
    return {
        **project,
        "lines": payload_lines,
        "valid_count": sum(1 for line in payload_lines if line["valid"]),
        "total_count": len(payload_lines),
    }


def project_counts(project: dict) -> dict:
    """Conteggi leggeri per la lista dei progetti."""
    total = db.row(
        "SELECT COUNT(*) AS n FROM lines WHERE project_id = ?", (project["id"],)
    )["n"]
    existing = _cached_shas(project["id"])
    valid = sum(
        1
        for line in db.rows(
            "SELECT audio_sha FROM lines WHERE project_id = ? AND audio_sha IS NOT NULL",
            (project["id"],),
        )
        if line["audio_sha"] in existing
    )
    return {**project, "total_count": total, "valid_count": valid}


def get_project(project_id: str) -> dict:
    project = db.row("SELECT * FROM projects WHERE id = ?", (project_id,))
    if not project:
        raise ServiceError("progetto inesistente")
    return project


def get_voice_or_error(voice_id: str | None) -> dict:
    if not voice_id:
        raise ServiceError("nessuna voce attiva: scegline una nel progetto")
    voice = db.row("SELECT * FROM voices WHERE id = ?", (voice_id,))
    if not voice:
        raise ServiceError("la voce attiva non esiste più")
    if not voice.get("master_sha"):
        raise ServiceError("la voce attiva non ha un master")
    if not (voice.get("ref_text") or "").strip():
        raise ServiceError("la voce attiva non ha il testo di riferimento")
    return voice


_CLEARED_LINE_STATE = {
    "status": "idle",
    "error": None,
    "audio_sha": None,
    "duration": None,
    "prompt_seconds": None,
    "prompt_cache_hit": None,
    "infer_seconds": None,
    "decode_seconds": None,
    "gen_seconds": None,
}


def _apply_line_state(line: dict, project_id: str, desired: dict) -> dict:
    """Scrive lo stato riga solo se è cambiato rispetto al DB (niente UPDATE
    a vuoto durante poll/resync di massa) e ripulisce il WAV orfano se lo sha
    precedente non è più referenziato."""
    if all(line.get(key) == value for key, value in desired.items()):
        return line
    old_sha = line.get("audio_sha")
    columns = ", ".join(f"{key} = ?" for key in desired)
    db.execute(
        f"UPDATE lines SET {columns} WHERE id = ?",
        (*desired.values(), line["id"]),
    )
    new_sha = desired.get("audio_sha")
    if old_sha and old_sha != new_sha:
        cleanup_orphan(project_id, old_sha)
    return db.row("SELECT * FROM lines WHERE id = ?", (line["id"],)) or {**line, **desired}


def resync_line_state(line: dict, project: dict, voice: dict | None) -> dict:
    """Ricalcola lo stato di una riga in base al file in cache."""
    if (
        not line["text"].strip()
        or voice is None
        or not voice.get("master_sha")
        or not (voice.get("ref_text") or "").strip()
    ):
        return _apply_line_state(line, project["id"], dict(_CLEARED_LINE_STATE))

    fingerprint = voice_fingerprint(voice)
    sha = line_audio_sha(
        line["text"], fingerprint, project.get("language"),
        float(project.get("speed") or 1.0), int(project.get("num_step") or 32),
    )
    target = line_audio_path(project["id"], sha)
    if target.exists():
        # se il file è lo stesso di prima conserviamo durata e tempi di generazione
        if line.get("audio_sha") == sha and line.get("duration"):
            duration = line["duration"]
            metrics = {
                "prompt_seconds": line.get("prompt_seconds"),
                "prompt_cache_hit": line.get("prompt_cache_hit"),
                "infer_seconds": line.get("infer_seconds"),
                "decode_seconds": line.get("decode_seconds"),
                "gen_seconds": line.get("gen_seconds"),
            }
        else:
            duration = audio.wave_duration(target)
            metrics = {
                "prompt_seconds": None,
                "prompt_cache_hit": None,
                "infer_seconds": None,
                "decode_seconds": None,
                "gen_seconds": None,
            }
        desired = {
            "status": "valid",
            "error": None,
            "audio_sha": sha,
            "duration": duration,
            **metrics,
        }
    else:
        desired = {**_CLEARED_LINE_STATE, "audio_sha": sha}
    return _apply_line_state(line, project["id"], desired)


def resync_voice_projects(voice_id: str, voice: dict | None) -> None:
    """Refresh cached line keys wherever this voice is used."""
    projects = db.rows("SELECT * FROM projects WHERE voice_id = ?", (voice_id,))
    for project in projects:
        for line in db.rows(
            "SELECT * FROM lines WHERE project_id = ? ORDER BY seq", (project["id"],)
        ):
            resync_line_state(line, project, voice)


def set_lines(project_id: str, texts: list[str]) -> list[dict]:
    """Sostituisce le righe del progetto mantenendo gli id quando il testo combacia."""
    existing = db.rows("SELECT * FROM lines WHERE project_id = ? ORDER BY seq", (project_id,))
    cleaned = [text.replace("\r", "").strip() for text in texts]
    cleaned = [text for text in cleaned if text]  # le righe vuote vengono ignorate
    project = get_project(project_id)
    voice = db.row("SELECT * FROM voices WHERE id = ?", (project.get("voice_id"),))

    keep: list[dict] = []
    pool = list(existing)
    for index, text in enumerate(cleaned):
        match = next((row for row in pool if row["text"] == text), None)
        if match:
            pool.remove(match)
            keep.append(
                {
                    "id": match["id"],
                    "text": text,
                    "audio_sha": match.get("audio_sha"),
                    "duration": match.get("duration"),
                    "prompt_seconds": match.get("prompt_seconds"),
                    "prompt_cache_hit": match.get("prompt_cache_hit"),
                    "infer_seconds": match.get("infer_seconds"),
                    "decode_seconds": match.get("decode_seconds"),
                    "gen_seconds": match.get("gen_seconds"),
                }
            )
        else:
            keep.append({"id": db.new_id(), "text": text})

    with db.connect() as conn:
        conn.execute("DELETE FROM lines WHERE project_id = ?", (project_id,))
        for index, item in enumerate(keep):
            conn.execute(
                "INSERT INTO lines (id, project_id, seq, text, status, audio_sha, duration, "
                "prompt_seconds, prompt_cache_hit, infer_seconds, decode_seconds, gen_seconds, updated_at) "
                "VALUES (?, ?, ?, ?, 'idle', ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    item["id"],
                    project_id,
                    index,
                    item["text"],
                    item.get("audio_sha"),
                    item.get("duration"),
                    item.get("prompt_seconds"),
                    item.get("prompt_cache_hit"),
                    item.get("infer_seconds"),
                    item.get("decode_seconds"),
                    item.get("gen_seconds"),
                    db.now_iso(),
                ),
            )
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (db.now_iso(), project_id))

    lines = db.rows("SELECT * FROM lines WHERE project_id = ? ORDER BY seq", (project_id,))
    for line in lines:
        resync_line_state(line, project, voice)
    # I testi sostituiti (incolla bulk, normalizzazione) possono aver
    # orfanato i WAV degli sha precedenti: rimuovi quelli non più usati.
    for sha in {row.get("audio_sha") for row in existing if row.get("audio_sha")}:
        cleanup_orphan(project_id, sha)
    return db.rows("SELECT * FROM lines WHERE project_id = ? ORDER BY seq", (project_id,))


def touch_project(project_id: str) -> None:
    db.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (db.now_iso(), project_id))


def clear_project_audio(project_id: str) -> None:
    cache = line_cache_dir(project_id)
    if cache.exists():
        shutil.rmtree(cache, ignore_errors=True)
    exports = project_dir(project_id) / "exports"
    if exports.exists():
        shutil.rmtree(exports, ignore_errors=True)


# --------------------------------------------------------------------------
# Generazione ed export
# --------------------------------------------------------------------------


def cleanup_orphan(project_id: str, sha: str | None) -> None:
    """Elimina un WAV di cache se nessun'altra riga lo usa più."""
    if not sha:
        return
    used = db.row(
        "SELECT COUNT(*) AS n FROM lines WHERE project_id = ? AND audio_sha = ?",
        (project_id, sha),
    )["n"]
    if not used:
        line_audio_path(project_id, sha).unlink(missing_ok=True)


def generate_one(line: dict, project: dict, voice: dict, force: bool = False) -> dict:
    text = (line.get("text") or "").strip()
    if not text:
        raise ServiceError("riga vuota")

    fingerprint = voice_fingerprint(voice)
    sha = line_audio_sha(
        text, fingerprint, project.get("language"),
        float(project.get("speed") or 1.0), int(project.get("num_step") or 32),
    )
    target = line_audio_path(project["id"], sha)

    db.execute(
        "UPDATE lines SET audio_sha = ?, status = 'running', error = NULL WHERE id = ?",
        (sha, line["id"]),
    )

    if target.exists() and not force:
        metrics = {
            "duration": audio.wave_duration(target),
            "prompt_seconds": line.get("prompt_seconds"),
            "prompt_cache_hit": line.get("prompt_cache_hit"),
            "infer_seconds": line.get("infer_seconds"),
            "decode_seconds": line.get("decode_seconds"),
            "generation_seconds": line.get("gen_seconds"),
        }
    else:
        tmp = target.with_suffix(".part.wav")
        try:
            metrics = tts.generate_line(
                text=text,
                master_path=config.ROOT / voice["master_path"],
                ref_text=voice["ref_text"],
                fingerprint=fingerprint,
                out_path=tmp,
                language=project.get("language"),
                num_step=int(project.get("num_step") or 32),
                speed=float(project.get("speed") or 1.0),
            )
            tmp.replace(target)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        if metrics["reference_prompt_seconds"] and not metrics["reference_prompt_cache_hit"]:
            db.execute(
                "UPDATE voices SET prompt_seconds = ?, updated_at = ? WHERE id = ?",
                (metrics["reference_prompt_seconds"], db.now_iso(), voice["id"]),
            )

    db.execute(
        "UPDATE lines SET status = 'valid', duration = ?, prompt_seconds = ?, prompt_cache_hit = ?, "
        "infer_seconds = ?, decode_seconds = ?, gen_seconds = ?, error = NULL, updated_at = ? WHERE id = ?",
        (
            metrics["duration"], metrics.get("prompt_seconds"), metrics.get("prompt_cache_hit"), metrics.get("infer_seconds"),
            metrics.get("decode_seconds"), metrics.get("generation_seconds"), db.now_iso(), line["id"],
        ),
    )
    return db.row("SELECT * FROM lines WHERE id = ?", (line["id"],))


def mark_line_error(line_id: str, message: str) -> None:
    db.execute(
        "UPDATE lines SET status = 'error', error = ?, updated_at = ? WHERE id = ?",
        (message[:500], db.now_iso(), line_id),
    )


def _prune_exports(exports: Path, keep: int = 5) -> None:
    """Tiene solo gli ultimi `keep` MP3 (per mtime): gli export non si accumulano."""
    files = sorted(exports.glob("*.mp3"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        old.unlink(missing_ok=True)


def export_project(project_id: str) -> dict:
    project = get_project(project_id)
    lines = db.rows("SELECT * FROM lines WHERE project_id = ? ORDER BY seq", (project_id,))
    voice = db.row("SELECT * FROM voices WHERE id = ?", (project.get("voice_id"),))
    if voice and voice.get("master_sha") and (voice.get("ref_text") or "").strip():
        for line in lines:
            resync_line_state(line, project, voice)
        lines = db.rows("SELECT * FROM lines WHERE project_id = ? ORDER BY seq", (project_id,))

    paths: list[Path] = []
    for line in lines:
        sha = line.get("audio_sha")
        if not sha or not line["text"].strip():
            continue
        candidate = line_audio_path(project_id, sha)
        if candidate.exists():
            paths.append(candidate)

    if not paths:
        raise ServiceError("nessuna riga valida da esportare")

    exports = project_dir(project_id) / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    # Precisione al millisecondo: due export nello stesso secondo non collidono.
    stamp = db.now_iso().replace(":", "-") + f"-{time.time_ns() % 1000:03d}"
    merged = exports / f"merged-{stamp}.wav"
    mp3 = exports / f"{audio.safe_filename(project['name'], 'export')}-{stamp}.mp3"

    try:
        audio.merge_with_gap(paths, int(project.get("gap_ms") or 0), merged)
        duration = audio.encode_mp3(merged, mp3)
    finally:
        merged.unlink(missing_ok=True)
    _prune_exports(exports)

    return {
        "path": str(mp3.relative_to(config.ROOT)),
        "name": mp3.name,
        "duration": duration,
        "lines": len(paths),
        "size": mp3.stat().st_size,
    }
