"""Scarica i pesi di OmniVoice dentro models/OmniVoice.

Il modello viene caricato *solo* da questa cartella: nessuna cache HF globale
viene usata a runtime. Lo script e' idempotente: i file gia' presenti e
completi non vengono riscaricati.

Uso:
    .venv\\Scripts\\python.exe scripts\\download_model.py
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "models" / "OmniVoice"
REPO_ID = "k2-fsa/OmniVoice"

REQUIRED = [
    "config.json",
    "model.safetensors",
    "tokenizer.json",
    "tokenizer_config.json",
    "chat_template.jinja",
    "audio_tokenizer/config.json",
    "audio_tokenizer/preprocessor_config.json",
    "audio_tokenizer/model.safetensors",
]

ALLOW = REQUIRED + [
    "audio_tokenizer/README.md",
    "audio_tokenizer/LICENSE",
    ".gitattributes",
]


def human(n: int) -> str:
    return f"{n / (1024 ** 3):.2f} GB"


def main() -> int:
    from huggingface_hub import snapshot_download

    TARGET.mkdir(parents=True, exist_ok=True)
    # Token opzionale: k2-fsa/OmniVoice è pubblico e non gated (verificato
    # in anonimo); HF_TOKEN in config.json serve solo a evitare rate-limit.
    token = None
    cfg_path = ROOT / "config.json"
    if cfg_path.exists():
        try:
            token = json.loads(cfg_path.read_text(encoding="utf-8")).get("HF_TOKEN") or None
        except Exception:
            token = None

    print(f"[download] repo={REPO_ID} -> {TARGET}", flush=True)
    snapshot_download(
        repo_id=REPO_ID,
        local_dir=str(TARGET),
        allow_patterns=ALLOW,
        token=token,
    )

    missing = [name for name in REQUIRED if not (TARGET / name).exists()]
    if missing:
        print("[download] FILE MANCANTI: " + ", ".join(missing), flush=True)
        return 1

    # huggingface_hub crea una cache interna dentro local_dir: la rimuoviamo
    # per non tenere due copie dei pesi.
    internal_cache = TARGET / ".cache"
    if internal_cache.exists():
        shutil.rmtree(internal_cache, ignore_errors=True)

    total = sum(p.stat().st_size for p in TARGET.rglob("*") if p.is_file())
    print(f"[download] completato, {human(total)} in {TARGET}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
