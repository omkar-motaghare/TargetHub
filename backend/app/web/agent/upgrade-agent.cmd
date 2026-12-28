@echo off
setlocal

fltmc >nul 2>&1
if errorlevel 1 (
  echo Requesting Administrator approval...
  powershell.exe -NoProfile -Command "try { Start-Process -FilePath '%ComSpec%' -Verb RunAs -WindowStyle Normal -ArgumentList '/k', 'call', '\"%~f0\"' } catch { Write-Error $_; pause; exit 1 }"
  exit /b 0
)

set "HUB_URL=http://10.91.123.145:5051"
set "SCRIPT_PATH=%TEMP%\targethub-agent-upgrade.ps1"
set "CURL_PATH=%SystemRoot%\System32\curl.exe"

echo Downloading the TargetHub Agent upgrader...
"%CURL_PATH%" --noproxy "*" -fSLo "%SCRIPT_PATH%" "%HUB_URL%/web/agent/upgrade.ps1"
if errorlevel 1 (
  echo ERROR: Could not download the upgrader from %HUB_URL%.
  pause
  exit /b 1
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_PATH%"
set "RESULT=%ERRORLEVEL%"
del /q "%SCRIPT_PATH%" >nul 2>&1

if not "%RESULT%"=="0" (
  echo.
  echo Agent upgrade failed with exit code %RESULT%.
  echo If no detailed error appeared above, inspect:
  echo   %TEMP%\targethub-agent-upgrade.log
  pause
  exit /b %RESULT%
)

echo.
echo TargetHub Agent upgrade completed.
pause
exit /b 0
