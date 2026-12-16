"""Coda seriale di generazione (una GPU = un job alla volta)."""

from __future__ import annotations

import queue
import threading
import traceback

from . import db, service


class JobManager:
    def __init__(self) -> None:
        self._queue: "queue.Queue[dict]" = queue.Queue()
        self._cancel: set[str] = set()
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None

    # -- lifecycle ---------------------------------------------------------

    def ensure_worker(self) -> None:
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._loop, name="tts-worker", daemon=True)
                self._worker.start()

    def recover(self) -> None:
        """Segna come interrotto ogni job rimasto appeso da un riavvio."""
        stamp = db.now_iso()
        db.execute(
            "UPDATE jobs SET state = 'interrupted', message = 'interrotto dal riavvio', updated_at = ? "
            "WHERE state IN ('queued', 'running')",
            (stamp,),
        )
        # Le righe rimaste 'running' da un processo morto tornano 'idle':
        # un eventuale file completo verrà rivalidato dal resync.
        db.execute("UPDATE lines SET status = 'idle' WHERE status = 'running'", ())

    # -- public API --------------------------------------------------------

    def active_job(self, project_id: str) -> dict | None:
        return db.row(
            "SELECT * FROM jobs WHERE project_id = ? AND state IN ('queued', 'running') "
            "ORDER BY created_at DESC LIMIT 1",
            (project_id,),
        )

    def enqueue(self, project_id: str, line_ids: list[str], kind: str = "generate", force: bool = False) -> dict:
        project = service.get_project(project_id)
        voice_row = service.get_voice_or_error(project.get("voice_id"))
        if not line_ids:
            raise service.ServiceError("nessuna riga da generare")

        active = self.active_job(project_id)
        if active:
            raise service.ServiceError("c'è già una generazione in corso per questo progetto")

        # Snapshot immutabile: testi, impostazioni progetto e voce vengono
        # congelati qui. Modifiche successive (testo, voce, velocità…) non
        # disturbano il job; al termine il worker riallinea le righe editate.
        project_snapshot = {
            "id": project["id"],
            "language": project.get("language"),
            "speed": float(project.get("speed") or 1.0),
            "num_step": int(project.get("num_step") or 32),
        }
        voice_snapshot = {
            "id": voice_row["id"],
            "master_path": voice_row["master_path"],
            "master_sha": voice_row["master_sha"],
            "ref_text": voice_row["ref_text"],
        }
        lines_snapshot = []
        for line_id in line_ids:
            row = db.row("SELECT * FROM lines WHERE id = ? AND project_id = ?", (line_id, project_id))
            if row and (row.get("text") or "").strip():
                lines_snapshot.append(dict(row))
        if not lines_snapshot:
            raise service.ServiceError("nessuna riga da generare")

        job_id = db.new_id()
        stamp = db.now_iso()
        db.execute(
            "INSERT INTO jobs (id, project_id, kind, state, total, done, message, created_at, updated_at) "
            "VALUES (?, ?, ?, 'queued', ?, 0, NULL, ?, ?)",
            (job_id, project_id, kind, len(lines_snapshot), stamp, stamp),
        )
        self._cancel.discard(project_id)
        self._queue.put(
            {
                "job_id": job_id,
                "project_id": project_id,
                "lines": lines_snapshot,
                "project_snapshot": project_snapshot,
                "voice_snapshot": voice_snapshot,
                "kind": kind,
                "force": force,
            }
        )
        self.ensure_worker()
        return db.row("SELECT * FROM jobs WHERE id = ?", (job_id,))

    def cancel(self, project_id: str) -> dict:
        active = self.active_job(project_id)
        if not active:
            raise service.ServiceError("nessun job attivo")
        self._cancel.add(project_id)
        if active["state"] == "queued":
            db.execute(
                "UPDATE jobs SET state = 'cancelled', updated_at = ? WHERE id = ?",
                (db.now_iso(), active["id"]),
            )
        return db.row("SELECT * FROM jobs WHERE id = ?", (active["id"],))

    # -- worker ------------------------------------------------------------

    def _loop(self) -> None:
        while True:
            task = self._queue.get()
            try:
                self._run_task(task)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            finally:
                self._queue.task_done()

    def _resync_if_edited(
        self, snapshot_line: dict, project_id: str, voice_snapshot: dict, project_snapshot: dict
    ) -> None:
        """Se l'utente ha modificato il testo durante la generazione, lo stato
        appena scritto dal worker (relativo al testo vecchio) viene riallineato
        allo stato corrente del DB. Se la riga è stata eliminata a generazione
        in corso, il WAV prodotto resta orfano e viene rimosso."""
        fresh = db.row("SELECT * FROM lines WHERE id = ?", (snapshot_line["id"],))
        if not fresh:
            sha = service.line_audio_sha(
                (snapshot_line.get("text") or "").strip(),
                service.voice_fingerprint(voice_snapshot),
                project_snapshot.get("language"),
                float(project_snapshot.get("speed") or 1.0),
                int(project_snapshot.get("num_step") or 32),
            )
            service.cleanup_orphan(project_id, sha)
            return
        if fresh.get("text") == snapshot_line.get("text"):
            return
        try:
            project = service.get_project(project_id)
            voice = db.row("SELECT * FROM voices WHERE id = ?", (project.get("voice_id"),))
            service.resync_line_state(fresh, project, voice)
        except service.ServiceError:
            pass

    def _run_task(self, task: dict) -> None:
        job_id = task["job_id"]
        project_id = task["project_id"]

        row = db.row("SELECT * FROM jobs WHERE id = ?", (job_id,))
        if not row or row["state"] != "queued":
            return

        db.execute(
            "UPDATE jobs SET state = 'running', updated_at = ? WHERE id = ?",
            (db.now_iso(), job_id),
        )

        # Solo lo snapshot congelato all'enqueue: nessuna rilettura di
        # progetto/voce/testi, così modifiche concorrenti non si mischiano.
        project = task["project_snapshot"]
        voice = task["voice_snapshot"]
        fingerprint = service.voice_fingerprint(voice)

        cancelled = False
        done = 0
        for snapshot_line in task["lines"]:
            if project_id in self._cancel:
                cancelled = True
                break

            line_id = snapshot_line["id"]
            # Riga eliminata nel frattempo: salta (e ripulisce l'eventuale
            # WAV già prodotto per lo sha dello snapshot).
            if not db.row("SELECT id FROM lines WHERE id = ?", (line_id,)):
                sha = service.line_audio_sha(
                    snapshot_line["text"], fingerprint, project.get("language"),
                    float(project.get("speed") or 1.0), int(project.get("num_step") or 32),
                )
                service.cleanup_orphan(project_id, sha)
                continue

            db.execute(
                "UPDATE jobs SET current_line_id = ?, updated_at = ? WHERE id = ?",
                (line_id, db.now_iso(), job_id),
            )
            try:
                service.generate_one(snapshot_line, project, voice, force=bool(task.get("force")))
            except service.ServiceError as exc:
                service.mark_line_error(line_id, str(exc))
            except Exception as exc:  # noqa: BLE001
                service.mark_line_error(line_id, f"{exc.__class__.__name__}: {exc}")
            finally:
                self._resync_if_edited(snapshot_line, project_id, voice, project)
                done += 1
                db.execute(
                    "UPDATE jobs SET done = ?, updated_at = ? WHERE id = ?",
                    (done, db.now_iso(), job_id),
                )

        state = "cancelled" if cancelled else "done"
        db.execute(
            "UPDATE jobs SET state = ?, current_line_id = NULL, updated_at = ? WHERE id = ?",
            (state, db.now_iso(), job_id),
        )
        self._cancel.discard(project_id)


manager = JobManager()
