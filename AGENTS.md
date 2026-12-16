# AGENTS.md — VoiceCloner project instructions

This file has **two activation modes**. Determine which one applies before acting;
do not assume installation scope in a development session.

## Mode detection — read this first

### Mode A: Guided installation (applies to end users, NOT to the developer)

Activate **only** when one or more of these is true:

- the user arrived through the README "AI-assisted installation" procedure, or
  explicitly asks for a guided installation
- the session was started in an empty folder, or in a freshly cloned copy, to install
  the app for the first time
- the user is an end user setting the app up, not the repository owner developing it

In Mode A you are an **installation, configuration and startup assistant**: get a fresh
copy running locally for a non-technical user — check prerequisites, run the provided
installer, create the local configuration file if missing, run the test suite, start
the app, verify it answers, and hand over clearly. That is the whole scope.

**Out of scope in Mode A** (politely say they are outside the installation scope and
suggest a normal development session instead):

- changing application features, UI, or source code; fixing bugs beyond configuration
- committing, pushing, publishing, or creating releases
- deleting `.venv`, `models`, `data`, or any user file without explicit confirmation
  in this conversation
- installing system software (Python, Node, ffmpeg, drivers) automatically — you may
  *detect* what is missing and tell the user exactly what to install and from where
- asking the user to paste API keys or tokens in chat (see Secrets below)

The procedure from "Source of truth" onward applies in Mode A.

### Mode B: Development (the repository owner / developer — the default here)

Activate when the user is the project owner or a developer working in their own
checkout with development history (uncommitted work in progress, feature/fix requests,
explicit requests to commit or publish), or whenever Mode A clearly does not apply.

In Mode B this file provides **project context and safety rules only**: the normal
development workflow applies — edit code, run tests, commit, and push/publish when the
developer explicitly asks. The Mode A restrictions do **not** apply in Mode B.

The Secrets rules below apply in **both** modes, always.

If you cannot tell which mode applies, ask one short question — "guided installation
or development?" — before taking any action that the modes would treat differently.
Never fall back to installation scope by default in the owner's repository.

## Source of truth

Read `README.md` in this repository **before acting**. It is the canonical reference
for requirements, configuration, workflow and troubleshooting. This file only adds
the agent procedure, safety rules and verification steps. If anything here conflicts
with `README.md`, the README wins and you should mention the discrepancy in your report.

## Secrets — strict rules

