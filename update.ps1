<#
    Aggiornamento sicuro di un'installazione VoiceCloner esistente.

    - Aggiorna il codice con git pull --ff-only (mai merge: se il branch
      locale non e' fast-forward, si ferma e non tocca nulla).
    - NON tocca mai config.json, data/ (DB, voci, progetti, cache) ne' models/.
    - Reinstalla le dipendenze Python solo se requirements.txt e' cambiato.
    - Ricompila il frontend solo se i sorgenti sono cambiati, costruendo in
      una cartella temporanea e sostituendo dist/ solo a build riuscita
      (una build fallita lascia l'installazione precedente intatta).
    - Si rifiuta di partire con working tree sporco o server attivo sulla
      porta 8610 (salvo -Force): prima commita/stash e ferma il server.

    Uso:
        .\update.ps1            aggiorna dal remote (origin/main)
        .\update.ps1 -SkipPull  aggiorna dai file locali correnti, senza git pull
        .\update.ps1 -Force     ignora i controlli (tree sporco / server attivo)

    Per l'installazione iniziale usa .\setup.ps1.
#>

param(
    [switch]$SkipPull,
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

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Fail "Installazione non trovata (manca .venv): esegui prima .\setup.ps1."
}
$venvVer = (& $python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
if ($venvVer -ne "3.14") { Fail "La virtualenv usa Python $venvVer, ma serve la 3.14: riesegui .\setup.ps1 -Force." }

$markerPath = Join-Path $root ".installed.json"
$marker = $null
if (Test-Path $markerPath) {
    try { $marker = Get-Content $markerPath -Raw | ConvertFrom-Json } catch { $marker = $null }
}
$distIndex = Join-Path $root "frontend\dist\index.html"

# --- Controlli di sicurezza -------------------------------------------------
if (-not $Force) {
    $listener = Get-NetTCPConnection -LocalPort 8610 -State Listen -ErrorAction SilentlyContinue
    if ($listener) {
        Fail "Il server e' in ascolto sulla porta 8610: fermalo (Ctrl+C nella sua finestra) e riprova, oppure usa -Force."
    }
}

# --- Aggiornamento codice ---------------------------------------------------
$depsChanged = $null   # $null = da decidere con mtime/marker
$frontendChanged = $null
$oldHead = $null
$newHead = $null

if (-not $SkipPull) {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Fail "git non trovato nel PATH: installa Git for Windows o usa -SkipPull." }
    & git rev-parse --is-inside-work-tree 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail "Questa cartella non e' un repository git (usa -SkipPull per aggiornare dai file locali)." }
    & git remote get-url origin 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail "Nessun remote 'origin' configurato: aggiungilo (git remote add origin <url>) o usa -SkipPull." }

    $dirty = & git status --porcelain --untracked-files=no
    if ($dirty) {
        Fail "Working tree con modifiche non committate ai file tracciati: committale o stashale, poi riprova. Con -SkipPull aggiorni dai file locali correnti (incluse le modifiche)."
    }

    $oldHead = (& git rev-parse HEAD).Trim()
    Write-Step "Aggiorno il codice (git pull --ff-only origin main)"
    & git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { Fail "Pull non fast-forward: il branch locale e' divergente o il remote non e' raggiungibile. Nessuna modifica locale e' stata fatta oltre l'eventuale fetch." }
    $newHead = (& git rev-parse HEAD).Trim()

    if ($oldHead -ne $newHead) {
        $changedPaths = & git diff --name-only $oldHead $newHead
        $depsChanged = [bool]($changedPaths | Where-Object { $_ -eq "requirements.txt" })
        $frontendChanged = [bool]($changedPaths | Where-Object { $_ -like "frontend/*" })
        Write-Host "Codice aggiornato: $oldHead -> $newHead"
    } else {
        Write-Host "Codice gia' aggiornato (HEAD invariato: $newHead)"
        $depsChanged = $false
        $frontendChanged = $false
    }
} else {
    Write-Host "Modalita' -SkipPull: nessun git pull, aggiorno dai file locali correnti."
}

# --- Dipendenze Python (solo se requirements.txt e' cambiato) ---------------
if ($null -eq $depsChanged) {
    $reqFile = Join-Path $root "requirements.txt"
    $depsChanged = -not $marker -or ((Get-Item $reqFile).LastWriteTime -gt (Get-Item $markerPath).LastWriteTime)
}
if ($depsChanged) {
    Write-Step "Aggiorno le dipendenze Python (requirements.txt cambiato)"
    & $python -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { Fail "pip install fallita: installazione lasciata com'era a livello di codice; correggi l'errore di rete/indice e riesegui .\update.ps1." }
} else {
    Write-Host "Dipendenze Python invariate: salto pip install."
}

