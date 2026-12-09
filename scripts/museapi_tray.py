#!/usr/bin/env python3
"""Windows System Tray launcher for MuseAPI Local Gateway (runs hidden via pythonw.exe)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import quote
import webbrowser

from PIL import Image, ImageDraw
import pystray
import requests

REPO_DIR = Path(__file__).resolve().parents[1]
ASSETS_PNG = REPO_DIR / "assets" / "muse.png"
ASSETS_ICO = REPO_DIR / "assets" / "muse.ico"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18610
MUTEX_NAME = "Local\\MuseAPI_Tray_SingleInstance_18610"
ERROR_ALREADY_EXISTS = 183
MAX_LOG_BYTES = 5 * 1024 * 1024

STATUS_COLORS = {
    "starting": (245, 158, 11, 255),   # Amber
    "running": (34, 197, 94, 255),     # Green
    "error": (239, 68, 68, 255),       # Red
}


def default_muse_home() -> Path:
    env_home = os.environ.get("MUSE2API_HOME", "").strip()
    if env_home:
        return Path(env_home)
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        return Path(local_app) / "museapi"
    return Path.home() / ".local" / "share" / "museapi"


def read_port_from_env(muse_home: Path, default: int = DEFAULT_PORT) -> int:
    env_port = os.environ.get("MUSE2API_PORT", "").strip()
    if env_port.isdigit():
        return int(env_port)
    env_file = muse_home / ".env"
    if env_file.is_file():
        try:
            for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                if k.strip() == "MUSE2API_PORT":
                    val = v.strip().strip("'\"")
                    if val.isdigit():
                        return int(val)
        except OSError:
            pass
    return default


def read_api_key_from_env(muse_home: Path) -> str:
    env_file = muse_home / ".env"
    if env_file.is_file():
        try:
            for line in env_file.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                if k.strip().lstrip("\ufeff") == "MUSE2API_KEY":
                    return v.strip().strip("'\"")
        except OSError:
            pass
    return os.environ.get("MUSE2API_KEY", "").strip()


def build_admin_url(host: str, port: int, api_key: str = "") -> str:
    base = f"http://{host}:{port}/"
    key = (api_key or "").strip()
    if key:
        return f"{base}#key={quote(key, safe='')}"
    return base


def copy_to_clipboard(text: str) -> bool:
    if not text:
        return False
    try:
        if os.name == "nt":
            res = subprocess.run(
                ["clip"],
                input=text.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=3,
            )
            return res.returncode == 0
        if sys.platform == "darwin":
            res = subprocess.run(["pbcopy"], input=text.encode("utf-8"), timeout=3)
            return res.returncode == 0
        for cmd in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
            try:
                res = subprocess.run(cmd, input=text.encode("utf-8"), timeout=3)
                if res.returncode == 0:
                    return True
            except FileNotFoundError:
                continue
    except Exception:
        pass
    return False


def build_server_env(muse_home: Path, profile_root: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    if (muse_home / ".env").is_file():
        env.pop("MUSE2API_KEY", None)
    env["MUSE2API_HOME"] = str(muse_home)
    env["MUSE2API_PROFILE_ROOT"] = str(profile_root or (muse_home / "profiles"))
    env["MUSE2API_AUTO_UPDATE"] = "0"
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def build_tray_image(status: str = "starting", icon_path: Path | None = None) -> Image.Image:
    """Render a 64x64 RGBA tray icon from Muse's icon with a subtle status badge."""
    size = 64
    base: Image.Image | None = None
    candidates = [p for p in (icon_path, ASSETS_PNG, ASSETS_ICO) if p is not None]
    for p in candidates:
        if p.is_file():
            try:
                with Image.open(p) as im:
                    base = im.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
                break
            except Exception:
                base = None

    if base is None:
        base = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(base)
        d.rounded_rectangle((4, 4, size - 4, size - 4), radius=14, fill=(17, 24, 39, 255), outline=(45, 212, 191, 255), width=3)
        d.line([(16, 46), (16, 18), (32, 35), (48, 18), (48, 46)], fill=(45, 212, 191, 255), width=6, joint="curve")

    dot_color = STATUS_COLORS.get(status, STATUS_COLORS["starting"])
    draw = ImageDraw.Draw(base)
    # Dark outer ring + colored status dot at bottom-right
    draw.ellipse((42, 42, 62, 62), fill=(15, 23, 42, 255))
    draw.ellipse((45, 45, 59, 59), fill=dot_color)
    return base


def _win_kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


