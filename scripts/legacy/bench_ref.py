"""Quanto pesa la durata del riferimento e num_step sul tempo per riga.

Il benchmark precedente mostra un costo fisso di ~9 s per ogni chiamata a
generate(); l'ipotesi è che il riferimento di cloning (12,3 s di audio) venga
ripassato a ogni passo di denoising. Qui si misura:

  riferimento 12,3 s / 8 s / 5 s  x  num_step 32 / 16,  testo corto e medio

Uso:
    .venv\\Scripts\\python.exe scripts/bench_ref.py --out logs/bench-ref.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REF_TEXT = (
    "Buongiorno, questa è una voce di riferimento usata per misurare la velocità del modello. "
    "Il prezzo è di venticinque euro e cinquanta, la riunione è alle diciotto e trenta."
)

TEXTS = {
    "short": "Ciao, questa è una prova breve.",
    "medium": (
        "Buongiorno, questa è una prova di sintesi vocale con clonazione della voce. "
        "Sto leggendo un testo di lunghezza media per misurare la velocità del modello."
    ),
}


def make_clip(src: Path, dst: Path, seconds: float) -> None:
    import soundfile as sf

    data, rate = sf.read(str(src), dtype="float32", always_2d=False)
    if data.ndim > 1:
        data = data.mean(axis=1)
    sf.write(str(dst), data[: int(rate * seconds)], rate, subtype="PCM_16")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", type=Path, default=Path("models/OmniVoice"))
    parser.add_argument("--ref", type=Path, default=ROOT / "logs" / "ref_bench.wav")
    parser.add_argument("--out", type=Path, default=ROOT / "logs" / "bench-ref.json")
    args = parser.parse_args()

    clips = {"12s": args.ref}
    for seconds, name in ((8, "8s"), (5, "5s"), (3, "3s")):
        target = ROOT / "logs" / f"ref_{name}.wav"
        make_clip(args.ref, target, seconds)
        clips[name] = target

    import numpy as np
    import torch
    from omnivoice import OmniVoice
    from omnivoice.models.omnivoice import OmniVoiceGenerationConfig

    t0 = time.perf_counter()
    model = OmniVoice.from_pretrained(
        str((ROOT / args.dir).resolve()),
        device_map="cuda:0",
        dtype=torch.float16,
        attn_implementation="sdpa",
        use_kernels=False,
    )
    model.eval()
    torch.cuda.synchronize()
    result: dict = {
        "load_s": round(time.perf_counter() - t0, 2),
        "vram_gb": round(torch.cuda.memory_allocated() / 1e9, 2),
        "rows": [],
    }
    print(f"load {result['load_s']}s · {result['vram_gb']} GB", flush=True)

    prompts = {}
    for name, path in clips.items():
        start = time.perf_counter()
        prompts[name] = model.create_voice_clone_prompt(ref_audio=str(path), ref_text=REF_TEXT)
        result.setdefault("prompt_s", {})[name] = round(time.perf_counter() - start, 2)

    for steps in (32, 16):
        config = OmniVoiceGenerationConfig(num_step=steps)
        for name, prompt in prompts.items():
            for case, text in TEXTS.items():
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
                elapsed = time.perf_counter() - start
                audio = np.asarray(audios[0], dtype=np.float32).reshape(-1)
                duration = len(audio) / model.sampling_rate
                row = {
                    "ref": name,
                    "num_step": steps,
                    "case": case,
                    "gen_s": round(elapsed, 2),
                    "audio_s": round(duration, 2),
                    "rtf": round(elapsed / duration, 2) if duration else None,
                    "rms": round(float(np.sqrt(np.mean(audio**2))), 4),
                }
                result["rows"].append(row)
                print(row, flush=True)
                out = ROOT / "logs" / f"sample-{name}-{steps}-{case}.wav"
                import soundfile as sf

                sf.write(str(out), audio, model.sampling_rate, subtype="PCM_16")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