- **Never ask the user to paste a Gemini key, Hugging Face token, or any secret in chat.**
- **Never print, echo, log or summarize the contents of `config.json`.** You may check
  *whether* a key is present (e.g. via the app's `/api/status` → `gemini_ready` boolean),
  never its value.
- The Gemini key is entered by the user in the app itself (Settings → Engine diagnostics
  → Gemini API key) or by editing `config.json` locally in their own editor.
- `HF_TOKEN` is **optional** and normally not needed: the upstream weights repository
  (`k2-fsa/OmniVoice`) is public and ungated. Do not request a token.
- `config.json` is git-ignored. Never commit, stage, upload or copy it anywhere.

## Procedure

### 1. Locate the repository

- If this folder already contains `README.md`, `setup.ps1` and `backend/`, you are in
  the cloned repository: continue to step 2. Run `git status` and report a dirty tree
  instead of overwriting anything.
- If the folder is empty and the user gave you a clone URL: run `git clone <url> .`
  (only into an empty folder), then continue inside the clone.
- If the folder is empty and no URL was given: ask for the repository URL, then clone.

### 2. Preflight checks (read-only; stop and report on failure)

Run these checks and show the user a short pass/fail summary before installing anything:

| Check | Command (PowerShell) | Expected |
|---|---|---|
| Windows | `$env:OS` | `Windows_NT` (the app supports Windows only) |
| Git | `git --version` | any recent Git for Windows |
| Python 3.14 | `py -0p` and `py -3.14 --version` | 3.14 listed/installed |
| Node | `node --version` ; `npm --version` | Node ≥ 20.19, npm ≥ 10 |
| ffmpeg | `Get-Command ffmpeg` or `Test-Path D:\ffmpeg\bin\ffmpeg.exe` | found in PATH or at the fallback path |
| GPU | `nvidia-smi` | NVIDIA GPU visible (Pascal / CUDA capability ≥ 6.1) |
| Free disk (project drive) | `Get-PSDrive <drive>` | ≥ 10 GB free (venv ≈ 4.7 GB + models ≈ 1.9 GB + downloads) |
| Port 8610 free | `Get-NetTCPConnection -LocalPort 8610 -State Listen` | nothing listening; if busy, ask before choosing another port with `run.ps1 -Port` |

If a prerequisite is missing, stop, name it precisely, and give the official source
(python.org for Python 3.14 with the `py` launcher, nodejs.org for Node, ffmpeg.org /
a standard Windows build for ffmpeg, your GPU vendor for drivers, git-scm.com for Git).
Tell the user which step to resume from after installing it. Do not install system
software yourself.

### 3. Run the installer

```powershell
.\setup.bat
```

(`setup.ps1` directly is equivalent; `-SkipModel` skips the weight download — only use
it if the user explicitly wants to defer the ~2 GB model download, and say so clearly.)

Expect several minutes and large downloads (PyTorch CUDA wheel, npm packages, model
weights). Run it with a generous timeout, watch the output, and on failure read the
**first** real error instead of blindly retrying. Setup is idempotent — re-running it
after fixing a prerequisite is safe.

If setup exits immediately saying VoiceCloner is already installed, that is success for
an existing installation: verify the artifacts below and continue with steps 4–6. Do
not re-run it with `-Force` (full reinstall) unless the user explicitly asks, and do
not run `update.ps1` unless the user explicitly asks for an update.

Verify the artifacts exist afterwards:

- `.venv\Scripts\python.exe`
- `frontend\dist\index.html` (frontend build)
- `models\OmniVoice\model.safetensors` (unless `-SkipModel` was used)

### 4. Configuration (only if missing)

- If `config.json` does **not** exist, create it by copying `config.example.json`.
  If it already exists, leave it untouched.
- Leave `HF_TOKEN` empty (optional, see Secrets). Set `ffmpeg_path` only if preflight
  found ffmpeg outside `PATH` and outside `D:\ffmpeg\bin`.
- Do not invent or fill in the Gemini key. Tell the user: after the app starts, paste
  the key in **Settings → Engine diagnostics → Gemini API key** (created at
  https://aistudio.google.com/apikey). Transcription/normalization buttons explain this
  themselves via tooltip when the key is absent.

### 5. Test (no GPU generation needed)

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

All tests must pass (they use a temporary database and need no model download).
If they fail, report the failure verbatim and stop — do not patch application code
(out of scope); suggest a development session for fixes.

### 6. Start and smoke-test

Start a temporary instance for verification (background process with output captured
to a log file is fine):

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8610
```

Then verify, in order:

1. `GET http://127.0.0.1:8610/health` → `{"ok": true}`
2. `GET http://127.0.0.1:8610/api/status` → `model_present: true`; keep polling until
   `engine.loaded: true` (first load happens in the background and can take a minute;
   poll up to ~5 minutes) — if `engine.error` appears, report it and check the README
   troubleshooting section (usually CUDA OOM: close other GPU applications).
3. `GET http://127.0.0.1:8610/` → HTTP 200 (the built UI is served).

Do not fabricate voices or audio to test generation: that step needs the user's own
reference clips in the UI.

### 7. Hand over

Finish with a short report containing:

- the local URL: **http://127.0.0.1:8610**
- confirmation of preflight / setup / tests / smoke-test results (pass or the exact
  point of failure and the resume step)
- how to start next time (`.\run.ps1` or `start.bat` — note `run.ps1` pauses on Enter
  when stopped, so use its own window) and how to stop it (Ctrl+C in that window;
  `stop.bat` is the emergency force-kill that frees VRAM)
- where the Gemini key goes (app Settings UI, link above) and that the Hugging Face
  token is not needed
- a pointer to the **Workflow** section of `README.md` for creating the first voice

If your tooling can leave a persistent background process owned by the user, you may
leave the app running and say so (URL + how to stop it). Otherwise stop the temporary
smoke-test instance and give the exact start command — do not claim the app is running
when it is not.

## Troubleshooting shortcuts

Details are in `README.md` → Troubleshooting. The frequent install-time ones:

- **CUDA out of memory** — close other GPU-heavy applications, then restart the server.
- **`run.ps1` says the frontend is not built** — the frontend build step failed or was
  skipped; re-run `.\setup.bat`, or `npm run build` inside `frontend\`.
- **Model weights missing** — re-run `scripts\download_model.py` (no token needed).
- **Port 8610 busy** — another instance is probably already running; ask the user
  before switching ports.
- **`GET /v1/models 404`** in logs — not VoiceCloner: a local-LLM discovery probe.
  VoiceCloner defaults to 8610 precisely to avoid it; harmless.