# --- Frontend (solo se sorgenti cambiati; build atomica) --------------------
if ($null -eq $frontendChanged) {
    if (-not (Test-Path $distIndex)) {
        $frontendChanged = $true
    } else {
        $distTime = (Get-Item $distIndex).LastWriteTime
        $srcFiles = @()
        $srcDir = Join-Path $root "frontend\src"
        if (Test-Path $srcDir) { $srcFiles += Get-ChildItem $srcDir -Recurse -File }
        foreach ($name in @("package.json", "package-lock.json", "vite.config.ts", "tsconfig.json", "index.html")) {
            $candidate = Join-Path (Join-Path $root "frontend") $name
            if (Test-Path $candidate) { $srcFiles += Get-Item $candidate }
        }
        $frontendChanged = [bool]($srcFiles | Where-Object { $_.LastWriteTime -gt $distTime })
    }
}
if (-not (Test-Path $distIndex)) { $frontendChanged = $true }

if ($frontendChanged) {
    $node = Get-Command node -ErrorAction SilentlyContinue
    $npm = Get-Command npm -ErrorAction SilentlyContinue
    if (-not $node -or -not $npm) { Fail "Node.js/npm non trovati ma il frontend va ricompilato: installa Node >= 20.19 e riprova." }

    Write-Step "Ricompilo il frontend (build temporanea, swap solo a successo)"
    $frontendDir = Join-Path $root "frontend"
    $distDir = Join-Path $frontendDir "dist"
    $tmpDist = Join-Path $frontendDir "dist.new"
    if (Test-Path $tmpDist) { Remove-Item $tmpDist -Recurse -Force }
    $buildOk = $true
    Push-Location $frontendDir
    try {
        & npm install --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { $buildOk = $false }
        if ($buildOk) {
            & (Join-Path $frontendDir "node_modules\.bin\tsc.cmd") --noEmit
            if ($LASTEXITCODE -ne 0) { $buildOk = $false }
        }
        if ($buildOk) {
            & (Join-Path $frontendDir "node_modules\.bin\vite.cmd") build --outDir dist.new --emptyOutDir
            if ($LASTEXITCODE -ne 0) { $buildOk = $false }
        }
    } finally {
        Pop-Location
    }
    if (-not $buildOk) {
        if (Test-Path $tmpDist) { Remove-Item $tmpDist -Recurse -Force }
        Fail "Build del frontend fallita: dist/ precedente lasciata intatta. Correggi l'errore e riesegui .\update.ps1."
    }

    $backupDist = Join-Path $frontendDir ("dist.old-" + (Get-Date -Format "yyyyMMddHHmmss"))
    $hadDist = Test-Path $distDir
    if ($hadDist) { Move-Item $distDir $backupDist }
    try {
        Move-Item $tmpDist $distDir
    } catch {
        if ($hadDist -and -not (Test-Path $distDir)) { Move-Item $backupDist $distDir }
        Fail "Sostituzione di dist/ fallita: la versione precedente e' stata ripristinata."
    }
    if (Test-Path $backupDist) { Remove-Item $backupDist -Recurse -Force }
    Write-Host "Frontend aggiornato."
} else {
    Write-Host "Frontend invariato: salto la ricompilazione."
}

# --- Marker di aggiornamento completato -------------------------------------
$gitCommit = $null
if (Get-Command git -ErrorAction SilentlyContinue) {
    $headOut = & git rev-parse --short HEAD 2>$null
    if ($LASTEXITCODE -eq 0) { $gitCommit = ($headOut | Select-Object -First 1).Trim() }
}
$nodeVer = $null
if (Get-Command node -ErrorAction SilentlyContinue) { $nodeVer = (& node --version).Trim().TrimStart('v') }
$marker = [ordered]@{
    completed_at    = (Get-Date).ToUniversalTime().ToString("o")
    python          = "3.14"
    node            = $nodeVer
    modelDownloaded = (Test-Path (Join-Path $root "models\OmniVoice\model.safetensors"))
    gitCommit       = $gitCommit
}
$marker | ConvertTo-Json | Set-Content -Path $markerPath -Encoding UTF8

Write-Step "Update completato"
Write-Host "config.json, data/ e models/ non sono stati toccati."
Write-Host "Avvia l'app con:  .\run.ps1" -ForegroundColor Green
