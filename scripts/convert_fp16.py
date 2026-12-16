"""Converte i pesi OmniVoice in float16 già su disco.

Il modello viene usato in float16 (unica modalità sensata su Pascal sm_61),
quindi conviene salvare i tensori già a metà precisione: l'app legge 1,2 GB
invece di 2,4 GB a ogni avvio.

Non tocca l'audio tokenizer: OmniVoice lo carica in float32 e convertirlo non
darebbe alcun guadagno.

Uso:
    .venv\\Scripts\\python.exe scripts/convert_fp16.py --in-place
    .venv\\Scripts\\python.exe scripts/convert_fp16.py            # copia separata
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "models" / "OmniVoice"
DST = ROOT / "models" / "OmniVoice-fp16"

COPY_FILES = [
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "chat_template.jinja",
    ".gitattributes",
]
COPY_DIRS = ["audio_tokenizer"]


def is_fp16(path: Path) -> bool | None:
    """True se i pesi sono già float16, None se illeggibili."""
    from safetensors import safe_open

    try:
        with safe_open(str(path), framework="pt", device="cpu") as handle:
            for name in handle.keys():
                return handle.get_slice(name).get_dtype() == "F16"
    except Exception:
        return None
    return None


def convert_shard(src_file: Path, dst_file: Path) -> dict:
    import torch
    from safetensors import safe_open
    from safetensors.torch import save_file

    tensors = {}
    metadata = None
    with safe_open(str(src_file), framework="pt", device="cpu") as handle:
        metadata = handle.metadata()
        for name in handle.keys():
            tensor = handle.get_tensor(name)
            if tensor.is_floating_point() and tensor.dtype != torch.float16:
                tensor = tensor.half()
            tensors[name] = tensor.contiguous()

    dst_file.parent.mkdir(parents=True, exist_ok=True)
    save_file(tensors, str(dst_file), metadata=metadata)
    floats = sum(1 for tensor in tensors.values() if tensor.is_floating_point())
    return {"tensors": len(tensors), "float": floats, "bytes": dst_file.stat().st_size}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--in-place", action="store_true", help="sostituisce models/OmniVoice")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    src_weights = SRC / "model.safetensors"
    if not src_weights.exists():
        print(f"Pesi mancanti in {SRC}. Esegui scripts/download_model.py.")
        return 1

    state = is_fp16(src_weights)
    if state and not args.force:
        print(f"Già float16: {src_weights} ({src_weights.stat().st_size / 1e9:.2f} GB)")
        return 0

    start = time.perf_counter()

    if args.in_place:
        temp = src_weights.with_suffix(".fp16.tmp")
        info = convert_shard(src_weights, temp)
        temp.replace(src_weights)
        dest = SRC
    else:
        if (DST / "model.safetensors").exists() and not (args.force or state is False):
            print(f"Già presente: {DST / 'model.safetensors'}")
            return 0
        DST.mkdir(parents=True, exist_ok=True)
        for name in COPY_FILES:
            if (SRC / name).exists():
                shutil.copy2(SRC / name, DST / name)
        for name in COPY_DIRS:
            if (SRC / name).is_dir():
                shutil.copytree(SRC / name, DST / name, dirs_exist_ok=True)
        info = convert_shard(src_weights, DST / "model.safetensors")
        (DST / "model.safetensors.index.json").unlink(missing_ok=True)
        dest = DST

    report = {
        "dest": str(dest),
        "seconds": round(time.perf_counter() - start, 1),
        "source_gb": round(src_weights.stat().st_size / 1e9, 2) if args.in_place else None,
        "dest_gb": round(info["bytes"] / 1e9, 2),
        **info,
    }
    (ROOT / "logs").mkdir(exist_ok=True)
    (ROOT / "logs" / "convert_fp16.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
