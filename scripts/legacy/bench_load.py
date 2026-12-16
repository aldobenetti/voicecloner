"""Misura il solo caricamento di OmniVoice da una cartella di pesi.

Scompone il tempo in: import torch, lettura sicura del file safetensors (I/O),
from_pretrained completo, prima generazione a caldo.

Uso (un processo per cartella, così la VRAM viene rilasciata):
    .venv\\Scripts\\python.exe scripts/bench_load.py --dir models/OmniVoice --dtype float16 --out logs/load-f32src.json
    .venv\\Scripts\\python.exe scripts/bench_load.py --dir models/OmniVoice-fp16 --dtype float16 --out logs/load-fp16src.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--dtype", choices=["float16", "float32"], default="float16")
    parser.add_argument("--ref", type=Path, default=ROOT / "logs" / "ref_bench.wav")
    parser.add_argument("--ref-text", default=(
        "Buongiorno, questa è una voce di riferimento usata per misurare la velocità del modello. "
        "Il prezzo è di venticinque euro e cinquanta, la riunione è alle diciotto e trenta."
    ))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--no-generate", action="store_true")
    args = parser.parse_args()

    weights = (ROOT / args.dir / "model.safetensors").resolve()
    if not weights.exists():
        print(f"Pesi non trovati: {weights}")
        return 1

    result: dict = {
        "dir": str(args.dir),
        "dtype": args.dtype,
        "weights_gb": round(weights.stat().st_size / 1e9, 2),
    }

    # 1. solo I/O: lettura sequenziale del file, senza deserializzare nulla
    t0 = time.perf_counter()
    with open(weights, "rb") as handle:
        while handle.read(64 * 1024 * 1024):
            pass
    result["read_only_s"] = round(time.perf_counter() - t0, 2)

    import torch
    from omnivoice import OmniVoice
    from omnivoice.models.omnivoice import OmniVoiceGenerationConfig

    dtype = torch.float16 if args.dtype == "float16" else torch.float32
    torch.cuda.empty_cache()

    t0 = time.perf_counter()
    model = OmniVoice.from_pretrained(
        str((ROOT / args.dir).resolve()),
        device_map="cuda:0",
        dtype=dtype,
        attn_implementation="sdpa",
        use_kernels=False,
    )
    model.eval()
    torch.cuda.synchronize()
    result["load_s"] = round(time.perf_counter() - t0, 2)
    result["vram_gb"] = round(torch.cuda.memory_allocated() / 1e9, 2)
    result["params_m"] = round(sum(p.numel() for p in model.parameters()) / 1e6)

    if not args.no_generate and args.ref.exists():
        prompt = model.create_voice_clone_prompt(ref_audio=str(args.ref), ref_text=args.ref_text)
        text = "Ciao, questa è una prova breve."
        config = OmniVoiceGenerationConfig(num_step=32)
        timings = []
        for index in range(2):
            torch.cuda.synchronize()
            start = time.perf_counter()
            with torch.inference_mode():
                audios = model.generate(
                    text=text,
                    language="it",
                    voice_clone_prompt=prompt,
                    generation_config=config,
                )
            torch.cuda.synchronize()
            audio = audios[0]
            timings.append(
                {
                    "gen_s": round(time.perf_counter() - start, 2),
                    "audio_s": round(len(audio) / model.sampling_rate, 2),
                }
            )
            print(f"[{args.dtype}] gen #{index}: {timings[-1]}", flush=True)
        result["gen_short"] = timings

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
