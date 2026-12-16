"""Accesso a SQLite: schema e helper minimi."""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS voices (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    ref_text TEXT NOT NULL DEFAULT '',
    master_path TEXT,
    master_sha TEXT,
    master_duration REAL,
    prompt_seconds REAL,
    normalize INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS voice_segments (
    id TEXT PRIMARY KEY,
    voice_id TEXT NOT NULL,
    path TEXT NOT NULL,
    original_name TEXT,
    position INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    duration REAL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_segments_voice ON voice_segments(voice_id, position);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    voice_id TEXT,
    language TEXT NOT NULL DEFAULT 'it',
    num_step INTEGER NOT NULL DEFAULT 32,
    speed REAL NOT NULL DEFAULT 1.0,
    gap_ms INTEGER NOT NULL DEFAULT 400,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lines (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'idle',
    error TEXT,
    audio_sha TEXT,
    duration REAL,
    prompt_seconds REAL,
    prompt_cache_hit INTEGER,
    infer_seconds REAL,
    decode_seconds REAL,
    gen_seconds REAL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lines_project ON lines(project_id, seq);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    state TEXT NOT NULL,
    total INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    current_line_id TEXT,
    message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_project ON jobs(project_id, created_at);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    # journal_mode=WAL è persistente nel file DB: impostato una volta in init_db.
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with connect() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        # migrazioni leggere per database creati con versioni precedenti
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(lines)")}
        if "gen_seconds" not in columns:
            conn.execute("ALTER TABLE lines ADD COLUMN gen_seconds REAL")
        if "decode_seconds" not in columns:
            conn.execute("ALTER TABLE lines ADD COLUMN decode_seconds REAL")
        if "infer_seconds" not in columns:
            conn.execute("ALTER TABLE lines ADD COLUMN infer_seconds REAL")
        if "prompt_seconds" not in columns:
            conn.execute("ALTER TABLE lines ADD COLUMN prompt_seconds REAL")
        if "prompt_cache_hit" not in columns:
            conn.execute("ALTER TABLE lines ADD COLUMN prompt_cache_hit INTEGER")
        voice_columns = {r["name"] for r in conn.execute("PRAGMA table_info(voices)")}
        if "prompt_seconds" not in voice_columns:
            conn.execute("ALTER TABLE voices ADD COLUMN prompt_seconds REAL")


def rows(sql: str, params: tuple[Any, ...] = ()) -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def row(sql: str, params: tuple[Any, ...] = ()) -> dict | None:
    with connect() as conn:
        result = conn.execute(sql, params).fetchone()
    return dict(result) if result else None


def execute(sql: str, params: tuple[Any, ...] = ()) -> None:
    with connect() as conn:
        conn.execute(sql, params)


def get_setting(key: str) -> str | None:
    with connect() as conn:
        result = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return result["value"] if result else None


def set_setting(key: str, value: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
