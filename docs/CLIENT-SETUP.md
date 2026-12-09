# Hướng dẫn chạy `museapi` & Cắm vào Tool Code (Windows · macOS · Linux/WSL2)

Gateway lắng nghe cục bộ tại `http://127.0.0.1:18610`. Mọi tài khoản, cookie, API key và log được lưu **ngoài thư mục code**:
- **Windows:** `%LOCALAPPDATA%\museapi\`
- **macOS / Linux / WSL2:** `~/.local/share/museapi/`

---

## 1. Khởi chạy & Lấy API Key

- **Windows:** Chạy `Install-Windows.bat` (1 lần đầu) → mở shortcut **`MuseAPI`** ngoài Desktop. Chuột phải biểu tượng khay hệ thống → **Sao chép API Key**, hoặc xem dòng `MUSE2API_KEY=` trong `%LOCALAPPDATA%\museapi\.env`.
- **macOS:** Chạy `Install-macOS.command` (1 lần đầu) → mở **`MuseAPI.command`** ngoài Desktop. Xem key trong `~/.local/share/museapi/.env`.
- **Linux / WSL2:** Chạy `bash scripts/install-linux.sh` (1 lần đầu) → khởi động bằng `bash scripts/start-linux.sh` (hoặc cài dịch vụ nền `bash scripts/museapi-ctl.sh install-service`). Xem key trong `~/.local/share/museapi/.env`.

Khi mở bằng shortcut hoặc script khởi chạy, trình duyệt tự mở trang quản trị đã đăng nhập sẵn; bạn có thể sao chép `BASE URL` và `API Key` ngay tại thẻ **Bắt đầu nhanh** hoặc tab **Cài đặt**.

---

## 2. Nạp tài khoản Muse (100% cục bộ)

Mở Web Admin (`http://127.0.0.1:18610/`):

1. **Cách không cần mật khẩu Gmail (an toàn nhất):**
   - Dùng **Browser Extension** trong tab **Lấy Cookie** (`chrome://extensions` → Developer mode → Load unpacked).
   - Hoặc mở cửa sổ Chrome độc lập 1 chạm:
     - Windows: `scripts\add-account-win.bat` (hoặc Khay hệ thống → *Thêm tài khoản bằng Chrome*).
     - macOS / Linux: `bash scripts/add-account.sh`.
2. **Cách tự động đăng nhập lại bằng Gmail IMAP Auto-OTP:**
   - Tạo **App Password 16 ký tự** trong Google Account (Security → 2-Step Verification → App passwords).
   - Trong tab **Kho tài khoản**, bấm **＋ Thêm tài khoản Gmail tự động đăng nhập** → nhập Gmail + App Password.
   - Dữ liệu chỉ lưu cục bộ trong `data/account_auth.json` (quyền `600` ngoài thư mục code).

---

## 3. Cắm vào Claude Code

```bash
# macOS / Linux / WSL2
export ANTHROPIC_BASE_URL="http://127.0.0.1:18610"
export ANTHROPIC_API_KEY="m2a_..."
export ANTHROPIC_MODEL="claude-sonnet-4-5"
claude
```

```powershell
# Windows PowerShell
$env:ANTHROPIC_BASE_URL="http://127.0.0.1:18610"
$env:ANTHROPIC_API_KEY="m2a_..."
$env:ANTHROPIC_MODEL="claude-sonnet-4-5"
claude
```

Gateway hỗ trợ `/v1/messages`, `/v1/messages/count_tokens`, `tool_use` / `tool_result`, SSE streaming và delta-turn reuse.

---

## 4. Cắm vào OpenAI Codex CLI

Thêm vào `~/.codex/config.toml`:

```toml
model = "gpt-5-codex"
model_provider = "museapi"

[model_providers.museapi]
name = "MuseAPI Local Gateway"
base_url = "http://127.0.0.1:18610/v1"
env_key = "MUSEAPI_KEY"
wire_api = "responses"
```

Chạy Codex CLI:

```bash
export MUSEAPI_KEY="m2a_..."
codex
```

---

## 5. Cắm vào Cline / Roo Code (VS Code & Cursor) / OpenCode / Aider

- **Base URL:** `http://127.0.0.1:18610/v1`
- **API Key:** `m2a_...`
- **Model:** `muse-spark` (hoặc `claude-sonnet-4-5`, `gpt-5-codex`)

*(Với Cursor, nên cài extension Cline hoặc Roo Code để giữ toàn bộ lưu lượng 100% cục bộ tại `127.0.0.1`.)*

---

## 6. Chạy bộ kiểm thử tự động

```powershell
# Windows (dùng venv cục bộ)
& "$env:LOCALAPPDATA\museapi\venv\Scripts\python.exe" -m pytest tests/test_museapi_config.py tests/test_tool_bridge.py tests/test_thread_state.py tests/test_protocol_adapters.py tests/test_engine_capture.py tests/test_gateway_integration.py tests/test_anthropic_messages.py tests/test_local_isolation.py tests/test_auto_login.py tests/test_hardening.py tests/test_win_tray.py tests/test_public_safe.py -v
```

```bash
# Linux / WSL2
bash scripts/test-wsl.sh
```
