# Bản thiết kế: Phát hành MuseAPI đa nền tảng lên GitHub Public, Chống lộ Gmail & Thông báo bản mới

Ngày: 2026-12-09
Trạng thái: Đã duyệt

## 1. Mục tiêu & Lý do
- **Mục tiêu:** Chuẩn hóa `museapi` thành bản phát hành sạch trên **GitHub public (`Nam13999927/museapi`, nhánh `main`)** vừa làm nơi sao lưu dự án an toàn, vừa giúp bạn bè (cả người rành lẫn không rành kỹ thuật) dễ tải và cài trên **Windows, macOS và Linux/WSL2**, dùng chủ yếu cho **các tool code**, với cơ chế **chống lộ Gmail/dữ liệu cá nhân nhiều lớp** và **thông báo bản mới ngay trong web admin**.
- **Lý do:** Mỗi người chạy độc lập trên máy riêng bằng tài khoản của chính họ (bảo mật tối đa, không chung hạn mức hay lộ Gmail); đồng thời khắc phục các điểm vướng trước đây (`.gitignore` thiếu `data/account_auth.json`, đường dẫn cứng máy cá nhân, `README.md` tiếng Trung cũ, người mới không biết tìm API key ở đâu).

## 2. Phạm vi, Không làm & Tuyệt đối tránh
- **Làm:**
  - Chống lộ bí mật toàn diện (cả trong Git, lịch sử commit, tác giả commit lẫn khi chạy thực tế).
  - Bộ cài & trình chạy gọn nhẹ cho cả **Windows, macOS, Linux/WSL2**.
  - Trợ lý **Bắt đầu nhanh** (lấy API Key + cấu hình sẵn cho tool code) trong Web Admin và `README.md` tiếng Việt dễ hiểu.
  - Thông báo bản mới **chỉ đọc** trong Web Admin kiểm tra từ `Nam13999927/museapi`.
- **Không làm:** Đóng gói `.exe`/`.app` không ký số (dễ bị Windows SmartScreen / macOS Gatekeeper chặn cảnh báo virus), đóng gói kiểu Docker nặng máy, hay cơ chế tự ghi đè code / đẩy git từ giao diện web.
- **Tuyệt đối tránh:** Không gửi cookie, Gmail, API key hay thông tin máy ra bất kỳ máy chủ nào; không kết nối tới repo gốc cũ; không để việc mất mạng làm lỗi hay chậm khởi động app.

## 3. Phương án đã chọn
- **Hướng 1 (Đã chọn):** Repo mã nguồn sạch + bộ cài 1 chạm cho 3 HĐH + trợ lý lấy API Key & cấu hình tool code trong app + chốt chặn tự động chống rò rỉ bí mật + thông báo bản mới chỉ đọc trong Web Admin.
- **Đã loại:** Hướng 2 (build `.exe`/`.app` qua GitHub Actions) và Hướng 3 (Docker-first).

## 4. Kiến trúc & Quyết định chính
1. **Bảo mật & Chống lộ Gmail / Dữ liệu cá nhân:**
   - Tách dữ liệu runtime (`.env`, `accounts.json`, `account_auth.json`, `tasks.json`, log, profile Chrome) ra ngoài thư mục repo trên cả 3 HĐH (`%LOCALAPPDATA%\museapi` trên Windows; `~/.local/share/museapi` trên macOS & Linux/WSL2).
   - Siết `.gitignore` chặn toàn bộ `data/*` trừ `data/accounts.example.json`, `data/media/.gitkeep`, `data/downloads/.gitkeep`.
   - Thêm `scripts/check_public_safe.py` (kèm `--staged` và `--install-hook` cho `.git/hooks/pre-commit`) quét chặn Gmail thật, khóa `m2a_`/`sk-muse-`, cookie `hatch_sess`, đường dẫn cá nhân, file runtime cấm và email tác giả commit cá nhân.
   - Tác giả commit dùng `Nam13999927 <234343381+Nam13999927@users.noreply.github.com>`, xuất bản từ lịch sử sạch (orphan branch).
2. **Bộ cài & Khởi chạy đa nền tảng:**
   - **Windows:** `Install-Windows.bat` + `scripts/setup-win-native.ps1` di động (không cần WSL2 trừ khi truyền `-MigrateWsl`), `scripts/museapi_tray.py` tự mở web kèm `?key=` + menu Sao chép API Key & Thêm tài khoản bằng Chrome, `scripts/add-account-win.bat` di động.
   - **macOS:** `Install-macOS.command` + `scripts/start-macos.command` + `scripts/add-account.sh` + hỗ trợ Edge/Brave/Chromium trong `config.py`.
   - **Linux / WSL2:** `scripts/install-linux.sh` + `scripts/start-linux.sh` + `scripts/start-unix.sh` + `scripts/museapi-ctl.sh` di động.
3. **Web Admin UI & Tài liệu:**
   - Tự lưu `?key=` từ URL vào `localStorage` và xóa ngay khỏi thanh địa chỉ.
   - Thẻ **Bắt đầu nhanh (3 bước)** trong Kho tài khoản, tab **Tài liệu tích hợp** có cấu hình copy-paste cho Claude Code, Codex CLI, Cline / Roo Code (VS Code & Cursor — giữ 100% cục bộ `127.0.0.1`), OpenCode / Aider.
   - Viết lại `README.md` tiếng Việt và cập nhật `docs/CLIENT-SETUP.md`.
4. **Thông báo bản mới chỉ đọc:**
   - `version.json` ghi `"version": "1.7.0"`, `"repo": "Nam13999927/museapi"`, `"branch": "main"`.
   - `GET /admin/update/check` đọc `https://raw.githubusercontent.com/<owner>/<repo>/<branch>/version.json` (cache 30 phút, timeout 5 giây, không gửi cookie/auth, tắt ngay nếu `MUSE2API_UPDATE_CHECK=0` hoặc `repo="local"`).
   - `POST /admin/update/upgrade`, `/admin/repo/pull`, `/admin/repo/push` giữ nguyên HTTP `410`.
