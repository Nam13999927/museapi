@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup-win-native.ps1"
set "EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%EXIT_CODE%"=="0" (
  echo [!] Cai dat gap loi (ma %EXIT_CODE%). Vui long kiem tra thong bao o tren.
) else (
  echo [*] Hoan tat! Ban co the mo MuseAPI bang bieu tuong ngoai Desktop.
)
pause
exit /b %EXIT_CODE%
