#!/usr/bin/env python3
"""Scan tracked or staged repository files for leaked secrets, personal emails, or host paths.

Never prints matched secret values to stdout/stderr.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

_BINARY_EXTS = {
    ".png", ".ico", ".jpg", ".jpeg", ".gif", ".webp", ".woff", ".woff2",
    ".ttf", ".otf", ".eot", ".zip", ".tar", ".gz", ".mp4", ".pyc", ".pyd", ".so",
}

_FORBIDDEN_EXACT = {
    ".env",
    ".env.local",
    "data/account_auth.json",
    "data/accounts.json",
    "data/tasks.json",
    "data/generation-queue.json",
    "data/mail_accounts.txt",
    "data/.installed_sha",
}

_SAFE_EMAIL_EXACT = {
    "example@gmail.com",
    "a@gmail.com",
    "test@gmail.com",
    "user@example.com",
    "your.email@gmail.com",
    "ban@gmail.com",
}

_SAFE_EMAIL_SUFFIXES = (
    "@users.noreply.github.com",
    "@example.com",
)

_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@(?:gmail\.com|yahoo\.[A-Za-z.]{2,}|outlook\.com|hotmail\.com|icloud\.com|proton\.me)\b",
    re.I,
)
_API_KEY_RE = re.compile(r"\b(?:m2a_[0-9a-fA-F]{16,}|sk-muse-[0-9a-fA-F]{16,})\b")
_COOKIE_RE = re.compile(r"""(?:hatch_sess|hatch_vml)["']?\s*[:=]\s*["']?([A-Za-z0-9._-]{16,})""")
_PROXY_CRED_RE = re.compile(r"(?:https?|socks5h?)://([^/\s:@]+):([^/\s@]+)@(\[[0-9a-fA-F:]+\]|[^\s\"'/:]+)", re.I)
_SAFE_PROXY_CREDS = {("user", "pass"), ("user", "password"), ("username", "password")}
_SAFE_PROXY_HOSTS = {"host", "proxy.example", "example.com", "127.0.0.1", "localhost", "[::1]"}
_WIN_USER_RE = re.compile(r"(?i)C:\\Users\\(?!(?:<|\$\{|%|your|user|example|username|name\b))[A-Za-z0-9._-]+")
_UNIX_USER_RE = re.compile(r"/(?:Users|home)/(?!(?:<|\$|your|user|example|username|runner|ubuntu|hatch|name\b))[A-Za-z0-9._-]+")
_UPSTREAM_RE = re.compile(r"czg86389-hub", re.I)

_SELF_SCAN_EXEMPT = {
    "scripts/check_public_safe.py",
    "tests/test_public_safe.py",
    "tests/test_local_isolation.py",
}


def _norm_rel(rel_path: str) -> str:
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def check_forbidden_path(rel_path: str) -> str | None:
    norm = _norm_rel(rel_path)
    if norm in _FORBIDDEN_EXACT:
        return f"forbidden runtime/credential file: {norm}"
    if norm.startswith(".env.") and norm != ".env.example":
        return f"forbidden environment file: {norm}"
    if norm.startswith("data/") and norm not in (
        "data/accounts.example.json",
        "data/media/.gitkeep",
        "data/downloads/.gitkeep",
    ):
        if norm.endswith(".json") or norm.endswith(".txt") or norm.endswith(".log"):
            return f"forbidden runtime data file: {norm}"
    if norm.endswith(".log") or ".bak" in Path(norm).name:
        return f"forbidden log/backup file: {norm}"
    return None


def check_git_author_email(email: str) -> str | None:
    s = (email or "").strip().lower()
    if not s:
        return None
    if s.endswith("@users.noreply.github.com"):
        return None
    if _EMAIL_RE.search(s):
        return "git config user.email uses a personal email; use your GitHub noreply address instead"
    return None


def scan_text(rel_path: str, text: str) -> list[tuple[int, str]]:
    norm = _norm_rel(rel_path)
    if norm in _SELF_SCAN_EXEMPT:
        return []
    findings: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for m in _EMAIL_RE.finditer(line):
            addr = m.group(0).lower()
            if addr in _SAFE_EMAIL_EXACT or any(addr.endswith(sfx) for sfx in _SAFE_EMAIL_SUFFIXES):
                continue
            if addr.startswith("noreply@"):
                continue
            findings.append((lineno, "personal email address detected"))
            break

        if _API_KEY_RE.search(line):
            findings.append((lineno, "real API key pattern (m2a_/sk-muse-) detected"))

        cm = _COOKIE_RE.search(line)
        if cm:
            val = cm.group(1).lower()
            if not any(tok in val for tok in ("test", "fake", "dummy", "example", "placeholder", "fixture", "synthetic", "your_", "xxx")):
                findings.append((lineno, "session cookie value (hatch_sess/hatch_vml) detected"))

        pm = _PROXY_CRED_RE.search(line)
        if pm:
            pair = (pm.group(1).lower(), pm.group(2).lower())
            host = pm.group(3).lower()
            if (
                host not in _SAFE_PROXY_HOSTS
                and pair not in _SAFE_PROXY_CREDS
                and not any(t in pair[0] + pair[1] for t in ("example", "placeholder", "draft", "fixture", "test", "secret-marker"))
            ):
                findings.append((lineno, "embedded proxy credentials detected"))

        if _WIN_USER_RE.search(line) or _UNIX_USER_RE.search(line):
            findings.append((lineno, "personal user home path detected"))

        if _UPSTREAM_RE.search(line):
            findings.append((lineno, "legacy upstream repository reference detected"))

    return findings


def _git_file_list(repo_root: Path, staged_only: bool) -> list[str]:
    cmd = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"] if staged_only else ["git", "ls-files"]
    res = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def _read_staged_text(repo_root: Path, norm: str) -> str | None:
    res = subprocess.run(
        ["git", "show", f":{norm}"],
        cwd=str(repo_root),
        capture_output=True,
    )
    if res.returncode != 0:
        return None
    return res.stdout.decode("utf-8", errors="replace")


def scan_repo(repo_root: Path, staged_only: bool = False) -> list[str]:
    issues: list[str] = []
    files = _git_file_list(repo_root, staged_only=staged_only)
    if not files and not staged_only:
        # Fallback if not a git checkout
        files = [
            str(p.relative_to(repo_root)).replace("\\", "/")
            for p in repo_root.rglob("*")
            if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts
        ]
    for rel in files:
        norm = _norm_rel(rel)
        bad_path = check_forbidden_path(norm)
        if bad_path:
            issues.append(f"{norm}: {bad_path}")
            continue
        p = repo_root / norm
        if p.suffix.lower() in _BINARY_EXTS:
            continue
        if staged_only:
            text = _read_staged_text(repo_root, norm)
            if text is None:
                continue
        else:
            if not p.is_file():
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        for lineno, reason in scan_text(norm, text):
            issues.append(f"{norm}:{lineno}: {reason}")
    return issues


def install_pre_commit_hook(repo_root: Path) -> Path:
    hooks_dir = repo_root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "pre-commit"
    script = (
        "#!/usr/bin/env sh\n"
        "PY=\"\"\n"
        "for cand in \"${LOCALAPPDATA:-}/museapi/venv/Scripts/python.exe\" \"$HOME/.local/share/museapi/venv/bin/python\" python3 python; do\n"
        "  if [ -n \"$cand\" ] && \"$cand\" -c \"import sys; assert sys.version_info >= (3, 10)\" >/dev/null 2>&1; then\n"
        "    PY=\"$cand\"\n"
        "    break\n"
        "  fi\n"
        "done\n"
        "if [ -z \"$PY\" ]; then\n"
        "  echo \"python (>=3.10) not found; cannot run check_public_safe.py\" >&2\n"
        "  exit 1\n"
        "fi\n"
        "exec \"$PY\" scripts/check_public_safe.py --staged\n"
    )
    hook_path.write_bytes(script.encode("utf-8"))
    try:
        mode = hook_path.stat().st_mode
        hook_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass
    return hook_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check repo for leaked secrets/emails before public push.")
    parser.add_argument("--staged", action="store_true", help="Scan only staged git files (for pre-commit).")
    parser.add_argument("--install-hook", action="store_true", help="Install git pre-commit hook.")
    parser.add_argument("--skip-author-check", action="store_true", help="Skip git user.email check.")
    parser.add_argument("--root", default=str(ROOT), help="Repository root path.")
    args = parser.parse_args(argv)

    repo_root = Path(args.root).resolve()
    if args.install_hook:
        hook_path = install_pre_commit_hook(repo_root)
        print(f"Installed pre-commit hook: {hook_path}")
        return 0

    issues = scan_repo(repo_root, staged_only=args.staged)
    if not args.skip_author_check:
        res = subprocess.run(
            ["git", "config", "user.email"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if res.returncode == 0:
            err = check_git_author_email(res.stdout.strip())
            if err:
                issues.append(f"git-config: {err}")

    if issues:
        print("PUBLIC-SAFE CHECK FAILED:", file=sys.stderr)
        for item in issues:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print("OK: No leaked secrets, personal emails, or forbidden runtime files detected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
