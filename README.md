# VoiceCloner

Local voice-cloning studio powered by [OmniVoice](https://github.com/k2-fsa/OmniVoice):
upload reference audio, build a voice master, paste a script, generate it line by line,
preview with chained playback, and export a single MP3.

Everything runs on your own machine — the model, the audio, the database and the exports
all live inside this folder. The only optional cloud dependency is Google Gemini, used
for reference transcription and text normalization when you ask for it. The web UI is
bilingual (Italiano / English, switchable in the sidebar).

- **Backend:** Python 3.14 + FastAPI + SQLite, OmniVoice loaded in-process on the GPU
- **Frontend:** React + TypeScript + Vite, built and served by the backend
- **Audio:** internal work at 24 kHz mono WAV; final export MP3 192 kbps at 44.1 kHz
- **Platform:** Windows (PowerShell launchers provided)

## Features

- **Voices:** multiple upload of reference segments, reorder, enable/disable, optional
  per-segment loudness normalization, master 24 kHz mono, automatic transcription of the
  master with Gemini (or type it by hand) — the reference text is what drives the cloning.
- **Projects:** any number, each with its own voice, language, inference steps, speed and
  inter-line gap. The voice selector sits right under the toolbar, always visible.
- **Script editing:** one row per text line, gutter ✓/✗ status, inline edit, delete,
  regenerate a single line, add lines, copy all / paste / clear.
- **Resumable generation:** generated lines are cached by content hash
  (text + voice fingerprint + language + speed + steps). Close and reopen the app and
  every valid line is still there; only lines that actually changed regenerate.
- **Jobs:** a single serial worker (one GPU), snapshot of text/settings/voice taken at
  enqueue time so editing while generating cannot corrupt a run; stop completes and
  saves the current line.
- **Chained playback:** press play on any line and playback continues through the
  following lines, waiting for ones still being generated. Bottom player with seek bar,
  pause/resume, stop and volume.
- **Per-line timings:** reference-prompt time (with cache-hit flag), inference, decode
  and total generation time next to each line's audio duration.
- **Prompt cache:** reference voice prompts are kept in GPU RAM as a small LRU
  (default 8, adjustable in Settings → Engine diagnostics) — the first line for a voice
  pays ~1–2 s of prompt creation, the following ones are free.
- **Text normalization:** one button rewrites numbers, dates, times and currency into
  spoken form for the whole script with Gemini, in parallel batches.
- **Export:** valid lines joined with the configured gap, encoded to MP3 192 kbps;
  only the five most recent exports per project are kept.
- **Storage garbage collection:** a startup sweep (plus a manual button in the engine
  diagnostics) removes orphan files the database no longer references — partial writes,
  stale conversions, unreferenced cache WAVs — while never touching referenced files.
- **Secrets stay on the backend:** API keys live in `config.json` (git-ignored), are
  never sent to the frontend (the UI only learns *whether* a key is configured) and are
  never logged. The Gemini key can be pasted directly in Settings.

## Screenshots and audio samples

The project below uses the **"Padrino"** voice, previously cloned locally by the author
from a single 15-second reference clip; the lines shown were previously generated with
it. Screenshots are from the real app running locally with the OmniVoice model loaded
on a GTX 1060.

![Project view: generated lines with per-line timings, voice bar and toolbar](docs/screenshots/01-project.png)

*Project view — toolbar actions, per-project voice selector, generated lines with
prompt/inference/decode timings alongside each clip's duration.*

![Chained playback: bottom player with seek bar while line 1 plays](docs/screenshots/02-playback.png)

*Chained playback — play from any line and keep going; the bottom player shows the
current line, position, pause/resume, stop and volume.*

![Settings panel with engine diagnostics: Gemini key field and voice prompt cache size](docs/screenshots/03-settings.png)

*General settings and engine diagnostics — the Gemini API key is stored backend-side
only (the field never echoes the value back) and the reference-prompt cache size is
adjustable.*

![Voice inspector for the Padrino voice: reference text, segments and master](docs/screenshots/04-voice.png)

*Voice inspector — reference transcript, segments, and the built master clip.*

### Listen to the previously generated lines

- ▶ [Line 1 — previously generated with the Padrino voice (MP3, 5.0 s)](https://raw.githubusercontent.com/aldobenetti/voicecloner/main/docs/audio/padrino-line-1.mp3)
  > "Pronto, io non ci sono... e non vi posso dire, dove, sono. Pecché, non socchi
  > siete, cosavvolete." — 32 inference steps
- ▶ [Line 2 — previously generated with the Padrino voice (MP3, 7.6 s)](https://raw.githubusercontent.com/aldobenetti/voicecloner/main/docs/audio/padrino-line-2.mp3)
  > "Ma non riattaccate, nooo, non riattaccate. Ditemi chi siete, dove abbitate, e
  > vedrete che in qualche modo, cercheró di farvi avere mie notizie."

## Requirements

| Component | Minimum / tested | Notes |
|---|---|---|
| Windows | 10/11, PowerShell 5.1 | `setup.ps1` / `run.ps1` |
| Python | **3.14** (exact, enforced by setup) | via the `py` launcher from python.org |
| Node.js | ≥ 20.19 (tested on 26) + npm ≥ 10 | only needed to build the frontend |
| GPU | NVIDIA, CUDA capability ≥ 6.1 (Pascal or newer) | tested on a GTX 1060 6 GB (`sm_61`) |
| ffmpeg | in `PATH`, or at `D:\ffmpeg\bin\ffmpeg.exe`, or `ffmpeg_path` in `config.json` | used for conversion/export |
| Internet | during setup only | pip packages, npm packages, model weights |

## Quick start

```powershell
git clone <this-repo-url> voicecloner
cd voicecloner
.\setup.bat            # or: .\setup.ps1        (add -SkipModel to skip the weight download)
.\run.ps1              # opens http://127.0.0.1:8610
```

`setup.ps1` is the initializer: it creates `.venv` with Python 3.14, upgrades pip,
installs PyTorch 2.14.1+cu126 from the PyTorch index, installs `requirements.txt`,
verifies GPU capability ≥ 6.1, installs npm dependencies and builds the frontend, then
downloads the OmniVoice weights into `models\OmniVoice` and converts them in-place to
float16 (halving both download-on-disk size and load time; the audio tokenizer stays
float32 for quality). Installed torch makes the download one-off: re-running setup is
idempotent.

The default port is deliberately **8610**, not 8000: local-LLM discovery tools
(e.g. OpenCode) periodically probe port 8000 with `/v1/models`, which only adds 404
noise to the logs. Override with `.\run.ps1 -Port 8080`; `-NoBrowser` skips opening the
browser. `start.bat` is a thin wrapper around `run.ps1`, `stop.bat` force-kills any
remaining VoiceCloner Python process (useful to free VRAM after a hung run).

### Updates

`setup.ps1` detects a complete existing installation (Python 3.14 venv with torch,
built frontend, model weights or an install marker) and exits immediately without
changing anything. To update an existing installation use `update.ps1` instead:

```powershell
.\update.ps1            # git pull --ff-only, then refresh only what changed
.\update.bat            # same, via the batch wrapper
.\update.ps1 -SkipPull  # update from the local files as they are, no git pull
```

The updater is deliberately conservative: it refuses to run with uncommitted changes
or while the server is listening on 8610 (`-Force` overrides both checks), it only
fast-forwards the branch (never merges), it reinstalls Python dependencies only if
`requirements.txt` changed, and it rebuilds the frontend — in a temporary directory,
swapped into place only on success — only if the frontend sources changed. It never
touches `config.json`, `data/` or `models/`, so voices, projects, caches and API keys
survive every update. After a successful run, start the app with `.\run.ps1` as usual.
A successful setup/update records `.installed.json` (git-ignored) with the completion
time and git commit, which both scripts use for the checks above.

## AI-assisted installation (OpenCode)

If you would rather not run the steps above by hand, you can let a coding agent do the
installation for you. The repository ships an [`AGENTS.md`](AGENTS.md) file that, in
guided-installation sessions, scopes the agent to installation, configuration and
startup only (it reads this README first, checks prerequisites, runs setup and tests,
and never asks you to paste secrets in chat). In development sessions by the repository
owner that file provides project context and safety rules only.

Base procedure:

1. **Install Git for Windows** (from [git-scm.com](https://git-scm.com)) so the agent can clone the repository.
2. **Install OpenCode** — either the desktop app or the CLI from [opencode.ai](https://opencode.ai)
   (on Windows: the desktop installer, the standalone binary, or `npm install -g @opencode/cli`
   if you already have Node ≥ 20). Follow OpenCode's own prompts to connect a model provider.
3. **Create a new empty folder** where VoiceCloner will live, open a terminal in it and launch
   `opencode` (or open that folder in the OpenCode desktop app). The agent starts in that folder.
4. **Paste this prompt** (replace the URL with this repository's clone URL):

   ```text
   Install and configure VoiceCloner in this folder, following AGENTS.md and README.md.
   Check the prerequisites first and report anything missing with its official download
   source instead of installing system software yourself. Clone <repository-url> if the
   folder is empty, then run setup, create config.json from the example only if it does
   not exist, run the test suite and a startup smoke test, and report the local URL plus
   how to start/stop the app. Do not ask me for API keys in chat — I will paste the Gemini
   key in the app UI myself. Installation, configuration and startup only: do not modify
   application features.
   ```

   If the repository is already cloned, just open its folder with OpenCode and paste the
   same prompt without the clone part.

The agent will stop and tell you exactly what to install if a prerequisite (Python 3.14,
Node ≥ 20.19, ffmpeg, NVIDIA driver) is missing, and will resume from setup afterwards.

## Configuration

Copy `config.example.json` to `config.json` and fill what you need — or just paste the
Gemini key in **Settings → Engine diagnostics → Gemini API key** inside the app. The
file is git-ignored and never exposed to the frontend.

| Key | Required | Use |
|---|---|---|
| `gemini_api_key` | only for transcription / normalization | Gemini API key, creatable at https://aistudio.google.com/apikey. Buttons that need it (Transcribe, Normalize) show a tooltip when it is missing and open that page in a new tab on click. |
| `HF_TOKEN` | **no** | The weights repo (`k2-fsa/OmniVoice`) is public and ungated — verified downloadable anonymously. A token only helps avoid Hugging Face rate limits. |
| `ffmpeg_path` | no | Alternative path to `ffmpeg.exe` if it is not in `PATH` |

Restart the server after editing `config.json` by hand (changes made through the UI are
applied immediately).

## Workflow

1. **Voice** (sidebar → Voices → ＋): upload one or more reference clips (3–10 s in the
   target language recommended), reorder/enable them, press **Build master**. Transcribe
   the master with Gemini or type the reference text yourself — it must match what is
   actually said in the master.
2. **Project**: paste the script (one line = one row), pick the voice from the bar under
   the toolbar, choose language/steps/speed/gap in Settings.
3. **Generate missing**: the queue works one line at a time and saves each line to disk
   immediately; you can stop anytime and resume later — valid lines are reused.
4. **Listen**: play from any line; playback chains through the following lines, waiting
   for generation if needed.
5. **Export MP3**: joins the valid lines with the configured pause.

## Architecture

```
frontend/src (React) ──HTTP /api──▶ backend/app/main.py (FastAPI)
                                      ├─ service.py    voices, projects, lines, export
                                      ├─ jobs.py       serial generation queue (snapshots)
                                      ├─ tts.py        model lifecycle, prompt-cache setting
                                      ├─ voice_pipeline.py  shared OmniVoice loading/inference
                                      ├─ audio.py      ffmpeg conversions, streaming merge
                                      ├─ gemini.py     transcription + normalization client
                                      ├─ storage_gc.py orphan sweep (startup + manual)
                                      ├─ db.py         SQLite schema/helpers
                                      └─ config.py     paths, secrets (backend only)
```

The same `voice_pipeline.py` is used by the web app and by `scripts/test_pipeline.py`,
so whatever you measure on the command line is the path the app actually runs.

## Project layout

| Path | Tracked by git? | Contents |
|---|---|---|
| `backend/`, `frontend/src/`, `scripts/`, launchers, `AGENTS.md` | yes | sources + AI installation guide |
| `frontend/package-lock.json` | yes | exact npm dependency versions |
| `.venv/` | no | Python environment created by setup (≈4.7 GB, mostly PyTorch) |
| `frontend/node_modules/`, `frontend/dist/` | no | created by `npm install` / `npm run build` |
| `models/OmniVoice/` | no | weights downloaded by setup (≈1.9 GB) |
| `data/` | no | SQLite DB, voice audio, project cache/exports, tmp scratch |
| `logs/` | no | server/download logs |
| `config.json` | no | secrets (see `config.example.json`) |
| `.installed.json` | no | install/update marker (completion time, git commit) |

A fresh clone is only ~0.3 MB — everything above is regenerated by `setup.ps1`.

## Development

```powershell
# Backend only (serves API + built frontend on 8610)
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8610

# Frontend dev server with hot reload (5173, proxies /api to 8610)
cd frontend; npm install; npm run dev

# Frontend production build (required by run.ps1)
cd frontend; npm run build

# Backend regression tests (stdlib unittest, no GPU or model needed, temp DB)
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Scripts

| Script | Purpose |
|---|---|
| `scripts/download_model.py` | download OmniVoice weights into `models\OmniVoice` (token optional) |
| `scripts/convert_fp16.py --in-place` | rewrite weights as float16 on disk, one time |
| `scripts/test_pipeline.py` | measure the real app pipeline: prompt creation vs cache hit, inference steps sweep, decode/write times (`--runs`, `--step-sweep`, `--reference-seconds`) |
| `scripts/legacy/` | historical float16-vs-float32 benchmarks from early development (not maintained; kept for reference) |

## Performance notes

- Weights are stored float16 (1,2 GB main model) while the audio tokenizer stays
  float32 — the configuration the app loads by default (`voice_pipeline.load_omnivoice`).
- Generation cost is dominated by `num_step` × text length. Measured on a GTX 1060 with
  a 13.7 s reference, a five-word sentence took ≈2.6 s at 8 steps, ≈5 s at 16, ≈7.5 s at
  24 and ≈10 s at 32; reference-prompt creation ≈1.8 s once per voice (then cached),
  text preparation ≈1–10 ms. The UI default remains 32 steps — lower it in Settings if
  you prefer speed and accept the quality trade-off after listening to both.
- Internal audio never leaves 24 kHz mono; resampling to 44.1 kHz happens only in the
  final MP3 encode (192 kbps requires MPEG-1 sample rates).
- Line audio is content-addressed, so re-generating a full project after touching a few
  lines only pays for the lines that changed.

## Troubleshooting

- **CUDA out of memory** — close other GPU users; the fp16 model takes ≈3 GB of VRAM.
- **`run.ps1` says the frontend is not built** — run `.\setup.ps1` or `npm run build`
  inside `frontend\`.
- **Model weights missing** — run `scripts\download_model.py` (no Hugging Face token needed).
- **ffmpeg not found** — install it, put it in `PATH`, or set `ffmpeg_path` in `config.json`.
- **`GET /v1/models 404` in the log** — that is not VoiceCloner: a local-LLM discovery
  probe (port 8000). VoiceCloner now defaults to 8610 to avoid it.
- **Old `GET /health 404` lines in old logs** — from a server started before the endpoint
  existed; restart to pick up the current build.

## Privacy & security

The server binds to `127.0.0.1` only. There is no account system because there is no
network exposure by design — don't publish the port. Secrets exist only in the
git-ignored `config.json` on the backend; the frontend can ask the backend to *set* the
Gemini key but can never read it back (status exposes only a boolean). Gemini calls send
only the reference audio (for transcription) or the script text (for normalization) you
explicitly submit.

## License

VoiceCloner (this repository's code) is licensed under the
**Creative Commons Attribution-NonCommercial 4.0 International License (CC BY-NC 4.0)** —
see [LICENSE](LICENSE). You may copy, redistribute and adapt it for **non-commercial**
purposes only, provided you give appropriate credit to **Aldo Benetti**.

The OmniVoice model weights are *not* part of this repository: they are downloaded from
Hugging Face (`k2-fsa/OmniVoice`) under their upstream author's terms.

## Credits

- [OmniVoice](https://github.com/k2-fsa/OmniVoice) by k2-fsa — the underlying TTS model
- Built with FastAPI, React, Vite, PyTorch and ffmpeg
