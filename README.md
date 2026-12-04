# Antigravity-Patch

**Antigravity Tools & Appearance Customizer** — Công cụ tùy biến giao diện toàn diện, bổ sung tiếng Việt chuẩn bản địa và trình duyệt đa nhân cách (Multi-Profile) cho **Google Antigravity** trên **Windows**, **macOS** và **Linux**.

Được viết hoàn toàn bằng Python thuần (zero-dependency, chỉ cần Python 3.9+), tự động đọc/ghi và tính toán checksum SHA-256 để patch trực tiếp vào `app.asar` kèm cơ chế sao lưu & khôi phục an toàn.

---

## ✨ Tính năng nổi bật

- **Tab cài đặt tích hợp trực tiếp (`✦ Antigravity Tools by TruongHieu`)**: Mọi tùy chỉnh được nhúng thẳng vào cửa sổ *Settings* của Antigravity và áp dụng ngay lập tức (hot-reload) mà không cần khởi động lại ứng dụng.
- **Việt hóa toàn diện từ UI đến luồng suy luận AI**:
  - Dịch mượt giao diện, menu, phím tắt, thông báo hạn mức (quota) và trạng thái hoạt động động (`Thinking`, `Ran`, `Edited`...).
  - Chuẩn hóa hiển thị ngày tháng theo thông lệ Việt Nam (*Mùng 1 – Mùng 10*, *Ngày 11 – 31*, định dạng 24h hoặc 12h Sáng/Chiều).
  - Tự động đồng bộ cấu hình ngôn ngữ vào `~/.gemini/GEMINI.md` để AI viết cả phần suy luận (thinking/reasoning), `toolSummary` và phản hồi bằng tiếng Việt.
- **Tùy biến giao diện & WinUI3 (Fluent) FX**:
  - Quản lý nhiều hồ sơ giao diện (Theme Profiles): tạo mới, đổi tên, xóa hoặc quay về `Default` bất cứ lúc nào.
  - Cài đặt hình nền tùy chỉnh (độ mờ Blur, độ sáng, độ tối lớp phủ, độ đục Panel, hiệu ứng kính mờ Frosted Glass, độ trong suốt cửa sổ).
  - Tùy chỉnh phông chữ giao diện, phông chữ code (Monospace), tỉ lệ chữ, độ rộng khung chat, màu nhấn (`#hex`), thu gọn sidebar và ẩn thanh cuộn.
- **Trình duyệt đa nhân cách (Multi-Profile Browser)**:
  - Hỗ trợ 3 chế độ cô lập cookie & phiên đăng nhập cho trình duyệt tích hợp: **Shared** (Dùng chung), **Per-Tab Isolated** (Tách riêng từng tab) và **Named Profile** (Tách theo từng hồ sơ như `Admin`, `Teacher`, `Student`, `Guest`... để test nhiều tài khoản cùng lúc).
- **Trình khởi chạy tự động vá lỗi sau cập nhật (Self-Healing Launcher)**:
  - Tự động phát hiện nếu Antigravity vừa cập nhật đè mất bản patch và tự động vá lại trước khi mở app.
  - Trên Windows, biên dịch ra launcher `.exe` riêng với icon gốc, gộp biểu tượng Taskbar chuẩn `AppUserModelID` và giữ quyền người dùng thường để không xung đột với bộ gõ tiếng Việt (UniKey).

---

## 📋 Yêu cầu hệ thống

- **Python 3.9** trở lên (không cần cài thêm bất kỳ thư viện ngoài nào).
- **Hệ điều hành**: Windows 10/11, macOS 11+, hoặc Linux (bản giải nén từ gói phát hành chính thức của Google).

---

## 🚀 Hướng dẫn cài đặt & sử dụng

### 1. Tải về script

```bash
git clone https://github.com/ubuntu2310fake/Antigravity-Patch.git
cd Antigravity-Patch
```

### 2. Patch trực tiếp vào Antigravity

Nếu Antigravity đang mở, dùng thêm cờ `--restart` để script tự động đóng ứng dụng, patch `app.asar` và khởi động lại:

```bash
python antigravity_customizer.py --restart patch
```

Đối với Linux và macOS
```bash
python3 antigravity_customizer.py --restart patch
```

Sau khi mở lại Antigravity, vào **Settings (Cài đặt)** → chọn mục **`✦ Antigravity Tools by TruongHieu`** để bắt đầu tùy chỉnh.

### 3. Cài đặt Launcher tự động (Khuyên dùng)

Tạo shortcut khởi chạy thông minh ngoài Desktop / Start Menu (Windows), `~/Applications` (macOS) hoặc Application Menu (Linux) để **tự động patch lại mỗi khi Antigravity cập nhật phiên bản mới**:

```bash
python antigravity_customizer.py install-launcher
```

Đối với Linux và macOS
```bash
python3 antigravity_customizer.py install-launcher
```

> **Lưu ý:** Lệnh này cũng giữ lại một shortcut **`Antigravity (Original)`** để bạn có thể mở bản gốc bất cứ lúc nào.

---

## 🛠️ Danh sách lệnh CLI

| Lệnh | Mô tả |
| :--- | :--- |
| `patch` | Cài đặt hoặc nâng cấp hook vào `app.asar` (tự động sao lưu ra `app.asar.bak`). |
| `install-launcher` | Tạo shortcut/bundle khởi chạy tự động vá lỗi sau khi cập nhật. |
| `launch` | Kiểm tra trạng thái patch, tự động vá nếu cần và mở Antigravity. |
| `set-bg <đường_dẫn_ảnh>` | Đặt nhanh hình nền từ dòng lệnh (hỗ trợ `--blur`, `--brightness`, `--overlay-alpha`, `--panel-alpha`, `--size`, `--position`). |
| `browser-profile --mode <mode> --name <tên>` | Đổi nhanh chế độ Multi-Profile Browser (`shared`, `per-tab`, `named`). |
| `enable` / `disable` | Bật hoặc tắt giao diện tùy chỉnh ngay lập tức. |
| `status` | Xem đường dẫn `app.asar`, trạng thái patch, file backup và cấu hình hiện tại. |
| `restore` | Khôi phục `app.asar` nguyên bản từ bản sao lưu `app.asar.bak`. |

### Tùy chọn toàn cục

- `--restart`: Tự động đóng tiến trình Antigravity đang chạy trước khi thực hiện và mở lại sau khi hoàn tất.
- `--asar <path>`: Chỉ định thủ công đường dẫn tới tệp `app.asar` nếu cài đặt ở thư mục đặc biệt.
- `--config <path>`: Chỉ định đường dẫn tệp cấu hình `custom_appearance.json`.

---

## 🔄 Gỡ cài đặt & Khôi phục bản gốc

Để đưa Antigravity trở về trạng thái nguyên bản của nhà phát hành:

```bash
python antigravity_customizer.py --restart restore
```

---

## 📁 Vị trí lưu trữ cấu hình

- **Windows**: `%APPDATA%\Antigravity\custom_appearance.json`
- **macOS**: `~/Library/Application Support/Antigravity/custom_appearance.json`
- **Linux**: `~/.config/Antigravity/custom_appearance.json`
- **Quy tắc ngôn ngữ AI**: `~/.gemini/GEMINI.md`
