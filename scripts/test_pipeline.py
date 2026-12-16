"""Run repeatable measurements through the same pipeline used by the web app.

Example:
    .venv\\Scripts\\python.exe scripts\\test_pipeline.py --ref data\\voices\\<id>\\master.wav --ref-text "..." --out-dir data\\tmp\\pipeline-test
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app import voice_pipeline


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", type=Path, required=True, help="voice master WAV")
    parser.add_argument("--ref-text", required=True)
    parser.add_argument(
        "--text", action="append", dest="texts",
        help="sentence to synthesize; repeat the option to generate several files",
    )
    parser.add_argument("--language", default="it")
    parser.add_argument("--steps", type=int, default=32)
    parser.add_argument("--step-sweep", type=int, nargs="+", help="compare these inference step counts")
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--reference-seconds", type=float, help="trim test reference to this duration")
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    texts = args.texts or ["Ciao, ci sentiamo più tardi."]

    import numpy as np
    import torch
    import soundfile as sf

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA non disponibile")
    if not args.ref.is_file():
        raise FileNotFoundError(args.ref)
    if args.runs < 1:
        raise ValueError("--runs deve essere almeno 1")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    reference = args.ref
    if args.reference_seconds is not None:
        if args.reference_seconds <= 0:
            raise ValueError("--reference-seconds deve essere positivo")
        original, sample_rate = sf.read(str(args.ref), dtype="float32", always_2d=False)
        frames = int(args.reference_seconds * sample_rate)
        if original.shape[0] < frames:
            raise ValueError("la reference è più corta della durata richiesta")
        reference = args.out_dir / "reference.wav"
        sf.write(str(reference), np.asarray(original[:frames]), sample_rate, subtype="PCM_16")

    started = time.perf_counter()
    model = voice_pipeline.load_omnivoice(ROOT / "models" / "OmniVoice")
    load_seconds = time.perf_counter() - started
    pipeline = voice_pipeline.VoicePipeline(model)
    fingerprint = hashlib.sha256(
        f"{reference.resolve()}|{reference.stat().st_mtime_ns}|{args.ref_text}".encode("utf-8")
    ).hexdigest()

    step_counts = args.step_sweep or [args.steps]
    if any(steps < 4 for steps in step_counts):
        raise ValueError("ogni valore di step deve essere almeno 4")
    rows = []
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for steps in step_counts:
        for text_index, text in enumerate(texts, start=1):
            for run_index in range(args.runs):
                output = args.out_dir / (
                    f"steps-{steps:02d}-text-{text_index:02d}-run-{run_index + 1:02d}.wav"
                )
                row = pipeline.generate_line(
                    text=text,
                    master_path=reference,
                    ref_text=args.ref_text,
                    fingerprint=fingerprint,
                    out_path=output,
                    language=args.language,
                    num_step=steps,
                    speed=args.speed,
                    sample_rate=model.sampling_rate,
                )
                saved, rate = sf.read(str(output), dtype="float32")
                row["steps"] = steps
                row["text"] = text
                row["text_words"] = len(text.split())
                row["file_valid"] = bool(rate == model.sampling_rate and saved.size > 0)
                row["file"] = str(output.resolve())
                rows.append(row)
                print(json.dumps({"run": len(rows), **row}, ensure_ascii=False), flush=True)

    result = {
        "pipeline": "model_fp16_tokenizer_fp32",
        "device": torch.cuda.get_device_name(0),
        "model_load_seconds": round(load_seconds, 3),
        "tokenizer_dtype": str(next(model.audio_tokenizer.parameters()).dtype),
        "texts": texts,
        "step_counts": step_counts,
        "reference": str(reference.resolve()),
        "reference_seconds": round(sf.info(reference).duration, 3),
        "runs": rows,
    }
    report_path = args.out_dir / "report.json"
    report_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"report": str(report_path.resolve()), "runs": rows}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
