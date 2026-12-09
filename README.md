# MuseAPI — Cổng API Cục Bộ Cho Tool Code (Windows · macOS · Linux/WSL2)

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-blue?logo=python" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/FastAPI-Local_127.0.0.1-009688?logo=fastapi" alt="FastAPI Local" />
  <img src="https://img.shields.io/badge/OS-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey" alt="Cross Platform" />
  <img src="https://img.shields.io/badge/API-OpenAI%20%26%20Anthropic-green" alt="OpenAI & Anthropic Compatible" />
  <img src="https://img.shields.io/badge/License-MIT-orange" alt="MIT License" />
</p>

> ⬇️ **Tải bản cài mới nhất:** Vào thẳng trang **[Releases (bản mới nhất)](https://github.com/Nam13999927/museapi/releases/latest)** và tải file `museapi-vX.Y.Z.zip`!

**MuseAPI** biến tài khoản [muse.ai](https://muse.ai/) của chính bạn thành một cổng API chuẩn **OpenAI** (`/v1/chat/completions`, `/v1/responses`, `/v1/images/generations`, `/v1/videos`) và **Anthropic** (`/v1/messages`) chạy **100% cục bộ trên máy của bạn** (`127.0.0.1:18610`), tương thích sẵn **tool calling** cho **Claude Code**, **OpenAI Codex CLI**, **Cline / Roo Code (VS Code & Cursor)**, **OpenCode**, **Aider**.

---

## 🔒 Cam kết bảo mật & chống lộ Gmail

- **Mỗi người chạy trên máy riêng bằng tài khoản riêng:** Không dùng chung server, không gửi cookie hay Gmail qua bất kỳ bên thứ ba nào.
- **Dữ liệu nhạy cảm nằm hoàn toàn ngoài thư mục code:**
  - **Windows:** `%LOCALAPPDATA%\museapi\` (`.env`, `data/`, `profiles/`, `logs/`)
  - **macOS / Linux / WSL2:** `~/.local/share/museapi/` (`.env`, `data/`, `profiles/`, `logs/`)
- **Chỉ lắng nghe `127.0.0.1`:** Không mở cổng ra mạng LAN hay Internet.
- **Thông báo bản mới chỉ đọc:** Web Admin chỉ đọc file `version.json` công khai từ GitHub, không bao giờ gửi cookie, Gmail hay API Key ra ngoài.

---

## 🚀 Cài đặt nhanh theo hệ điều hành

> **Yêu cầu chung:** Đã cài **Python 3.10+** và trình duyệt **Google Chrome** (hoặc Edge / Brave / Chromium).

### 1. Windows (Khay hệ thống + Shortcut Desktop)

1. Tải file `museapi-vX.Y.Z.zip` tại **[Releases](https://github.com/Nam13999927/museapi/releases/latest)** rồi giải nén (hoặc `git clone https://github.com/Nam13999927/museapi.git`).
2. Mở thư mục vừa giải nén, **bấm đúp `Install-Windows.bat`**.
3. Sau khi cài xong, bấm đúp biểu tượng **`MuseAPI`** ngoài Desktop để chạy:
   - Chạy ngầm không hiện cửa sổ đen khó chịu, có icon ở khay hệ thống (góc dưới phải).
   - Tự mở trang quản trị và **tự đăng nhập sẵn**, bạn không cần tìm file cấu hình.
   - Khi bấm **Thoát & tắt hoàn toàn** ở khay hệ thống, toàn bộ RAM của server và Chrome chạy ngầm được giải phóng 100%.

### 2. macOS

1. Tải file `museapi-vX.Y.Z.zip` tại **[Releases](https://github.com/Nam13999927/museapi/releases/latest)** rồi giải nén (hoặc `git clone https://github.com/Nam13999927/museapi.git`).
2. **Bấm đúp `Install-macOS.command`** (nếu macOS hỏi xác nhận từ nhà phát triển, chuột phải → **Open**).
3. Bấm đúp **`MuseAPI.command`** ngoài Desktop để khởi động và tự mở trang quản trị đã đăng nhập sẵn.

### 3. Linux / WSL2

```bash
git clone https://github.com/Nam13999927/museapi.git
cd museapi
bash scripts/install-linux.sh
```

Chạy khi cần dùng (nhẹ RAM):

```bash
bash scripts/start-linux.sh
```

*(Tùy chọn trên Linux/WSL2 có systemd)* Cài dịch vụ chạy nền:

```bash
bash scripts/museapi-ctl.sh install-service
bash scripts/museapi-ctl.sh status   # start | stop | restart | logs
```

---

## 🔑 Cách lấy API Key (trong 10 giây)

`API Key` (bắt đầu bằng `m2a_...`) là mật khẩu truy cập cục bộ tự tạo trên máy của bạn — **không phải mật khẩu Muse hay Gmail**.

1. **Cách dễ nhất (khuyên dùng):** Mở MuseAPI từ shortcut Desktop — trang Web Admin **tự đăng nhập sẵn**. Bạn chỉ cần nhìn ở thẻ **Bắt đầu nhanh** (hoặc tab **Cài đặt**) và bấm **Sao chép**.
2. **Trên Windows:** Chuột phải vào biểu tượng **MuseAPI** ở khay hệ thống → chọn **Sao chép API Key**.
3. **Xem trực tiếp trong file `.env`:**
   - Windows: `%LOCALAPPDATA%\museapi\.env` (dòng `MUSE2API_KEY=...`)
   - macOS / Linux / WSL2: `~/.local/share/museapi/.env`

---

## 👤 Cách nạp tài khoản Muse

Mở trang quản trị tại `http://127.0.0.1:18610/`, bạn có 2 cách:

### Cách 1: Không cần mật khẩu Gmail (An toàn nhất)
- **Tiện ích trình duyệt (khuyên dùng):** Vào tab **Lấy Cookie** → tải `muse2api-extension.zip` → nạp vào `chrome://extensions` (bật Developer mode) → đăng nhập `muse.ai` trên Chrome rồi bấm nút đồng bộ.
- **Hoặc mở cửa sổ Chrome riêng 1 chạm:**
  - Windows: chạy `scripts\add-account-win.bat` (hoặc chuột phải icon khay hệ thống → **Thêm tài khoản bằng Chrome**).
  - macOS / Linux: chạy `bash scripts/add-account.sh`.

### Cách 2: Tự động gia hạn bằng Gmail IMAP Auto-OTP
- Phù hợp khi bạn muốn MuseAPI tự lấy mã OTP mỗi khi phiên hết hạn (~48 giờ).
- Trong tab **Kho tài khoản** → bấm **＋ Thêm tài khoản Gmail tự động đăng nhập** → nhập Gmail + **App Password 16 ký tự** của Google.
- Thông tin này chỉ lưu cục bộ trong `data/account_auth.json` (quyền `600`, nằm ngoài thư mục code).

---

## 💻 Cắm vào các Tool Code

Trong trang Web Admin → tab **Tài liệu tích hợp** có sẵn khung **Cấu hình nhanh cho tool code** tự điền sẵn `BASE URL` và `API Key` để bạn copy 1 chạm. Tóm tắt nhanh:

### Claude Code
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

### OpenAI Codex CLI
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
Sau đó đặt biến môi trường `MUSEAPI_KEY="m2a_..."` và chạy `codex`.

### VS Code & Cursor (qua Cline / Roo Code)
Cài extension **Cline** hoặc **Roo Code** trong VS Code / Cursor và điền:
- **API Provider:** `OpenAI Compatible`
- **Base URL:** `http://127.0.0.1:18610/v1`
- **API Key:** `m2a_...`
- **Model:** `muse-spark`

> **Lưu ý cho người dùng Cursor:** Chế độ *Override OpenAI Base URL* mặc định của Cursor đi qua server cloud của Cursor nên không gọi thẳng `127.0.0.1`. Dùng **Cline** hoặc **Roo Code** ngay trong Cursor sẽ giữ toàn bộ kết nối và API Key 100% cục bộ trên máy bạn.

---

## 🔄 Cập nhật khi có bản mới

- Khi có phiên bản mới trên GitHub, Web Admin sẽ tự hiện **thanh thông báo màu xanh** ở đầu trang (kèm link tải). Bạn cũng có thể bấm **Kiểm tra bản mới** trong tab **Cài đặt**.
- **Cách cập nhật an toàn:**
  - Nếu dùng `git`: chạy `git pull` trong thư mục dự án.
  - Nếu tải file ZIP: giải nén đè bản mới vào thư mục code và chạy lại bộ cài của hệ điều hành.
- Toàn bộ tài khoản, cookie và API Key của bạn **nằm ngoài thư mục code** nên không bị mất khi cập nhật.

---

## 🛡️ Dành cho chủ repo / người đóng góp (Kiểm tra chống rò rỉ trước khi push)

Trước khi sao lưu hoặc đẩy code lên GitHub public, cài hook kiểm tra tự động 1 lần:

```bash
python scripts/check_public_safe.py --install-hook
```

Hoặc chạy quét thủ công toàn bộ repo:

```bash
python scripts/check_public_safe.py
```

Bộ lọc sẽ tự động chặn commit/push nếu phát hiện Gmail thật, `m2a_...`, cookie `hatch_sess`, đường dẫn máy cá nhân hoặc file dữ liệu runtime lọt vào git.

Để đóng gói file ZIP sạch và đăng bản mới lên mục **Releases** trên GitHub:

```bash
python scripts/publish_release.py
```

---

## 📄 Tài liệu chi tiết
- Hướng dẫn cấu hình client & kiểm thử: [`docs/CLIENT-SETUP.md`](docs/CLIENT-SETUP.md)
- Giấy phép: [MIT](LICENSE)