def acquire_single_instance_mutex(name: str = MUTEX_NAME):
    """Acquire a named Win32 mutex; return None if another tray instance already holds it."""
    if os.name != "nt":
        return object()
    kernel32 = _win_kernel32()
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def _create_kill_on_close_job():
    if os.name != "nt":
        return None
    try:
        kernel32 = _win_kernel32()
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(f, ctypes.c_uint64) for f in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(job)
            return None
        return job
    except Exception:
        return None


def _assign_proc_to_job(job, proc) -> None:
    if not job or not proc or os.name != "nt":
        return
    try:
        handle = getattr(proc, "_handle", None)
        if handle:
            _win_kernel32().AssignProcessToJobObject(job, int(handle))
    except Exception:
        pass


class MuseServerController:
    """Manages the local uvicorn server subprocess and its child process tree."""

    def __init__(
        self,
        *,
        repo_dir: Path = REPO_DIR,
        muse_home: Path | None = None,
        python_exe: str | None = None,
        host: str = DEFAULT_HOST,
        port: int | None = None,
    ):
        self.repo_dir = Path(repo_dir)
        self.muse_home = Path(muse_home) if muse_home else default_muse_home()
        self.host = host
        self.port = port if port is not None else read_port_from_env(self.muse_home)
        self.python_exe = python_exe or self._default_python()
        self.log_path = self.muse_home / "logs" / "museapi.log"
        self.proc: subprocess.Popen | None = None
        self._log_file = None
        self._job = _create_kill_on_close_job()
        self._lock = threading.Lock()

    def _default_python(self) -> str:
        exe = Path(sys.executable)
        if os.name == "nt" and exe.name.lower() == "pythonw.exe":
            py = exe.with_name("python.exe")
            if py.is_file():
                return str(py)
        return str(exe)

    @property
    def admin_url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    def admin_launch_url(self) -> str:
        return build_admin_url(self.host, self.port, read_api_key_from_env(self.muse_home))

    @property
    def health_url(self) -> str:
        return f"http://{self.host}:{self.port}/healthz"

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> None:
        with self._lock:
            if self.is_running():
                return
            self.muse_home.mkdir(parents=True, exist_ok=True)
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            if self.log_path.is_file() and self.log_path.stat().st_size > MAX_LOG_BYTES:
                backup = self.log_path.with_suffix(".log.old")
                try:
                    if backup.exists():
                        backup.unlink()
                    self.log_path.replace(backup)
                except OSError:
                    pass

            self._log_file = open(self.log_path, "ab", buffering=0)
            env = build_server_env(self.muse_home)
            cmd = [
                self.python_exe, "-m", "uvicorn", "app:app",
                "--host", self.host, "--port", str(self.port),
            ]
            popen_kwargs: dict = {
                "cwd": str(self.repo_dir),
                "env": env,
                "stdout": self._log_file,
                "stderr": subprocess.STDOUT,
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = (
                    getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                )
            self.proc = subprocess.Popen(cmd, **popen_kwargs)
            _assign_proc_to_job(self._job, self.proc)

    def wait_ready(self, timeout: float = 25.0) -> bool:
        deadline = time.monotonic() + timeout
        sess = requests.Session()
        sess.trust_env = False
        while time.monotonic() < deadline:
            if not self.is_running():
                return False
            try:
                r = sess.get(self.health_url, timeout=1.5)
                if r.status_code == 200:
                    return True
            except Exception:
                pass
            time.sleep(0.3)
        return False

    def stop(self) -> None:
        with self._lock:
            proc = self.proc
            self.proc = None
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    pass
                if proc.poll() is None:
                    if os.name == "nt":
                        try:
                            subprocess.run(
                                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                timeout=5,
                            )
                        except Exception:
                            pass
                    try:
                        proc.kill()
                        proc.wait(timeout=2)
                    except Exception:
                        pass
            if self._log_file is not None:
                try:
                    self._log_file.close()
                except Exception:
                    pass
                self._log_file = None

    def restart(self, timeout: float = 25.0) -> bool:
        self.stop()
        self.start()
        return self.wait_ready(timeout=timeout)


def open_url(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        pass


def open_log_file(log_path: Path) -> None:
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if not log_path.exists():
            log_path.touch()
        if os.name == "nt":
            os.startfile(str(log_path))  # type: ignore[attr-defined]
        else:
            webbrowser.open(log_path.as_uri())
    except Exception:
        pass


def run_tray() -> int:
    muse_home = default_muse_home()
    port = read_port_from_env(muse_home)
    url = build_admin_url(DEFAULT_HOST, port, read_api_key_from_env(muse_home))

    mutex = acquire_single_instance_mutex(MUTEX_NAME)
    if mutex is None:
        open_url(url)
        return 0

    ctrl = MuseServerController(muse_home=muse_home, port=port)
    stopping = threading.Event()
    restarting = threading.Event()
    state_lock = threading.Lock()
    last_state = ["starting"]
    local_ico = muse_home / "muse.ico"
    icon_hint = ASSETS_PNG if ASSETS_PNG.is_file() else (local_ico if local_ico.is_file() else ASSETS_ICO)

    def _set_state(icon: pystray.Icon, state: str, title: str) -> None:
        with state_lock:
            if last_state[0] == state and getattr(icon, "title", None) == title:
                return
            last_state[0] = state
        try:
            icon.icon = build_tray_image(state, icon_hint)
            icon.title = title
        except Exception:
            pass

    def _on_open(icon, _item=None):
        open_url(ctrl.admin_launch_url())

    def _on_copy_key(icon, _item=None):
        key = read_api_key_from_env(muse_home)
        if copy_to_clipboard(key):
            try:
                icon.notify("Đã sao chép API Key vào bộ nhớ tạm.", "MuseAPI")
            except Exception:
                pass
        else:
            try:
                icon.notify("Chưa tìm thấy API Key. Hãy mở trang quản trị trước.", "MuseAPI")
            except Exception:
                pass

    def _on_add_account(icon, _item=None):
        def _worker():
            env = dict(os.environ)
            key = read_api_key_from_env(muse_home)
            if key:
                env["MUSE2API_KEY"] = key
            script_path = ctrl.repo_dir / "tools" / "get_muse_cookie.py"
            base_url = f"http://{ctrl.host}:{ctrl.port}"
            popen_kwargs: dict = {"cwd": str(ctrl.repo_dir), "env": env}
            if os.name == "nt":
                cmd = ["cmd", "/c", f'"{ctrl.python_exe}" "{script_path}" --base "{base_url}" & pause']
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
            else:
                cmd = [ctrl.python_exe, str(script_path), "--base", base_url]
            try:
                subprocess.Popen(cmd, **popen_kwargs)
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True).start()

    def _on_restart(icon, _item=None):
        if restarting.is_set():
            return
        restarting.set()
        def _worker():
            try:
                _set_state(icon, "starting", f"MuseAPI · Đang khởi động lại ({port})…")
                ok = ctrl.restart()
                if ok:
                    _set_state(icon, "running", f"MuseAPI · Đang chạy (127.0.0.1:{port})")
                else:
                    _set_state(icon, "error", "MuseAPI · Khởi động thất bại (xem log)")
            finally:
                restarting.clear()
        threading.Thread(target=_worker, daemon=True).start()

    def _on_log(icon, _item=None):
        open_log_file(ctrl.log_path)

    def _on_exit(icon, _item=None):
        stopping.set()
        ctrl.stop()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(f"Mở trang quản trị (127.0.0.1:{port})", _on_open, default=True),
        pystray.MenuItem("Sao chép API Key", _on_copy_key),
        pystray.MenuItem("Thêm tài khoản bằng Chrome", _on_add_account),
        pystray.MenuItem("Khởi động lại server", _on_restart),
        pystray.MenuItem("Xem file log", _on_log),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Thoát & tắt hoàn toàn", _on_exit),
    )

    tray = pystray.Icon(
        "MuseAPI",
        build_tray_image("starting", icon_hint),
        f"MuseAPI · Đang khởi động (127.0.0.1:{port})…",
        menu=menu,
    )

    def _setup(icon: pystray.Icon) -> None:
        icon.visible = True
        ctrl.start()
        ok = ctrl.wait_ready(timeout=25.0)
        if ok:
            _set_state(icon, "running", f"MuseAPI · Đang chạy (127.0.0.1:{port})")
            open_url(ctrl.admin_launch_url())
        else:
            _set_state(icon, "error", "MuseAPI · Khởi động thất bại (xem log)")

        while not stopping.wait(2.0):
            if not restarting.is_set() and not ctrl.is_running():
                _set_state(icon, "error", "MuseAPI · Server đã dừng (xem log)")

    try:
        tray.run(setup=_setup)
    finally:
        stopping.set()
        ctrl.stop()
        if os.name == "nt" and isinstance(mutex, int):
            try:
                _win_kernel32().CloseHandle(mutex)
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(run_tray())
