"""Confronto dei risultati dei benchmark float16 / float32.

Uso:
    .venv\\Scripts\\python.exe scripts\\bench_report.py logs\\bench-fp16.json logs\\bench-fp32.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def load(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def main() -> int:
    runs = [load(Path(arg)) for arg in sys.argv[1:]]
    runs = [run for run in runs if run]
    if not runs:
        print("Nessun risultato valido.")
        return 1

    header = "| metrica | " + " | ".join(run["dtype"] for run in runs) + " |"
    sep = "| --- | " + " | ".join("---" for _ in runs) + " |"
    print(header)
    print(sep)

    def line(label: str, values: list[str]) -> None:
        print(f"| {label} | " + " | ".join(values) + " |")

    line("caricamento (s)", [f"{run['load_s']:.1f}" for run in runs])
    line("VRAM dopo load (GB)", [f"{run['vram_after_load_gb']:.2f}" for run in runs])
    line("prompt clone (s)", [f"{run['prompt_s']:.1f}" for run in runs])
    line("VRAM picco (GB)", [f"{run.get('vram_peak_gb', 0):.2f}" for run in runs])
    line("parametri", [f"{run['total_params']/1e6:.0f}M" for run in runs])

    for case in ("short", "medium", "long"):
        values = []
        for run in runs:
            data = run.get("cases", {}).get(case)
            values.append("—" if not data else f"{data['warm_gen_s_median']:.1f} s ({data['warm_rtf_median']:.2f}× RTF)")
        line(f"{case} (mediana warm)", values)

    print()
    for run in runs:
        print(f"{run['dtype']}: GPU {run['device']} · torch {run['torch']} · cuda {run['cuda']} · num_step {run['num_step']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
