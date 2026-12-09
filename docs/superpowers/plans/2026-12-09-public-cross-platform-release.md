# MuseAPI v1.7.0 Public Cross-Platform Release Implementation Plan

> **For agentic workers:** Executed task-by-task following `docs/superpowers/specs/2026-12-09-public-cross-platform-release-design.md`.

**Goal:** Prepare `museapi` v1.7.0 for public GitHub release (`Nam13999927/museapi`) with cross-platform installers (Windows, macOS, Linux/WSL2), coding-tool onboarding in Web Admin + Vietnamese README, read-only update notification, automated anti-leak guard, and clean git history.

## Tasks
1. **Task 1:** Save spec/plan docs, sanitize legacy docs and userscript URLs, remove obsolete hardcoded WSL autostart scripts.
2. **Task 2:** Harden `.gitignore` & `.gitattributes`, build `scripts/check_public_safe.py` + `tests/test_public_safe.py`.
3. **Task 3:** Add macOS browser detection in `config.py`, enhance `scripts/museapi_tray.py`, make Windows/WSL scripts portable, and add Windows/macOS/Linux installers & launchers.
4. **Task 4:** Implement read-only GitHub version check in `routes/admin.py` + `version.json` (`1.7.0`) + update `tests/test_local_isolation.py`.
5. **Task 5:** Update `web/` (Quick Start card, coding-tool config tabs, `?key=` persistence, update notification banner, `i18n.js`) and rebuild `admin.html`.
6. **Task 6:** Rewrite `README.md` in clean Vietnamese and update `docs/CLIENT-SETUP.md`.
7. **Task 7:** Run full pytest suite, `build_admin.py --check`, `check_public_safe.py`, install pre-commit hook, create clean orphan history, and publish to `Nam13999927/museapi`.
