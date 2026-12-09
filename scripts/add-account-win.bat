@echo off
setlocal
set "REPO_DIR=%~dp0.."
set "MUSE_HOME=%MUSE2API_HOME%"
if "%MUSE_HOME%"=="" set "MUSE_HOME=%LOCALAPPDATA%\museapi"

set "ENV_FILE=%MUSE_HOME%\.env"
if not exist "%ENV_FILE%" set "ENV_FILE=%REPO_DIR%\.env"

set "PY_EXE=%MUSE_HOME%\venv\Scripts\python.exe"
if not exist "%PY_EXE%" set "PY_EXE=python"

set "M2A_KEY="
set "M2A_PORT=18610"
if exist "%ENV_FILE%" (
  for /f "usebackq delims=" %%k in (`"%PY_EXE%" -c "import sys; p=sys.argv[1]; kv={}; [kv.setdefault(l.strip().lstrip('\ufeff').split('=',1)[0].strip(), l.strip().split('=',1)[1].strip().strip('\"''')) for l in open(p, encoding='utf-8-sig', errors='ignore') if l.strip() and not l.strip().startswith('#') and '=' in l]; print(kv.get('MUSE2API_KEY',''))" "%ENV_FILE%"`) do set "M2A_KEY=%%k"
  for /f "usebackq delims=" %%p in (`"%PY_EXE%" -c "import sys; p=sys.argv[1]; kv={}; [kv.setdefault(l.strip().lstrip('\ufeff').split('=',1)[0].strip(), l.strip().split('=',1)[1].strip().strip('\"''')) for l in open(p, encoding='utf-8-sig', errors='ignore') if l.strip() and not l.strip().startswith('#') and '=' in l]; print(kv.get('MUSE2API_PORT','18610') or '18610')" "%ENV_FILE%"`) do set "M2A_PORT=%%p"
)

if "%M2A_KEY%"=="" (
  echo [!] Khong tim thay MUSE2API_KEY trong %ENV_FILE%
  echo [*] Hay mo MuseAPI it nhat 1 lan de he thong tu tao API Key, roi chay lai.
  pause
  exit /b 1
)

set /p ACC_LABEL="Nhap nhan tai khoan (Enter de bo qua, vd: acc-1): "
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
