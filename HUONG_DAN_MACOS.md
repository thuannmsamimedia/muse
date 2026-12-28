# Muse Studio Pro — Phiên Bản macOS (Apple Silicon M1/M2/M3/M4 & Intel)

Bản macOS này giữ nguyên **100% tính năng** của bản thương mại Windows mới nhất:
- **Bắt buộc bật VPN ngoài Việt Nam (`any_vpn`):** Tự nhận mọi VPN trên macOS (NordVPN, Surfshark, ExpressVPN, HMA macOS, ProtonVPN, Mullvad, WireGuard, Tunnelblick/OpenVPN, Cloudflare WARP+, ClashX, V2RayU, Surge, Shadowrocket...). Cứ kết nối sang Singapore hoặc bất kỳ nước nào ngoài Việt Nam là tự mở khóa sau 4 giây.
- **Tích chọn đa nhân vật & đa nguyên liệu (4–10 ảnh tham chiếu/cảnh):** Hộp tích chọn giữ mở `@Nhân vật`, `#Đạo cụ`, `$Bối cảnh` và chế độ gộp nhiều ảnh rời vào chung 1 cảnh.
- **Phân tải song song `1 cảnh = 1 tài khoản riêng` (12–50 luồng cùng lúc):** Nạp 10–12 cảnh là bốc 10–12 tài khoản khác nhau chạy và tải về cùng lúc.
- **Đồng bộ hạn mức thật `Limit 5h` & `Nuôi Phiên Dàn` + Tăng tốc phần cứng Apple Silicon (`h264_videotoolbox` Metal):** Dữ liệu cá nhân lưu an toàn tại `~/Library/Application Support/MuseStudio`, trắng 100% khi giao khách.

---

## Cách 1: Đóng gói ra file `MuseStudio.app` & bộ cài `.dmg` trực tiếp trên máy Mac (1 cú click)

1. Giải nén thư mục `muse_studio_macos` (hoặc file `MuseStudio_macOS_Universal.zip`) trên máy Mac.
2. Nhấp đúp vào **`Dong_Goi_App_DMG_macOS.command`**.
   - Script tự động tạo môi trường Python 3.11/3.12 cô lập, tải `ffmpeg` + `sing-box` tĩnh cho đúng kiến trúc chip (`arm64` hoặc `x86_64`), sinh icon Retina `MuseStudio.icns`, đóng gói `dist/MuseStudio.app`, ký số `codesign --deep` cho chip M1/M2/M3/M4 và xuất sẵn file bộ cài **`dist/MuseStudio-macOS-AppleSilicon-arm64.dmg`** để gửi cho khách xài Mac!
3. Nếu muốn mở chạy trực tiếp trên máy Mac mà chưa cần đóng gói `.dmg`, chỉ cần nhấp đúp vào **`Chay_Ngay_macOS.command`**.

---

## Cách 2: Không cần máy Mac — Biên dịch tự động ra file `.dmg` trên đám mây (GitHub Actions)

Vì Windows không thể biên dịch chéo tệp nhị phân Mach-O của macOS ngay trên máy Windows, thư mục này đã tích hợp sẵn workflow `.github/workflows/build-macos-dmg.yml`:
1. Tạo 1 repository **Private** trên GitHub và đẩy toàn bộ thư mục `muse_studio_macos` này lên.
2. Vào tab **Actions** trên GitHub -> chọn **Build MuseStudio macOS (.app + .dmg)** -> bấm **Run workflow**.
3. Sau khoảng 4–5 phút, GitHub tự chạy máy ảo Mac thật và xuất ra **2 bộ cài `.dmg` hoàn chỉnh** để tải về giao khách:
   - `MuseStudio-macOS-AppleSilicon-arm64.dmg` (dành cho Mac chip M1 / M2 / M3 / M4)
   - `MuseStudio-macOS-Intel-x86_64.dmg` (dành cho Mac chip Intel)

---

## Hướng dẫn 10 giây gửi kèm cho khách hàng dùng Mac khi mở `.dmg` lần đầu

1. Mở file `MuseStudio-macOS-*.dmg`, kéo biểu tượng **MuseStudio.app** thả vào thư mục **Applications**.
2. Vì bản thương mại độc lập không qua App Store, lần đầu tiên khách chỉ cần nhấp đúp vào file **`Mo_Khoa_Gatekeeper_Lan_Dau.command`** đi kèm ngay trong ổ `.dmg` (hoặc mở Terminal dán 1 dòng: `xattr -cr /Applications/MuseStudio.app && open /Applications/MuseStudio.app`). Từ lần thứ 2 trở đi bấm icon trong Launchpad / Applications mở thẳng bình thường.
