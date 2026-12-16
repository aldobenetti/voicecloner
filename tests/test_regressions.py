"""Test di regressione (stdlib unittest, nessuna GPU/modello richiesti).

Esecuzione: .venv\\Scripts\\python.exe -m unittest discover -s tests -v
Ogni test usa un DB e directory temporanei: non tocca data/ reale.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import soundfile as sf

from backend.app import config, db, gemini, jobs, service, storage_gc, tts, voice_pipeline
from backend.app import main as main_module


class VoiceClonerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        root = Path(self._tmpdir.name)
        self._saved = {
            name: getattr(config, name)
            for name in ("DATA_DIR", "PROJECTS_DIR", "VOICES_DIR", "EXPORTS_DIR", "MODELS_DIR", "DB_PATH")
        }
        config.DATA_DIR = root / "data"
        config.PROJECTS_DIR = config.DATA_DIR / "projects"
        config.VOICES_DIR = config.DATA_DIR / "voices"
        config.EXPORTS_DIR = config.DATA_DIR / "exports"
        config.MODELS_DIR = root / "models"
        config.DB_PATH = config.DATA_DIR / "app.db"
        for folder in (config.DATA_DIR, config.PROJECTS_DIR, config.VOICES_DIR, config.MODELS_DIR):
            folder.mkdir(parents=True, exist_ok=True)
        db.init_db()
        tts._prompt_cache_size = None
        tts._pipeline = None

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            setattr(config, name, value)
        tts._prompt_cache_size = None
        self._tmpdir.cleanup()

    # -- fixture helpers -----------------------------------------------------

    def make_voice(self, voice_id="v1", ref_text="testo di riferimento", master_sha="sha-master"):
        stamp = db.now_iso()
        db.execute(
            "INSERT INTO voices (id, name, ref_text, master_path, master_sha, normalize, created_at, updated_at) "
            "VALUES (?, 'Voce test', ?, ?, ?, 1, ?, ?)",
            (voice_id, ref_text, f"data/voices/{voice_id}/master.wav", master_sha, stamp, stamp),
        )
        return db.row("SELECT * FROM voices WHERE id = ?", (voice_id,))

    def make_project(self, project_id="p1", voice_id="v1"):
        stamp = db.now_iso()
        db.execute(
            "INSERT INTO projects (id, name, voice_id, language, num_step, speed, gap_ms, created_at, updated_at) "
            "VALUES (?, 'Progetto test', ?, 'it', 32, 1.0, 400, ?, ?)",
            (project_id, voice_id, stamp, stamp),
        )
        return db.row("SELECT * FROM projects WHERE id = ?", (project_id,))

    def make_line(self, line_id="l1", project_id="p1", text="ciao mondo", **fields):
        stamp = db.now_iso()
        cols = {"status": "idle", "error": None, "audio_sha": None, "duration": None}
        cols.update(fields)
        db.execute(
            "INSERT INTO lines (id, project_id, seq, text, status, error, audio_sha, duration, updated_at) "
            "VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?)",
            (line_id, project_id, text, cols["status"], cols["error"], cols["audio_sha"], cols["duration"], stamp),
        )
        return db.row("SELECT * FROM lines WHERE id = ?", (line_id,))

    def write_cache_wav(self, project_id, sha, seconds=0.5):
        path = service.line_audio_path(project_id, sha)
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(path), np.zeros(int(24000 * seconds), dtype=np.float32), 24000, subtype="PCM_16")
        return path


class PromptCacheTests(VoiceClonerTestCase):
    def test_default_max_prompts_is_8_and_evicts_lru(self):
        pipeline = voice_pipeline.VoicePipeline(object())
        self.assertEqual(pipeline._max_prompts, 8)
        for i in range(10):
            pipeline._prompts[(f"fp{i}", "ref")] = object()
        pipeline.set_max_prompts(8)
        self.assertEqual(len(pipeline._prompts), 8)
        self.assertNotIn(("fp0", "ref"), pipeline._prompts)
        self.assertIn(("fp9", "ref"), pipeline._prompts)

    def test_prompt_cache_size_setting_roundtrip(self):
        self.assertEqual(tts.prompt_cache_size(), 8)
        self.assertEqual(tts.set_prompt_cache_size(3), 3)
        self.assertEqual(db.get_setting(tts.PROMPT_CACHE_SETTING), "3")
        self.assertEqual(tts.prompt_cache_size(), 3)


class ProjectPatchTests(VoiceClonerTestCase):
    def test_voice_id_null_disconnects_voice(self):
        from fastapi.testclient import TestClient

        client = TestClient(main_module.app)
        voice = client.post("/api/voices", json={"name": "Voce A"}).json()
        project = client.post("/api/projects", json={"name": "P", "voice_id": voice["id"]}).json()
        self.assertEqual(project["voice_id"], voice["id"])
        response = client.patch(f"/api/projects/{project['id']}", json={"voice_id": None})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["voice_id"])


class ResyncTests(VoiceClonerTestCase):
    def test_resync_no_write_when_state_unchanged(self):
        voice = self.make_voice()
        project = self.make_project()
        fingerprint = service.voice_fingerprint(voice)
        sha = service.line_audio_sha("ciao mondo", fingerprint, "it", 1.0, 32)
        self.write_cache_wav("p1", sha, seconds=1.5)
        line = self.make_line(status="valid", audio_sha=sha, duration=1.5)

        original_execute = db.execute
        statements: list[str] = []

        def counting(sql, params=()):
            statements.append(sql)
            return original_execute(sql, params)

        db.execute = counting
        try:
            service.resync_line_state(line, project, voice)
        finally:
            db.execute = original_execute
        updates = [s for s in statements if s.startswith("UPDATE lines")]
        self.assertEqual(updates, [], f"resync non deve scrivere se nulla è cambiato, ha eseguito: {updates}")


class TranscribeTests(VoiceClonerTestCase):
    def test_transcribe_invalidates_and_resyncs_lines(self):
        from fastapi.testclient import TestClient

        voice = self.make_voice(ref_text="vecchio riferimento")
        self.make_project()
        old_fp = service.voice_fingerprint(voice)
        old_sha = service.line_audio_sha("ciao mondo", old_fp, "it", 1.0, 32)
        self.write_cache_wav("p1", old_sha)
        self.make_line(status="valid", audio_sha=old_sha, duration=0.5)

        original = gemini.transcribe
        gemini.transcribe = lambda path: "nuovo riferimento"
        try:
            client = TestClient(main_module.app)
            response = client.post("/api/voices/v1/transcribe")
        finally:
            gemini.transcribe = original
        self.assertEqual(response.status_code, 200)

        new_fp = service.voice_fingerprint(db.row("SELECT * FROM voices WHERE id = 'v1'"))
        expected_sha = service.line_audio_sha("ciao mondo", new_fp, "it", 1.0, 32)
        line = db.row("SELECT * FROM lines WHERE id = 'l1'")
        self.assertEqual(line["audio_sha"], expected_sha)
        self.assertEqual(line["status"], "idle")  # nessun file per il nuovo sha


class JobSnapshotTests(VoiceClonerTestCase):
    def test_worker_uses_snapshot_and_resyncs_edited_line(self):
        voice = self.make_voice()
        project = self.make_project()
        self.make_line(text="ciao mondo")

        generated_texts: list[str] = []

        def fake_generate(**kwargs):
            generated_texts.append(kwargs["text"])
            out = kwargs["out_path"]
            out.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(out), np.zeros(2400, dtype=np.float32), 24000, subtype="PCM_16")
            return {
                "duration": 0.1,
                "prompt_seconds": 0.0,
                "prompt_cache_hit": True,
                "infer_seconds": 0.1,
                "decode_seconds": 0.0,
                "generation_seconds": 0.1,
                "reference_prompt_seconds": 0.0,
                "reference_prompt_cache_hit": True,
                "text_prompt_seconds": 0.0,
                "text_prompt_cache_hit": True,
            }

        manager = jobs.JobManager()
        manager.ensure_worker = lambda: None  # niente thread: eseguiamo a mano
        original_generate = service.tts.generate_line
        service.tts.generate_line = fake_generate
        try:
            manager.enqueue("p1", ["l1"], kind="missing", force=False)
            task = manager._queue.get(timeout=2)
            # Modifica concorrente dopo l'enqueue: il job non deve accorgersene.
            db.execute("UPDATE lines SET text = 'testo diverso' WHERE id = 'l1'", ())
            manager._run_task(task)
        finally:
            service.tts.generate_line = original_generate

        self.assertEqual(generated_texts, ["ciao mondo"])
        line = db.row("SELECT * FROM lines WHERE id = 'l1'")
        self.assertEqual(line["text"], "testo diverso")
        # Riallineata al nuovo testo: sha ricalcolato, non più 'valid' col vecchio
        fingerprint = service.voice_fingerprint(voice)
        new_sha = service.line_audio_sha("testo diverso", fingerprint, "it", 1.0, 32)
        self.assertEqual(line["audio_sha"], new_sha)
        self.assertEqual(line["status"], "idle")


class StorageGcTests(VoiceClonerTestCase):
    def _plant(self, path: Path, data=b"x"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_gc_deletes_only_unreferenced_files(self):
        voice = self.make_voice()
        self.make_project()
        stamp = db.now_iso()
        db.execute(
            "INSERT INTO voice_segments (id, voice_id, path, original_name, position, enabled, created_at) "
            "VALUES ('seg1', 'v1', ?, 'seg1.mp3', 0, 1, ?)",
            (str(Path("data/voices/v1/segments/seg1.mp3")), stamp),
        )
        self.make_line(status="valid", audio_sha="refsha", duration=0.5)

        vdir = config.VOICES_DIR / "v1"
        keep_source = self._plant(vdir / "segments" / "seg1.mp3")
        drop_source = self._plant(vdir / "segments" / "orphan.mp3")
        keep_work = self._plant(vdir / "work" / "seg1-norm.wav")
        drop_work = self._plant(vdir / "work" / "seg1-raw.wav")
        drop_work_old = self._plant(vdir / "work" / "seg-old.wav")
        drop_part = self._plant(vdir / "work" / "seg1-norm.part.wav")
        ghost = self._plant(config.VOICES_DIR / "ghost" / "work" / "x.wav")

        pdir = config.PROJECTS_DIR / "p1"
        keep_cache = self._plant(pdir / "cache" / "refsha.wav")
        drop_cache = self._plant(pdir / "cache" / "orphansha.wav")
        drop_cache_part = self._plant(pdir / "cache" / "y.part.wav")
        exports = [self._plant(pdir / "exports" / f"exp{i}.mp3") for i in range(7)]
        for i, path in enumerate(exports):
            os.utime(path, (time.time() - (7 - i) * 3600,) * 2)
        merged = self._plant(pdir / "exports" / "merged-1.wav")

        tmp_old = self._plant(config.DATA_DIR / "tmp" / "old.txt")
        os.utime(tmp_old, (time.time() - 8 * 86400,) * 2)
        tmp_recent = self._plant(config.DATA_DIR / "tmp" / "recent.txt")

        dry = storage_gc.gc_storage(dry_run=True)
        self.assertGreater(dry["freed_bytes"], 0)
        for path in (drop_source, drop_work, drop_cache, ghost, merged):
            self.assertTrue(path.exists(), f"dry-run ha cancellato {path}")

        report = storage_gc.gc_storage()
        self.assertEqual(report["by_category"].get("partial"), 2)
        self.assertEqual(report["by_category"].get("voice_work"), 2)
        self.assertEqual(report["by_category"].get("voice_sources"), 1)
        self.assertEqual(report["by_category"].get("line_cache"), 1)
        self.assertEqual(report["by_category"].get("export_temp"), 1)
        self.assertEqual(report["by_category"].get("export_old"), 2)
        self.assertEqual(report["by_category"].get("tmp_old"), 1)

        for path in (keep_source, keep_work, keep_cache, tmp_recent, *exports[2:]):
            self.assertTrue(path.exists(), f"file referenziato cancellato: {path}")
        for path in (drop_source, drop_work, drop_work_old, drop_part, ghost, drop_cache, drop_cache_part, merged, tmp_old, *exports[:2]):
            self.assertFalse(path.exists(), f"orfano non cancellato: {path}")


class GeminiKeyTests(VoiceClonerTestCase):
    def setUp(self):
        super().setUp()
        self._saved_config_path = config.CONFIG_PATH
        config.CONFIG_PATH = config.DATA_DIR / "config.json"
        config.app_config.cache_clear()
        config.CONFIG_PATH.write_text(json.dumps({"HF_TOKEN": "keep-me"}), encoding="utf-8")

    def tearDown(self):
        config.CONFIG_PATH = self._saved_config_path
        config.app_config.cache_clear()
        super().tearDown()

    def test_set_secret_preserves_other_keys_and_clears(self):
        self.assertTrue(config.set_secret("gemini_api_key", "  secret-123  "))
        self.assertEqual(config.gemini_key(), "secret-123")
        data = json.loads(config.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertEqual(data["HF_TOKEN"], "keep-me")
        self.assertFalse(config.set_secret("gemini_api_key", ""))
        self.assertIsNone(config.gemini_key())
        data = json.loads(config.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertNotIn("gemini_api_key", data)
        self.assertEqual(data["HF_TOKEN"], "keep-me")

    def test_endpoint_saves_without_echoing_key(self):
        from fastapi.testclient import TestClient

        client = TestClient(main_module.app)
        response = client.post("/api/settings/gemini-key", json={"api_key": "topsecret-value"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["gemini_ready"])
        self.assertNotIn("topsecret-value", response.text)
        self.assertEqual(config.gemini_key(), "topsecret-value")
        status = client.get("/api/status").json()
        self.assertTrue(status["gemini_ready"])


if __name__ == "__main__":
    unittest.main()
