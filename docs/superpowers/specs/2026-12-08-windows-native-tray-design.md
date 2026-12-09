# Design: Windows-Native MuseAPI with On-Demand Desktop Shortcut, Muse Icon & System Tray

Date: 2026-12-08
Status: Approved

## 1. Intent & Why
- **Goal:** Move MuseAPI from an always-on WSL2 background service to an **on-demand Windows-native local gateway** launched via a single Desktop shortcut (`MuseAPI`), managed through a **Windows System Tray icon**, using **Muse's official icon** for both the Desktop shortcut and System Tray.
- **Why:**
  - Eliminate permanent `VmmemWSL` background RAM usage (~500 MB–1.5 GB) on every Windows boot when MuseAPI is not being used.
  - Only consume memory while the user explicitly starts MuseAPI, and reclaim **100% of server + headless Chrome RAM** when exiting from the System Tray.
  - Keep existing API Key (`m2a_...`), accounts, Gmail IMAP auto-login configs, and Codex/Claude Code client compatibility (`http://127.0.0.1:18610/v1`) working seamlessly from both Windows and WSL2.

## 2. Goals, Non-Goals & Anti-Goals
- **Goals:**
  - Single Desktop shortcut (`MuseAPI.lnk`) using Muse's official icon that starts `uvicorn` silently (`pythonw.exe`, zero console window), waits until `/healthz` responds `200`, and automatically opens `http://127.0.0.1:18610/` in the default browser.
  - Single-instance behavior: clicking the Desktop shortcut while MuseAPI is already running immediately opens `http://127.0.0.1:18610/` instead of spawning a duplicate server.
  - System Tray icon (`pystray` + `Pillow`, rendered from Muse's official icon with status badge) with context menu:
    - **Mở trang quản trị (127.0.0.1:18610)** (also default click action)
    - **Khởi động lại server**
    - **Xem file log**
    - **Thoát & tắt hoàn toàn** (gracefully stops `uvicorn` and terminates only MuseAPI's own child process tree / headless Chrome instance).
  - Full migration of existing runtime state from WSL (`~/.local/share/museapi`) to Windows (`%LOCALAPPDATA%\museapi`), keeping all accounts, Gmail IMAP credentials, media, and API key intact.
  - Remove WSL auto-start (`MuseAPI-AutoStart.lnk`) and stop/disable `museapi.service` in WSL.
  - Enable `networkingMode=mirrored` in `%USERPROFILE%\.wslconfig` so tools inside WSL2 can still call `http://127.0.0.1:18610/v1` whenever MuseAPI is running on Windows.
- **Non-Goals:**
  - Running 24/7 keep-alive while MuseAPI is exited.
  - Bundling a standalone `.exe` via PyInstaller.
  - Exposing MuseAPI to LAN (`host` remains strictly `127.0.0.1`).
- **Anti-Goals:**
  - Never kill or interfere with the user's personal Google Chrome / Edge windows or profiles.
  - Never flash a black console window when launching from Desktop or spawning headless Chrome.
  - Never leak secrets (`MUSE2API_KEY`, `app_password`, cookies, emails) into logs, console output, or git.

## 3. Constraints
- OS: Windows 11 (build `10.0.26300.0`), Python `3.12.10`, Google Chrome installed at `C:\Program Files\Google\Chrome\Application\chrome.exe`.
- Repo stays at `<repo-dir>`; runtime data and venv MUST live outside git (`%LOCALAPPDATA%\museapi` and `%LOCALAPPDATA%\museapi\venv`).
- Existing 56 pytest tests must remain passing.

## 4. Approaches Considered
1. **Approach 1 (Selected): Python System Tray launcher (`pythonw.exe` + `pystray` + `Pillow`)**
   - Lightest tray RAM (~25 MB), 100% Python consistent with codebase, native UTF-8 Vietnamese menu labels, no `.vbs` wrapper needed, testable. Requires 2 small extra packages (`pystray`, `Pillow`).
2. **Approach 2: PowerShell WinForms NotifyIcon + `.vbs` wrapper**
   - Zero extra GUI packages, but PowerShell 5.1 uses ~50–60 MB RAM, requires `.vbs` wrapper, and splits logic across PS1 + VBS + Python.
3. **Approach 3: Keep WSL2 server, toggle WSL via Windows shortcut**
   - Defeats the core goal because running MuseAPI still starts `VmmemWSL` (~500 MB–1.5 GB RAM).

## 5. Architecture & Key Decisions
- **Directory Layout (Windows):**
  - Code: `<repo-dir>`
  - Runtime home (`MUSE2API_HOME`): `%LOCALAPPDATA%\museapi` (`.env`, `data/`, `logs/museapi.log`, `museapi.ico`)
  - Virtualenv: `%LOCALAPPDATA%\museapi\venv` (`requirements.txt` + `pystray` + `Pillow`)
  - Headless Chrome profile (`MUSE2API_PROFILE_ROOT`): `%LOCALAPPDATA%\museapi\profiles`
- **Windows Hardening in Core Code:**
  - `engine.py`: On `os.name == "nt"`, pass `creationflags=subprocess.CREATE_NO_WINDOW` when launching Chrome; in `_reap_proc`, use `taskkill /PID <pid> /T /F` fallback so child Chrome processes are never orphaned.
  - `config.py`: On `os.name == "nt"`, default `extra_path` to `""` instead of `"/snap/bin"` and include `%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe`.
- **Tray Launcher (`scripts/museapi_tray.py`):**
  - Win32 Named Mutex (`Local\MuseAPI_Tray_SingleInstance_18610`) + Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) on the child `uvicorn` process.
  - Fetches & embeds Muse's official icon (`assets/muse.png` & `assets/muse.ico`) via `scripts/fetch_muse_icon.py`.
- **One-Time Setup & Migration Script (`scripts/setup-win-native.ps1`):**
  - Creates venv, installs deps, fetches Muse icon, migrates WSL `~/.local/share/museapi` to `%LOCALAPPDATA%\museapi`, removes `MuseAPI-AutoStart.lnk`, disables `museapi.service`, sets `networkingMode=mirrored` in `.wslconfig`, and creates Desktop shortcut `MuseAPI.lnk`.
