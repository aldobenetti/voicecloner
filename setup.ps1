<#
    Preparazione completa dell'ambiente di VoiceCloner.

    - crea .venv con Python 3.14 se manca
    - installa PyTorch 2.14.1 cu126 + dipendenze (requirements.txt)
    - verifica che la GPU supporti capability >= 6.1 (Pascal sm_61)
    - compila il frontend
    - scarica i pesi in models/OmniVoice (salvo -SkipModel)

    Uso:
        .\setup.ps1              (se rileva un'installazione completa esce subito)
        .\setup.ps1 -SkipModel   (salta il download dei pesi)
        .\setup.ps1 -Force       (reinstalla anche se l'installazione esiste)
    Per aggiornare un'installazione esistente usa .\update.ps1.
#>

param(
    [switch]$SkipModel,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

function Write-Step($text) {
    Write-Host ""
    Write-Host "== $text" -ForegroundColor Cyan
}

function Fail($text) {
    Write-Host "ERRORE: $text" -ForegroundColor Red
    exit 1
}

# --- Rilevamento installazione esistente -----------------------------------
# Installazione "completa" = venv Python 3.14 funzionante con torch
# importabile + frontend compilato + pesi presenti (o installazione marker
# con modello esplicitamente saltato). In quel caso setup non deve partire:
# gli aggiornamenti passano da update.ps1, la reinstallazione da -Force.
$python = Join-Path $root ".venv\Scripts\python.exe"
function Test-Python314($exe) {
    if (-not (Test-Path $exe)) { return $false }
    try { return ((& $exe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim() -eq "3.14") }
    catch { return $false }
}
function Test-CompleteInstall {
    if (-not (Test-Python314 $python)) { return $false }
    if (-not (Test-Path (Join-Path $root "frontend\dist\index.html"))) { return $false }
    $modelOk = $SkipModel -or (Test-Path (Join-Path $root "models\OmniVoice\model.safetensors"))
    $markerPath = Join-Path $root ".installed.json"
    if (Test-Path $markerPath) {
        try {
            $marker = Get-Content $markerPath -Raw | ConvertFrom-Json
            if ($marker.modelDownloaded -eq $false) { $modelOk = $true }
        } catch { }
    }
    if (-not $modelOk) { return $false }
    try { & $python -c "import torch" 2>$null | Out-Null; return ($LASTEXITCODE -eq 0) }
    catch { return $false }
}
if ((Test-CompleteInstall) -and -not $Force) {
    Write-Host "VoiceCloner risulta gia' installato in questa cartella (venv Python 3.14, frontend compilato, pesi presenti)." -ForegroundColor Green
    Write-Host "Setup non avviato: nessuna modifica effettuata."
    Write-Host "Per aggiornare:      .\update.ps1"
    Write-Host "Per reinstallare:   .\setup.ps1 -Force"
    exit 0
}
if ($Force) { Write-Host "Modalita' -Force: reinstallazione richiesta esplicitamente." -ForegroundColor Yellow }

Write-Step "Verifica strumenti"
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Creo la virtualenv con Python 3.14..."
    # Il progetto richiede esattamente Python 3.14 (wheel torch testate):
    # niente fallback silenziosi a versioni diverse.
    $created = $false
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        & py -3.14 -m venv .venv
        if (Test-Path $python) { $created = $true }
    }
    if (-not $created) {
        $base = Get-Command python -ErrorAction SilentlyContinue
        if ($base) {
            $baseVer = (& python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
            if ($baseVer -eq "3.14") {
                & python -m venv .venv
                if (Test-Path $python) { $created = $true }
            }
        }
    }
    if (-not $created) { Fail "Python 3.14 non trovato: installalo da python.org (con il launcher 'py') e riprova." }
}
$venvVer = (& $python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
if ($venvVer -ne "3.14") { Fail "La virtualenv esistente usa Python $venvVer, ma serve la 3.14: eliminala (cartella .venv) e riesegui setup.ps1." }

$node = Get-Command node -ErrorAction SilentlyContinue
$npm = Get-Command npm -ErrorAction SilentlyContinue
if (-not $node -or -not $npm) { Fail "Node.js e npm sono necessari per il frontend." }
$nodeVer = (& node --version).Trim().TrimStart('v')
$nodeMajor = [int]($nodeVer.Split('.')[0])
if ($nodeMajor -lt 20) { Fail "Node.js >= 20.19 richiesto (trovato $nodeVer): aggiornalo da nodejs.org." }
Write-Host "Python 3.14 OK - Node $nodeVer OK"

$ffmpeg = Get-Command ffmpeg -ErrorAction SilentlyContinue
if (-not $ffmpeg) {
    if (Test-Path "D:\ffmpeg\bin\ffmpeg.exe") {
        Write-Host "ffmpeg non nel PATH: userò D:\ffmpeg\bin\ffmpeg.exe" -ForegroundColor Yellow
    } else {
        Fail "ffmpeg non trovato. Installalo o indica il percorso in config.json (chiave ffmpeg_path)."
    }
}

Write-Step "Aggiorno pip"
& $python -m pip install --upgrade pip --quiet

Write-Step "Installo PyTorch 2.14.1 (CUDA 12.6)"
& $python -m pip install "torch==2.14.1+cu126" --index-url https://download.pytorch.org/whl/cu126
if ($LASTEXITCODE -ne 0) { Fail "Installazione di torch non riuscita." }

Write-Step "Installo le dipendenze"
# torchaudio arriva come dipendenza transitiva di omnivoice (requirements.txt):
# l'app non lo importa direttamente, quindi non va installato a parte.
& $python -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { Fail "Installazione delle dipendenze non riuscita." }

Write-Step "Verifica GPU"
& $python -c "import torch; assert torch.cuda.is_available(), 'CUDA non disponibile'; cc = torch.cuda.get_device_capability(0); print('GPU:', torch.cuda.get_device_name(0)); print('capability:', cc); assert cc >= (6, 1), 'GPU troppo vecchia: serve capability >= 6.1 (Pascal sm_61)'; print('GPU OK per i wheel cu126')"
if ($LASTEXITCODE -ne 0) { Fail "Verifica GPU non riuscita." }

Write-Step "Frontend"
Push-Location frontend
try {
    # Sempre: npm install è incrementale e riallinea node_modules a
    # package-lock.json anche quando la cartella esiste già.
    & npm install --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { Fail "npm install non riuscito." }
    & npm run build
    if ($LASTEXITCODE -ne 0) { Fail "Build del frontend non riuscita." }
} finally {
    Pop-Location
}

if (-not $SkipModel) {
    Write-Step "Download dei pesi OmniVoice in models/OmniVoice"
    $modelFile = Join-Path $root "models\OmniVoice\model.safetensors"
    if (Test-Path $modelFile) {
        Write-Host "Pesi già presenti: salto il download."
    } else {
        & $python scripts\download_model.py
        if ($LASTEXITCODE -ne 0) { Fail "Download del modello non riuscito." }
    }

    Write-Step "Conversione dei pesi in float16 (una volta sola)"
    & $python scripts\convert_fp16.py --in-place
    if ($LASTEXITCODE -ne 0) { Fail "Conversione float16 non riuscita." }
}

# Marker di installazione completata: usato da setup.ps1 (rilevamento
# "gia' installato") e update.ps1 (rilevamento file cambiati). Ignorato da git.
$gitCommit = $null
if (Get-Command git -ErrorAction SilentlyContinue) {
    $headOut = & git rev-parse --short HEAD 2>$null
    if ($LASTEXITCODE -eq 0) { $gitCommit = ($headOut | Select-Object -First 1).Trim() }
}
$marker = [ordered]@{
    completed_at    = (Get-Date).ToUniversalTime().ToString("o")
    python          = "3.14"
    node            = $nodeVer
    modelDownloaded = (Test-Path (Join-Path $root "models\OmniVoice\model.safetensors"))
    gitCommit       = $gitCommit
}
$marker | ConvertTo-Json | Set-Content -Path (Join-Path $root ".installed.json") -Encoding UTF8

Write-Step "Fatto"
Write-Host "Avvia l'app con:  .\run.ps1" -ForegroundColor Green
