# Thiết kế: Phát hành GitHub Releases gọn sạch (`v1.7.1` & các bản sau)

Ngày: 2026-12-09
Trạng thái: Đã duyệt

## Mục tiêu & Lý do
- Hiển thị bản phát hành chính thức tại mục **Releases** trên `Nam13999927/museapi` kèm số phiên bản và gói tải gọn `museapi-vX.Y.Z.zip` để bạn bè vào là thấy nút tải ngay, không bị rối bởi các file test hay thư mục thiết kế nội bộ.

## Phạm vi
- **Làm:** Thêm `scripts/publish_release.py` + `tests/test_publish_release.py`; trỏ link tải trong Web Admin (`routes/admin.py`, `web/js/updater.js`) và đầu `README.md` thẳng tới `https://github.com/Nam13999927/museapi/releases/latest`; xuất bản ngay Release **`v1.7.1`**.
- **Không làm:** Không dựng GitHub Actions CI, không đóng gói `.exe`/`.app` không ký số.
- **Tuyệt đối tránh:** Không đóng gói `.env`, `data/accounts.json`, `data/account_auth.json`, log, `.git` hay bất kỳ dữ liệu cá nhân nào vào file ZIP (bắt buộc chạy `check_public_safe.py` trước khi nén và chỉ lấy file sạch đã theo dõi trong git).

## Phương án đã chọn
- **Hướng 1:** Gói ZIP gọn sạch + script 1 lệnh qua `gh` CLI (`scripts/publish_release.py`), giữ quyền thực thi `0755` cho `.sh`/`.command` trong ZIP để máy macOS/Linux giải nén xong chạy được ngay.
