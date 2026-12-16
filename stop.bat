@echo off
chcp 65001 >nul
setlocal

:: ---------------------------------------------------------------------------
:: VoiceCloner - arresto di emergenza
:: Uccide i processi python di VoiceCloner rimasti in esecuzione (server,
:: download modello, benchmark). Usalo se il server si e' incastrato o se
:: te ne sei dimenticato e vuoi essere sicuro che la VRAM sia libera.
:: ---------------------------------------------------------------------------

echo Arresto processi VoiceCloner...
powershell -NoProfile -Command "Get-Process python -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*voicecloner*' } | Stop-Process -Force"
if %ERRORLEVEL% equ 0 (
    echo Fatto. Nessun processo python di VoiceCloner dovrebbe essere in esecuzione.
) else (
    echo Nessun processo trovato o errore durante l'arresto.
)
echo.
pause

endlocal
