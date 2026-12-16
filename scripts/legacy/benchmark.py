"""Benchmark di caricamento e inferenza di OmniVoice: float16 vs float32.

Misura, per un solo dtype (per liberare davvero la VRAM, lancia un processo
per dtype):
  - tempo di caricamento del modello
  - VRAM occupata dopo il caricamento e picco
  - tempo di creazione del prompt di cloning
  - tempo di generazione per tre lunghezze di testo (cold + warm)
  - RTF = tempo di generazione / durata audio prodotta

Uso:
    .venv\\Scripts\\python.exe scripts\\benchmark.py --dtype float16 --ref ref.wav --ref-text "..." --out logs/bench-fp16.json
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

CASES = {
    "short": "Ciao, questa è una prova breve.",
    "medium": (
        "Buongiorno, questa è una prova di sintesi vocale con clonazione della voce. "
        "Sto leggendo un testo di lunghezza media per misurare la velocità del modello."
    ),
    "long": (
        "Questa è una prova più lunga, pensata per misurare quanto tempo serve al modello "
        "per generare una frase articolata, con diverse subordinate e qualche pausa naturale. "
        "Il testo resta comunque sotto la soglia oltre la quale il modello divide l'audio in blocchi, "
        "così il confronto tra i due formati numerici resta omogeneo e ripetibile."
    ),
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dtype", choices=["float16", "float32"], required=True)
    parser.add_argument("--ref", type=Path, required=True)
    parser.add_argument("--ref-text", required=True)
    parser.add_argument("--language", default="it")
    parser.add_argument("--num-step", type=int, default=32)
    parser.add_argument("--runs", type=int, default=2, help="generazioni misurate per caso")
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    import numpy as np
    import torch
    from omnivoice import OmniVoice
    from omnivoice.models.omnivoice import OmniVoiceGenerationConfig

    dtype = torch.float16 if args.dtype == "float16" else torch.float32
    device = "cuda:0"
    result: dict = {
        "dtype": args.dtype,
        "device": torch.cuda.get_device_name(0),
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "num_step": args.num_step,
        "runs": args.runs,
        "gpu_total_gb": round(torch.cuda.get_device_properties(0).total_memory / 1e9, 2),
    }

    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()

    t0 = time.perf_counter()
    model = OmniVoice.from_pretrained(
        str(ROOT / "models" / "OmniVoice"),
        device_map=device,
        dtype=dtype,
        attn_implementation="sdpa",
        use_kernels=False,
    )
    model.eval()
    torch.cuda.synchronize()
    result["load_s"] = round(time.perf_counter() - t0, 2)
    result["vram_after_load_gb"] = round(torch.cuda.memory_allocated() / 1e9, 3)
    result["sampling_rate"] = model.sampling_rate

    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    prompt = model.create_voice_clone_prompt(ref_audio=str(args.ref), ref_text=args.ref_text)
    torch.cuda.synchronize()
    result["prompt_s"] = round(time.perf_counter() - t0, 2)
    result["vram_peak_after_prompt_gb"] = round(torch.cuda.max_memory_allocated() / 1e9, 3)

    gen_config = OmniVoiceGenerationConfig(num_step=args.num_step)
    cases: dict = {}

    for name, text in CASES.items():
        runs: list[dict] = []
        for index in range(args.warmup + args.runs):
            torch.cuda.reset_peak_memory_stats()
            torch.cuda.synchronize()
            start = time.perf_counter()
            with torch.inference_mode():
                audios = model.generate(
                    text=text,
                    language=args.language,
                    voice_clone_prompt=prompt,
                    generation_config=gen_config,
                )
            torch.cuda.synchronize()
            elapsed = time.perf_counter() - start
            audio = np.asarray(audios[0], dtype=np.float32).reshape(-1)
            duration = len(audio) / model.sampling_rate
            rms = float(np.sqrt(np.mean(audio**2)))
            runs.append(
                {
                    "warm": index >= args.warmup,
                    "gen_s": round(elapsed, 2),
                    "audio_s": round(duration, 2),
                    "rtf": round(elapsed / duration, 3) if duration else None,
                    "vram_peak_gb": round(torch.cuda.max_memory_allocated() / 1e9, 3),
                    "rms": round(rms, 4),
                }
            )
            print(f"[{args.dtype}] {name} #{index}: {elapsed:.2f}s audio={duration:.2f}s", flush=True)

        warm = [run for run in runs if run["warm"]]
        cases[name] = {
            "text_chars": len(text),
            "cold": runs[0],
            "runs": runs,
            "warm_gen_s_median": round(statistics.median(run["gen_s"] for run in warm), 2),
            "warm_rtf_median": round(statistics.median(run["rtf"] for run in warm), 3),
            "warm_audio_s_median": round(statistics.median(run["audio_s"] for run in warm), 2),
        }

    result["cases"] = cases
    result["vram_peak_gb"] = round(torch.cuda.max_memory_allocated() / 1e9, 3)
    result["total_params"] = sum(p.numel() for p in model.parameters())

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
