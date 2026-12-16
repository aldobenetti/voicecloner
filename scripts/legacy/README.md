# Script storici (non mantenuti)

`benchmark.py`, `bench_ref.py`, `bench_load.py`, `bench_report.py` sono i
benchmark usati durante lo sviluppo iniziale per scegliere dtype (fp16/fp32)
e dimensione della reference. Caricano il modello per conto proprio e alcuni
hanno default su file in `logs/` che potrebbero non esistere (`ref_bench.wav`).

Per misurare la pipeline attuale (stesso percorso dell'app) usare
`../test_pipeline.py`.
