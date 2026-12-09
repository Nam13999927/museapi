@echo off
setlocal
set "REPO_DIR=%~dp0.."
set /p ACC_LABEL="Nhap nhan tai khoan (Enter de bo qua, vd: acc-1): "

set "ENV_FILE=%LOCALAPPDATA%\museapi\.env"
if not exist "%ENV_FILE%" set "ENV_FILE=%REPO_DIR%\.env"

set "M2A_KEY="
if exist "%ENV_FILE%" (
  for /f "usebackq tokens=1,* delims==" %%a in ("%ENV_FILE%") do (
    if /I "%%a"=="MUSE2API_KEY" set "M2A_KEY=%%b"
  )
)

set "M2A_PORT=18610"
if exist "%ENV_FILE%" (
  for /f "usebackq tokens=1,* delims==" %%a in ("%ENV_FILE%") do (
    if /I "%%a"=="MUSE2API_PORT" if not "%%b"=="" set "M2A_PORT=%%b"
  )
)

set "PY_EXE=%LOCALAPPDATA%\museapi\venv\Scripts\python.exe"
if not exist "%PY_EXE%" set "PY_EXE=python"

if "%M2A_KEY%"=="" (
  echo [!] Khong tim thay MUSE2API_KEY trong %ENV_FILE%
  echo [*] Hay mo MuseAPI it nhat 1 lan de he thong tu tao API Key, roi chay lai.
  pause
  exit /b 1
)

set "MUSE2API_KEY=%M2A_KEY%"
set "M2A_KEY="

echo [*] Dang mo cua so Chrome doc lap de dang nhap muse.ai...
echo [*] Sau khi vao duoc giao dien chat, cookie se tu dong nap vao http://127.0.0.1:%M2A_PORT%
if "%ACC_LABEL%"=="" (
  "%PY_EXE%" "%REPO_DIR%\tools\get_muse_cookie.py" --base "http://127.0.0.1:%M2A_PORT%"
) else (
  "%PY_EXE%" "%REPO_DIR%\tools\get_muse_cookie.py" --base "http://127.0.0.1:%M2A_PORT%" --label "%ACC_LABEL%"
)
set "MUSE2API_KEY="
pause
