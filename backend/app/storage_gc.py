"""Garbage collection dei file orfani sotto data/.

Principio: il DB è la sola fonte di verità sui riferimenti. Si cancella solo
ciò che nessuna tabella referenzia:

- ``*.part.wav`` (scritture interrotte: crash a metà generazione/conversione)
- directory voci/progetti non presenti nelle tabelle ``voices``/``projects``
- conversioni di lavoro (``voices/<id>/work``) di segmenti inesistenti o
  della variante ``normalize`` non più corrente
- file sorgente dei segmenti non registrati in ``voice_segments``
- WAV nella cache righe il cui sha non è più in ``lines.audio_sha``
- ``merged-*.wav`` temporanei degli export e MP3 oltre gli ultimi 5
- file in ``data/tmp`` più vecchi di 7 giorni (scratch di script/test)

Guardia di sicurezza: se entrambe le tabelle ``voices`` e ``projects`` sono
vuote (es. DB appena ricreato), la sweep delle directory viene saltata del
tutto per non cancellare dati reali puntando a un DB vuoto.
"""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

from . import config, db

log = logging.getLogger(__name__)

KEEP_EXPORTS = 5
TMP_MAX_AGE_SECONDS = 7 * 24 * 3600


def _dir_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


class _Collector:
    def __init__(self, dry_run: bool):
        self.dry_run = dry_run
        self.deleted_files = 0
        self.freed_bytes = 0
        self.by_category: dict[str, int] = {}
        self._seen: set[Path] = set()

    def _count(self, category: str, nbytes: int, files: int = 1) -> None:
        self.deleted_files += files
        self.freed_bytes += nbytes
        self.by_category[category] = self.by_category.get(category, 0) + files

    def file(self, path: Path, category: str) -> None:
        if path in self._seen:  # es. .part già contato in dry-run
            return
        self._seen.add(path)
        try:
            size = path.stat().st_size
        except OSError:
            return
        self._count(category, size)
        if not self.dry_run:
            path.unlink(missing_ok=True)

    def tree(self, path: Path, category: str) -> None:
        self._count(category, _dir_bytes(path), files=1)
        if not self.dry_run:
            shutil.rmtree(path, ignore_errors=True)


def gc_storage(dry_run: bool = False) -> dict:
    collector = _Collector(dry_run)
    data = config.DATA_DIR

    # 1. Scritture interrotte ovunque sotto data/.
    if data.exists():
        partials = set(data.rglob("*.part.wav")) | set(data.rglob("*.part.mp3"))
        for path in sorted(partials):
            if path.is_file():
                collector.file(path, "partial")

    voices = {row["id"]: row for row in db.rows("SELECT * FROM voices")}
    projects = {row["id"]: row for row in db.rows("SELECT * FROM projects")}
    skip_trees = not voices and not projects

    # 2. Voci: directory ignote, conversioni e sorgenti non referenziate.
    segments_by_voice: dict[str, list[dict]] = {}
    for segment in db.rows("SELECT * FROM voice_segments"):
        segments_by_voice.setdefault(segment["voice_id"], []).append(segment)

    if config.VOICES_DIR.exists():
        for entry in sorted(config.VOICES_DIR.iterdir()):
            if not entry.is_dir():
                continue
            voice = voices.get(entry.name)
            if voice is None:
                if not skip_trees:
                    collector.tree(entry, "voice_dirs")
                continue
            segments = segments_by_voice.get(entry.name, [])
            variant = "norm" if voice.get("normalize", 1) else "raw"
            allowed_work = {f"{s['id']}-{variant}.wav" for s in segments}
            workdir = entry / "work"
            if workdir.exists():
                for path in sorted(workdir.iterdir()):
                    if path.is_file() and path.name not in allowed_work:
                        collector.file(path, "voice_work")
            allowed_sources = {Path(s["path"]).name for s in segments if s.get("path")}
            segdir = entry / "segments"
            if segdir.exists():
                for path in sorted(segdir.iterdir()):
                    if path.is_file() and path.name not in allowed_sources:
                        collector.file(path, "voice_sources")
            if not voice.get("master_path"):
                master = entry / "master.wav"
                if master.exists():
                    collector.file(master, "stale_master")

    # 3. Progetti: directory ignote, cache righe non referenziata, export vecchi.
    shas_by_project: dict[str, set[str]] = {}
    for row in db.rows("SELECT project_id, audio_sha FROM lines WHERE audio_sha IS NOT NULL"):
        shas_by_project.setdefault(row["project_id"], set()).add(row["audio_sha"])

    if config.PROJECTS_DIR.exists():
        for entry in sorted(config.PROJECTS_DIR.iterdir()):
            if not entry.is_dir():
                continue
            if entry.name not in projects:
                if not skip_trees:
                    collector.tree(entry, "project_dirs")
                continue
            allowed = shas_by_project.get(entry.name, set())
            cache = entry / "cache"
            if cache.exists():
                for path in sorted(cache.iterdir()):
                    if path.is_file() and path.suffix == ".wav" and path.stem not in allowed:
                        collector.file(path, "line_cache")
            exports = entry / "exports"
            if exports.exists():
                for path in sorted(exports.glob("merged-*.wav")):
                    collector.file(path, "export_temp")
                mp3s = sorted(
                    exports.glob("*.mp3"), key=lambda p: p.stat().st_mtime, reverse=True
                )
                for path in mp3s[KEEP_EXPORTS:]:
                    collector.file(path, "export_old")

    # 4. Scratch in data/tmp più vecchio di 7 giorni.
    tmp = data / "tmp"
    if tmp.exists():
        cutoff = time.time() - TMP_MAX_AGE_SECONDS
        for path in sorted(tmp.rglob("*")):
            if path.is_file() and path.stat().st_mtime < cutoff:
                collector.file(path, "tmp_old")

    report = {
        "dry_run": dry_run,
        "deleted_files": collector.deleted_files,
        "freed_bytes": collector.freed_bytes,
        "by_category": collector.by_category,
    }
    log.info(
        "storage gc (%s): %d file, %d byte %s",
        "dry-run" if dry_run else "sweep",
        report["deleted_files"],
        report["freed_bytes"],
        report["by_category"],
    )
    return report
