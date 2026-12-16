<#
    Avvia VoiceCloner su http://127.0.0.1:8610

    Uso:
        .\run.ps1
        .\run.ps1 -Port 8080 -NoBrowser
#>

param(
    [int]$Port = 8610,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
chcp 65001 > $null
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$exitCode = 0
$browserJob = $null

try {
    $python = Join-Path $root ".venv\Scripts\python.exe"
    if (-not (Test-Path $python)) {
        throw "Virtualenv mancante: esegui prima .\setup.ps1"
    }

    if (-not (Test-Path (Join-Path $root "frontend\dist\index.html"))) {
        throw "Frontend non compilato: esegui setup.ps1 (oppure 'npm run build' in frontend)."
    }

    if ($Port -lt 1 -or $Port -gt 65535) {
        throw "Port must be between 1 and 65535."
    }

    if (-not (Test-Path (Join-Path $root "models\OmniVoice\model.safetensors"))) {
        Write-Host "AVVISO: pesi modello mancanti in models\OmniVoice." -ForegroundColor Yellow
    }

    $url = "http://127.0.0.1:$Port"
    $Host.UI.RawUI.WindowTitle = "VoiceCloner - $url"
    Write-Host "VoiceCloner in avvio su $url" -ForegroundColor Cyan

    if (-not $NoBrowser) {
        $browserJob = Start-Job -ArgumentList $url -ScriptBlock {
            param($address)
            $healthUrl = "$address/health"
            $deadline = (Get-Date).AddSeconds(30)
            while ((Get-Date) -lt $deadline) {
                try {
                    $response = Invoke-WebRequest -Uri $healthUrl -UseBasicParsing -TimeoutSec 1
                    if ($response.StatusCode -eq 200) {
                        Start-Process $address
                        return
                    }
                }
                catch {
                    Start-Sleep -Seconds 1
                }
            }
        }
    }

    # Windows PowerShell 5 treats a native program's stderr as an error record,
    # even with 2>&1. Let cmd merge Uvicorn's streams before PowerShell receives them.
    $command = '"{0}" -m uvicorn backend.app.main:app --host 127.0.0.1 --port {1} 2>&1' -f $python, $Port
    & $env:ComSpec /d /s /c $command | ForEach-Object { Write-Host $_ }
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) {
        throw "Server exited with code $exitCode."
    }
}
catch {
    if ($exitCode -eq 0) { $exitCode = 1 }
    Write-Host "ERRORE: $_" -ForegroundColor Red
}
finally {
    if ($null -ne $browserJob) {
        Stop-Job -Job $browserJob -ErrorAction SilentlyContinue
        Remove-Job -Job $browserJob -Force -ErrorAction SilentlyContinue
    }
    Write-Host "SERVER FERMATO. Premi Invio per chiudere questa finestra."
    Read-Host | Out-Null
}

exit $exitCode
