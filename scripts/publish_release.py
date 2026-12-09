#!/usr/bin/env python3
"""Build a clean source bundle zip (excluding tests/internal docs) and publish a GitHub Release."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import check_public_safe  # noqa: E402

_EXEC_SUFFIXES = (".sh", ".command")
_EXEC_EXACT = {"tools/mailtm_otp.py"}


def load_version_meta(repo_root: Path) -> dict:
    vpath = repo_root / "version.json"
    data = json.loads(vpath.read_text(encoding="utf-8"))
    ver = str(data.get("version") or "").strip()
    repo = str(data.get("repo") or "").strip()
    if not ver:
        raise ValueError("version.json missing 'version'")
    if not repo or repo.lower() == "local":
        raise ValueError("version.json missing public GitHub 'repo'")
    return data


def should_include_in_bundle(rel_path: str) -> bool:
    norm = check_public_safe._norm_rel(rel_path)
    if not norm:
        return False
    if check_public_safe.check_forbidden_path(norm) is not None:
        return False
    if norm in (".gitignore", ".gitattributes"):
        return False
    for prefix in ("tests/", "docs/superpowers/", ".git/", ".pytest_cache/", "__pycache__/"):
        if norm.startswith(prefix):
            return False
    if norm.endswith(".pyc") or "/__pycache__/" in norm:
        return False
    return True


def _is_executable(norm_rel: str) -> bool:
    return norm_rel.endswith(_EXEC_SUFFIXES) or norm_rel in _EXEC_EXACT


def build_release_zip(repo_root: Path, version: str, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"museapi-v{version}.zip"
    res = subprocess.run(
        ["git", "ls-files"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        raise RuntimeError(f"git ls-files failed: {res.stderr.strip()}")
    files = [line.strip().replace("\\", "/") for line in res.stdout.splitlines() if line.strip()]
    top_dir = f"museapi-v{version}"

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in sorted(files):
            if not should_include_in_bundle(rel):
                continue
            src = repo_root / rel
            if not src.is_file():
                continue
            mode = 0o100755 if _is_executable(rel) else 0o100644
            info = zipfile.ZipInfo(f"{top_dir}/{rel}")
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # Unix permissions preserved across macOS/Linux
            info.external_attr = mode << 16
            zf.writestr(info, src.read_bytes())

    return zip_path


def render_release_notes(meta: dict) -> str:
    ver = str(meta.get("version") or "").strip()
    hi_vi = meta.get("highlights_vi") or []
    hi_en = meta.get("highlights_en") or []
    lines = [
        f"## MuseAPI v{ver}",
        "",
        f"Tải file **`museapi-v{ver}.zip`** ở phần **Assets** bên dưới, giải nén ra và chạy bộ cài theo hệ điều hành của bạn:",
        "",
        "### Cài đặt nhanh (2 bước)",
        "- **Windows:** Bấm đúp **`Install-Windows.bat`** → mở biểu tượng **`MuseAPI`** ngoài Desktop (tự đăng nhập trang quản trị).",
        "- **macOS:** Bấm đúp **`Install-macOS.command`** → mở **`MuseAPI.command`** ngoài Desktop.",
        "- **Linux / WSL2:** Chạy `bash scripts/install-linux.sh` → chạy `bash scripts/start-linux.sh`.",
        "",
        "> **Cập nhật an toàn:** Tài khoản, cookie và API Key được lưu **ngoài thư mục code** (`%LOCALAPPDATA%\\museapi` trên Windows, `~/.local/share/museapi` trên macOS/Linux), nên giải nén bản mới hoặc `git pull` sẽ không làm mất dữ liệu.",
        "",
    ]
    if hi_vi:
        lines.append("### Điểm mới (Tiếng Việt)")
        for item in hi_vi:
            lines.append(f"- {item}")
        lines.append("")
    if hi_en:
        lines.append("### What's New (English)")
        for item in hi_en:
            lines.append(f"- {item}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bundle clean release ZIP and publish GitHub Release.")
    parser.add_argument("--dry-run", action="store_true", help="Build zip & print notes without calling gh.")
    parser.add_argument("--out-dir", default="", help="Optional output directory for the release zip.")
    parser.add_argument("--skip-checks", action="store_true", help="Skip check_public_safe scan.")
    parser.add_argument("--overwrite", action="store_true", help="Replace existing GitHub release asset/notes.")
    args = parser.parse_args(argv)

    meta = load_version_meta(ROOT)
    version = str(meta["version"]).strip()
    branch = str(meta.get("branch") or "main").strip()
    tag = f"v{version}"

    if not args.skip_checks:
        issues = check_public_safe.scan_repo(ROOT, staged_only=False)
        if issues:
            print("PUBLIC-SAFE CHECK FAILED:", file=sys.stderr)
            for item in issues:
                print(f"  - {item}", file=sys.stderr)
            return 1

    if args.dry_run:
        out_dir = Path(args.out_dir).resolve() if args.out_dir else Path(tempfile.mkdtemp(prefix="museapi-rel-"))
        zip_path = build_release_zip(ROOT, version, out_dir)
        notes = render_release_notes(meta)
        print(f"DRY-RUN OK: {zip_path} ({zip_path.stat().st_size} bytes)")
        print("--- RELEASE NOTES ---")
        print(notes)
        return 0

    status = subprocess.run(["git", "status", "--porcelain"], cwd=str(ROOT), capture_output=True, text=True)
    if status.returncode != 0 or status.stdout.strip():
        print("Working tree is not clean. Commit and push your changes before publishing a release.", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="museapi-rel-") as tmp:
        tmp_dir = Path(tmp)
        out_dir = Path(args.out_dir).resolve() if args.out_dir else tmp_dir
        zip_path = build_release_zip(ROOT, version, out_dir)
        notes_path = tmp_dir / "RELEASE_NOTES.md"
        notes_path.write_text(render_release_notes(meta), encoding="utf-8")

        exists = subprocess.run(
            ["gh", "release", "view", tag],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        ).returncode == 0

        if exists:
            if not args.overwrite:
                print(f"Release {tag} already exists. Pass --overwrite to update it.", file=sys.stderr)
                return 1
            subprocess.run(["gh", "release", "upload", tag, str(zip_path), "--clobber"], cwd=str(ROOT), check=True)
            subprocess.run(
                ["gh", "release", "edit", tag, "--title", f"MuseAPI {tag}", "--notes-file", str(notes_path)],
                cwd=str(ROOT),
                check=True,
            )
        else:
            subprocess.run(
                [
                    "gh", "release", "create", tag, str(zip_path),
                    "--title", f"MuseAPI {tag}",
                    "--notes-file", str(notes_path),
                    "--target", branch,
                ],
                cwd=str(ROOT),
                check=True,
            )

    print(f"Published GitHub Release {tag} for {meta['repo']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
