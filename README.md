# Muse Studio Pro — Bộ Cài Đặt Chính Thức (Windows 10/11 & macOS Apple Silicon / Intel)

## Tạo một phim bằng Muse

1. Đăng nhập tài khoản trong **Tài khoản Muse**. Trên máy có Codex CLI, chạy `codex login` một lần nếu Codex chưa đăng nhập. Muse Studio gọi Codex ở chế độ không tương tác để viết kế hoạch cảnh. [Tài liệu Codex CLI](https://learn.chatgpt.com/docs/non-interactive-mode)
2. Trong **Tạo phim**, chọn một ảnh đầu tiên. Ảnh này vừa mở phim vừa khóa nhân vật nếu bạn không thêm ảnh mẫu. Nhập hành động và các mốc thời gian, chọn khung ngang hoặc dọc rồi đặt số cảnh và tổng thời lượng. Ví dụ, 10 cảnh trong 60 giây có thể chia 0–18 giây rình mồi, 18–42 giây truy đuổi, 42–60 giây cho kết cảnh.
3. Bấm **Tạo ảnh, video và ghép phim**. Codex xem ảnh, chia mốc thời gian và viết prompt riêng cho tư thế mở đầu, chuyển động của mỗi cảnh và khung kết phim. Muse gửi lại ảnh khóa trong mỗi lần tạo ảnh mới. Hai cảnh liên tục dùng chung ảnh cuối cảnh trước và ảnh đầu cảnh sau. Khi ghép, app căn độ dài clip theo thời lượng đã đặt.
4. Sau khi đã tải đủ clip, app ghép chúng theo thứ tự cảnh. Bấm **Xem phim đã ghép** hoặc **Mở thư mục**. Nếu kết nối bị ngắt, chọn dự án và bấm **Chạy tiếp**. Các ảnh và clip đã lưu được dùng lại.

Ảnh khóa rõ, cùng một ngoại hình và trang phục sẽ giúp Muse giữ nhân vật nhất quán hơn. Chọn một động tác chính cho mỗi cảnh giúp dễ nhận ra chuyển động thật của chủ thể. Kết quả vẫn phụ thuộc vào Muse và hạn mức tài khoản.

Chạy trên **Windows 10/11 (64-bit)** và **macOS (Apple Silicon / Intel)**. Phần **Cài đặt** quản lý kết nối và thư mục xuất phim. Phần **Tài khoản Muse** quản lý đăng nhập và hạn mức của các tài khoản chạy cảnh.

---

## Tải Bộ Cài Đặt (Windows & macOS)

Vào mục **[Releases](../../releases/latest)** để tải trực tiếp phiên bản phù hợp với máy của bạn:

### 1. Dành cho Windows 10 / Windows 11 (64-bit)
Chạy trực tiếp từ mã nguồn: `python main.py` hoặc nhấp đúp `Chay_Ngay_Windows.bat`.

### 2. Dành cho macOS (MacBook / Mac mini / iMac / Mac Studio)
- **`MuseStudio-macOS-AppleSilicon-arm64.dmg`**: Dành cho máy Mac dùng chip **Apple M1 / M2 / M3 / M4**.
- **`MuseStudio-macOS-Intel-x86_64.dmg`**: Dành cho máy Mac đời chip **Intel (`x86_64`)**.
- *Lưu ý lần đầu mở trên Mac:* Kéo **MuseStudio.app** vào **Applications**, sau đó nhấp đúp **`Mo_Khoa_Gatekeeper_Lan_Dau.command`** có sẵn ngay trong cửa sổ `.dmg` (chi tiết tại [HUONG_DAN_MACOS.md](HUONG_DAN_MACOS.md)).
# muse
