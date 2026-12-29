from __future__ import annotations

import shutil
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core.context import StudioContext
from core.hma_manager import launch_hma_gui
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.widgets import ToggleSwitch, icon_btn

PROVIDER_ITEMS = [
    ("any_vpn", "1. Tự nhận mọi VPN trên máy — Nord, Surfshark, HMA, WireGuard, V2Ray, Clash... (Mặc định)"),
    ("hma_app", "2. Ứng dụng HMA VPN chuyên biệt (Gắn cứng card HMA + Chống rò mạng)"),
    ("hma_ovpn", "3. OpenVPN chạy ngầm cô lập (.ovpn riêng không đổi mạng máy)"),
    ("singbox", "4. Máy chủ VPS Quốc tế riêng (Giao thức VLESS / Trojan / Shadowsocks)"),
    ("proxy_only", "5. Chỉ dùng Proxy Quốc tế gắn riêng trên từng tài khoản"),
]


class SettingsTab(QWidget):
    def __init__(
        self,
        ctx: StudioContext,
        runner: AsyncioEngineRunner,
        notify_cb,
        on_hardware_refresh=None,
        parent: QWidget | None = None,
        *,
        film_only: bool = False,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.runner = runner
        self.notify = notify_cb
        self.on_hardware_refresh = on_hardware_refresh

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        top_row = QHBoxLayout()
        top_row.setSpacing(14)

        # ==============================================================
        # Left Column: Core Engine + AI Keys + Brand Kit + Telegram
        # ==============================================================
        left_card = QFrame()
        left_card.setObjectName("Card")
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(16, 15, 16, 15)
        ll.setSpacing(9)

        lt = QLabel("Kết nối Muse và nơi lưu phim" if film_only else "Cấu Hình Hệ Thống, Trí Tuệ Nhân Tạo & Thương Hiệu")
        lt.setObjectName("SectionTitle")
        ll.addWidget(lt)

        chk_row = QHBoxLayout()
        self.mock_chk = ToggleSwitch("Chế độ thử nghiệm")
        self.mock_chk.setChecked(self.ctx.config.use_mock_muse)
        if self.ctx.config.vpn.enforce_mandatory_vpn:
            self.mock_chk.setVisible(False)
        self.noise_chk = ToggleSwitch("Lõi thuần giao thức Noise")
        self.noise_chk.setChecked(self.ctx.config.muse.prefer_pure_noise_protocol)
        self.noise_chk.setToolTip("Chạy trực tiếp giao thức nhị phân Noise_XX_25519 (0MB Chrome, tốc độ cao chuẩn muse2api)")
        self.nvenc_chk = ToggleSwitch("Tăng tốc card rời")
        self.nvenc_chk.setChecked(self.ctx.config.video.prefer_nvenc)
        self.trim_chk = ToggleSwitch("Tự cắt đuôi nhòe")
        self.trim_chk.setChecked(self.ctx.config.video.smart_anti_glitch_trim)
        chk_row.addWidget(self.mock_chk)
        chk_row.addWidget(self.noise_chk)
        chk_row.addWidget(self.nvenc_chk)
        chk_row.addWidget(self.trim_chk)
        chk_row.addStretch()
        if not film_only:
            ll.addLayout(chk_row)

        form = QFormLayout()
        form.setSpacing(8)
        self.base_url_edit = QLineEdit(self.ctx.config.muse.base_url)

        sched_row = QHBoxLayout()
        self.conc_spin = QSpinBox()
        self.conc_spin.setRange(1, 50)
        self.conc_spin.setFixedWidth(56)
        self.conc_spin.setValue(int(self.ctx.config.scheduler.max_concurrency))
        self.strat_combo = QComboBox()
        self.strat_combo.addItem("Chia đều 1 cảnh / 1 acc song song", "round_robin")
        self.strat_combo.addItem("Vét cạn từng acc lẻ trước", "drain_first")
        if self.strat_combo.findData(self.ctx.config.scheduler.account_strategy) >= 0:
            self.strat_combo.setCurrentIndex(self.strat_combo.findData(self.ctx.config.scheduler.account_strategy))
        self.jmin_spin = QDoubleSpinBox()
        self.jmin_spin.setRange(0.0, 60.0)
        self.jmin_spin.setFixedWidth(64)
        self.jmin_spin.setValue(float(self.ctx.config.scheduler.submit_jitter_min_sec))
        self.jmax_spin = QDoubleSpinBox()
        self.jmax_spin.setRange(0.0, 120.0)
        self.jmax_spin.setFixedWidth(64)
        self.jmax_spin.setValue(float(self.ctx.config.scheduler.submit_jitter_max_sec))
        sched_row.addWidget(QLabel("Luồng:"))
        sched_row.addWidget(self.conc_spin)
        sched_row.addWidget(self.strat_combo, 1)
        sched_row.addWidget(QLabel("Độ trễ:"))
        sched_row.addWidget(self.jmin_spin)
        sched_row.addWidget(self.jmax_spin)

        llm_row = QHBoxLayout()
        self.llm_prov_combo = QComboBox()
        self.llm_prov_combo.addItem("Kịch bản dựng sẵn", "offline")
        self.llm_prov_combo.addItem("Google Gemini AI", "gemini")
        self.llm_prov_combo.addItem("DeepSeek / OpenAI", "openai_compat")
        if self.llm_prov_combo.findData(self.ctx.config.ai.llm_provider) >= 0:
            self.llm_prov_combo.setCurrentIndex(self.llm_prov_combo.findData(self.ctx.config.ai.llm_provider))
        self.llm_key_edit = QLineEdit(self.ctx.config.ai.llm_api_key)
        self.llm_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.llm_key_edit.setPlaceholderText("Khóa API Gemini / DeepSeek (tùy chọn)")
        llm_row.addWidget(self.llm_prov_combo)
        llm_row.addWidget(self.llm_key_edit, 1)

        tts_row = QHBoxLayout()
        self.tts_prov_combo = QComboBox()
        self.tts_prov_combo.addItem("Giọng tự nhiên Microsoft", "edge_tts")
        self.tts_prov_combo.addItem("Giọng ElevenLabs VIP", "elevenlabs")
        self.tts_prov_combo.addItem("Âm hiệu nội bộ", "offline_tone")
        if self.tts_prov_combo.findData(self.ctx.config.ai.tts_provider) >= 0:
            self.tts_prov_combo.setCurrentIndex(self.tts_prov_combo.findData(self.ctx.config.ai.tts_provider))
        self.el_key_edit = QLineEdit(self.ctx.config.ai.elevenlabs_api_key)
        self.el_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.el_key_edit.setPlaceholderText("Khóa API ElevenLabs (tùy chọn)")
        tts_row.addWidget(self.tts_prov_combo)
        tts_row.addWidget(self.el_key_edit, 1)

        ls_row = QHBoxLayout()
        self.ls_key_edit = QLineEdit(self.ctx.config.ai.lipsync_api_key)
        self.ls_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.ls_key_edit.setPlaceholderText("Khóa API Nhép môi đám mây (cho máy không có RTX)")
        btn_dl_vulkan = icon_btn("Tải Nhân Nâng Nét GPU", "download", variant="secondary", icon_color="#CBD5E1")
        btn_dl_vulkan.clicked.connect(self._download_vulkan_pack)
        ls_row.addWidget(self.ls_key_edit, 1)
        ls_row.addWidget(btn_dl_vulkan)

        brand_row = QHBoxLayout()
        self.logo_edit = QLineEdit(self.ctx.config.video.watermark_logo_path)
        self.logo_edit.setPlaceholderText("Đường dẫn ảnh Logo PNG đóng góc video...")
        btn_logo = icon_btn("Chọn Logo", "folder", variant="secondary", icon_color="#CBD5E1")
        btn_logo.clicked.connect(self._pick_logo)
        brand_row.addWidget(self.logo_edit, 1)
        brand_row.addWidget(btn_logo)

        out_dir_row = QHBoxLayout()
        self.out_dir_edit = QLineEdit(str(self.ctx.config.outputs_dir))
        btn_pick_out = icon_btn("Đổi Thư Mục", "folder", variant="teal", icon_color="#22D3EE")
        btn_pick_out.clicked.connect(self._pick_output_dir)
        out_dir_row.addWidget(self.out_dir_edit, 1)
        out_dir_row.addWidget(btn_pick_out)

        tg_row = QHBoxLayout()
        self.tg_en_chk = ToggleSwitch("Bật")
        self.tg_en_chk.setChecked(self.ctx.config.telegram.enabled)
        self.tg_tok_edit = QLineEdit(self.ctx.config.telegram.bot_token)
        self.tg_tok_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.tg_tok_edit.setPlaceholderText("Mã Bot Token Telegram")
        self.tg_chat_edit = QLineEdit(self.ctx.config.telegram.chat_id)
        self.tg_chat_edit.setPlaceholderText("Mã Chat ID")
        self.tg_chat_edit.setFixedWidth(96)
        tg_btn = icon_btn("Gửi Thử", "check", variant="teal", icon_color="#22D3EE")
        tg_btn.clicked.connect(self._save_and_test_telegram)
        tg_row.addWidget(self.tg_en_chk)
        tg_row.addWidget(self.tg_tok_edit, 1)
        tg_row.addWidget(self.tg_chat_edit)
        tg_row.addWidget(tg_btn)

        api_row = QHBoxLayout()
        self.api_en_chk = ToggleSwitch("Bật")
        self.api_en_chk.setChecked(self.ctx.config.muse.local_api_enabled)
        self.api_port_spin = QSpinBox()
        self.api_port_spin.setRange(1024, 65535)
        self.api_port_spin.setFixedWidth(74)
        self.api_port_spin.setValue(int(self.ctx.config.muse.local_api_port or 8089))
        self.api_key_edit = QLineEdit(self.ctx.config.muse.local_api_key)
        self.api_key_edit.setPlaceholderText("Khóa Bearer API nội bộ")
        btn_cp_api = icon_btn("Copy API", "external", variant="teal", icon_color="#22D3EE")
        btn_cp_api.clicked.connect(self._copy_local_api_info)
        api_row.addWidget(self.api_en_chk)
        api_row.addWidget(QLabel("Cổng:"))
        api_row.addWidget(self.api_port_spin)
        api_row.addWidget(self.api_key_edit, 1)
        api_row.addWidget(btn_cp_api)

        form.addRow("Trang chủ Muse:", self.base_url_edit)
        if film_only:
            form.addRow("Cảnh chạy song song:", self.conc_spin)
        else:
            form.addRow("Cổng Muse2API:", api_row)
            form.addRow("Điều phối:", sched_row)
            form.addRow("AI Kịch bản:", llm_row)
            form.addRow("Giọng đọc AI:", tts_row)
            form.addRow("Nhép khẩu hình:", ls_row)
            form.addRow("Đóng dấu Logo:", brand_row)
            form.addRow("Báo Telegram:", tg_row)
        form.addRow("Nơi xuất video:", out_dir_row)
        ll.addLayout(form)

        ll.addStretch(1)
        save_cfg_btn = icon_btn("Lưu cài đặt" if film_only else "Lưu Toàn Bộ Cấu Hình Hệ Thống", "check", variant="primary")
        save_cfg_btn.setMinimumHeight(36)
        save_cfg_btn.clicked.connect(self._save_core_config)
        ll.addWidget(save_cfg_btn)
        top_row.addWidget(left_card, 1)

        # ==============================================================
        # Right Column: Isolated Singapore Network (HMA / VPS sing-box)
        # ==============================================================
        right_card = QFrame()
        right_card.setObjectName("Card")
        rl = QVBoxLayout(right_card)
        rl.setContentsMargins(16, 15, 16, 15)
        rl.setSpacing(9)

        rt = QLabel("Kiểm Soát VPN Bắt Buộc Ngoài Việt Nam & Cầu Dao Bảo Vệ")
        rt.setObjectName("SectionTitle")
        rl.addWidget(rt)

        vform = QFormLayout()
        vform.setSpacing(8)
        self.prov_combo = QComboBox()
        for code, label in PROVIDER_ITEMS:
            self.prov_combo.addItem(label, code)
        if self.prov_combo.findData(self.ctx.config.vpn.provider) >= 0:
            self.prov_combo.setCurrentIndex(self.prov_combo.findData(self.ctx.config.vpn.provider))

        self.socks_spin = QSpinBox()
        self.socks_spin.setRange(1025, 65535)
        self.socks_spin.setValue(int(self.ctx.config.vpn.socks_port))
        vform.addRow("Chế độ VPN:", self.prov_combo)
        vform.addRow("Cổng nội bộ:", self.socks_spin)
        rl.addLayout(vform)

        self.sg_only_chk = ToggleSwitch("Chỉ cho phép IP Singapore (Tắt = Cho phép mọi quốc gia ngoài Việt Nam)")
        self.sg_only_chk.setChecked(self.ctx.config.vpn.require_sg_exit)
        self.bind_if_chk = ToggleSwitch("Gắn cứng kết nối riêng vào card mạng ảo HMA (nếu dùng HMA Split Tunnel)")
        self.bind_if_chk.setChecked(self.ctx.config.vpn.bind_hma_interface)
        self.rot_ip_chk = ToggleSwitch("Bắt buộc đổi sang IP mới khi chuyển tài khoản")
        self.rot_ip_chk.setChecked(self.ctx.config.vpn.rotate_ip_on_account_switch)
        self.real_hma_chk = ToggleSwitch("Luôn kiểm tra IP VPN thật")
        self.real_hma_chk.setChecked(self.ctx.config.vpn.enforce_real_vpn_in_mock)
        if self.ctx.config.vpn.enforce_mandatory_vpn:
            self.real_hma_chk.setVisible(False)

        rl.addWidget(self.sg_only_chk)
        rl.addWidget(self.bind_if_chk)
        rl.addWidget(self.rot_ip_chk)
        rl.addWidget(self.real_hma_chk)

        self.hma_box = QLabel("")
        self.hma_box.setTextFormat(Qt.TextFormat.RichText)
        self.hma_box.setWordWrap(True)
        self.hma_box.setStyleSheet(
            "background-color: #0C1018; border: 1px solid #243047; border-radius: 8px; padding: 10px; font-size: 12px; color: #CBD5E1;"
        )
        rl.addWidget(self.hma_box)

        hma_btns = QHBoxLayout()
        open_hma_btn = icon_btn("Mở VPN / HMA", "external", variant="secondary", icon_color="#CBD5E1")
        open_hma_btn.clicked.connect(self._open_hma_app)

        copy_exe_btn = icon_btn("Chép Đường Dẫn App", "key", variant="secondary", icon_color="#CBD5E1")
        copy_exe_btn.clicked.connect(self._copy_exe_path)

        add_ovpn_btn = icon_btn("Nạp Tệp .ovpn SG", "folder", variant="secondary", icon_color="#CBD5E1")
        add_ovpn_btn.clicked.connect(self._import_ovpn_files)

        hma_btns.addWidget(open_hma_btn)
        hma_btns.addWidget(copy_exe_btn)
        hma_btns.addWidget(add_ovpn_btn)
        rl.addLayout(hma_btns)

        self.singbox_key_edit = QLineEdit()
        self.singbox_key_edit.setPlaceholderText("Khóa vless://, trojan://, ss:// cho chế độ 3 (VPS sing-box)...")
        rl.addWidget(self.singbox_key_edit)

        self.ip_result_lbl = QLabel("Chưa chạy đối chiếu IP.")
        self.ip_result_lbl.setWordWrap(True)
        self.ip_result_lbl.setStyleSheet(
            "background-color: #090C12; color: #22D3EE; font-family: Consolas, monospace; "
            "border: 1px solid #1E293B; border-radius: 7px; padding: 8px; font-size: 11.5px;"
        )
        rl.addWidget(self.ip_result_lbl)

        rl.addStretch(1)
        net_act_row = QHBoxLayout()
        apply_vpn_btn = icon_btn("Áp Dụng && Xác Thực VPN", "shield", variant="primary")
        apply_vpn_btn.setMinimumHeight(36)
        apply_vpn_btn.clicked.connect(self._apply_vpn)
        cmp_ip_btn = icon_btn("Đối Chiếu IP Máy && Phần Mềm", "globe", variant="teal", icon_color="#22D3EE")
        cmp_ip_btn.setMinimumHeight(36)
        cmp_ip_btn.clicked.connect(self._compare_ips)
        net_act_row.addWidget(apply_vpn_btn, 1)
        net_act_row.addWidget(cmp_ip_btn, 1)
        rl.addLayout(net_act_row)

        top_row.addWidget(right_card, 1)
        root.addLayout(top_row)

        # ==============================================================
        # Bottom Card: Dark Terminal System Logs
        # ==============================================================
        log_card = QFrame()
        log_card.setObjectName("Card")
        log_lay = QVBoxLayout(log_card)
        log_lay.setContentsMargins(16, 12, 16, 12)
        log_lay.setSpacing(8)
        lbar = QHBoxLayout()
        ltitle = QLabel("Nhật Ký Hoạt Động Hệ Thống (Thời Gian Thực)")
        ltitle.setObjectName("SectionTitle")
        clr_btn = icon_btn("Xóa Nhật Ký", "trash", variant="secondary", icon_color="#CBD5E1")
        clr_btn.clicked.connect(lambda: (self.ctx.log_buffer.clear(), self.refresh_logs()))
        lbar.addWidget(ltitle)
        lbar.addStretch()
        lbar.addWidget(clr_btn)
        log_lay.addLayout(lbar)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFixedHeight(135)
        self.log_view.setStyleSheet(
            "background-color: #090C12; color: #94A3B8; border: 1px solid #1E2638; "
            "border-radius: 7px; font-family: Consolas, monospace; font-size: 11px;"
        )
        log_lay.addWidget(self.log_view)
        root.addWidget(log_card)

        self.refresh_hma_status()
        self.refresh_logs()

    def _pick_logo(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(self, "Chọn file Logo PNG", "", "Images (*.png *.webp)")
        if fp:
            self.logo_edit.setText(fp)

    def _pick_output_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Chọn Thư Mục Xuất Video",
            str(self.ctx.config.outputs_dir),
        )
        if chosen:
            self.out_dir_edit.setText(str(Path(chosen).resolve()))

    def refresh_output_dir_field(self) -> None:
        self.out_dir_edit.setText(str(self.ctx.config.outputs_dir))

    def _download_vulkan_pack(self) -> None:
        self.notify("Đang tải gói Real-ESRGAN Vulkan (~45MB) vào bin/...")
        self.runner.submit(
            self.ctx.enhancer.download_vulkan_pack(),
            on_success=lambda exe_p: (
                self.ctx.refresh_hardware_report(),
                self.on_hardware_refresh() if self.on_hardware_refresh else None,
                QMessageBox.information(self, "Tải Thành Công", f"Đã cài nhân AI Vulkan tại:\n{exe_p}"),
            ),
            on_error=lambda e: QMessageBox.warning(self, "Tải Gói Vulkan Lỗi", str(e)),
        )

    def _save_core_config(self) -> None:
        if not self.ctx.config.vpn.enforce_mandatory_vpn:
            self.ctx.config.use_mock_muse = self.mock_chk.isChecked()
        self.ctx.config.muse.prefer_pure_noise_protocol = self.noise_chk.isChecked()
        self.ctx.config.muse.local_api_enabled = self.api_en_chk.isChecked()
        self.ctx.config.muse.local_api_port = int(self.api_port_spin.value())
        self.ctx.config.muse.local_api_key = self.api_key_edit.text().strip()
        self.ctx.config.video.prefer_nvenc = self.nvenc_chk.isChecked()
        self.ctx.config.video.smart_anti_glitch_trim = self.trim_chk.isChecked()
        self.ctx.config.video.watermark_logo_path = self.logo_edit.text().strip()
        raw_out = self.out_dir_edit.text().strip()
        default_out = str((self.ctx.config.storage_path / "outputs").resolve())
        self.ctx.config.app.output_dir = "" if (not raw_out or raw_out == default_out) else raw_out
        self.ctx.config.ensure_directories()
        self.ctx.config.muse.base_url = self.base_url_edit.text().strip()
        self.ctx.config.scheduler.max_concurrency = int(self.conc_spin.value())
        self.ctx.config.scheduler.account_strategy = str(self.strat_combo.currentData())
        self.ctx.config.scheduler.submit_jitter_min_sec = float(self.jmin_spin.value())
        self.ctx.config.scheduler.submit_jitter_max_sec = float(self.jmax_spin.value())
        self.ctx.config.ai.llm_provider = str(self.llm_prov_combo.currentData())
        self.ctx.config.ai.llm_api_key = self.llm_key_edit.text().strip()
        self.ctx.config.ai.tts_provider = str(self.tts_prov_combo.currentData())
        self.ctx.config.ai.elevenlabs_api_key = self.el_key_edit.text().strip()
        self.ctx.config.ai.lipsync_api_key = self.ls_key_edit.text().strip()
        self.ctx.config.telegram.enabled = self.tg_en_chk.isChecked()
        self.ctx.config.telegram.bot_token = self.tg_tok_edit.text().strip()
        self.ctx.config.telegram.chat_id = self.tg_chat_edit.text().strip()
        saved = self.ctx.config.save()
        if self.ctx.config.muse.local_api_enabled and not self.ctx.local_api.is_running:
            self.runner.submit(self.ctx.local_api.start())
        elif not self.ctx.config.muse.local_api_enabled and self.ctx.local_api.is_running:
            self.runner.submit(self.ctx.local_api.stop())
        self.ctx.refresh_hardware_report()
        if self.on_hardware_refresh:
            self.on_hardware_refresh()
        self.notify(f"Đã lưu cấu hình xuống {saved}")

    def _save_and_test_telegram(self) -> None:
        self._save_core_config()
        if not self.ctx.config.telegram.bot_token or not self.ctx.config.telegram.chat_id:
            QMessageBox.warning(self, "Thiếu Token", "Hãy nhập Telegram Bot Token và Chat ID trước.")
            return
        self.runner.submit(
            self.ctx.notifier.send_test_message(),
            on_success=lambda ok: QMessageBox.information(
                self,
                "Telegram Test",
                "Gửi tin nhắn test Telegram thành công!" if ok else "Gửi thất bại — kiểm tra lại Token/Chat ID.",
            ),
            on_error=lambda e: QMessageBox.warning(self, "Telegram Lỗi", str(e)),
        )

    def _copy_local_api_info(self) -> None:
        port = self.ctx.local_api.bound_port or int(self.api_port_spin.value())
        key = self.api_key_edit.text().strip()
        info = f"Base URL: http://127.0.0.1:{port}/v1 | API Key: {key}"
        QApplication.clipboard().setText(f"http://127.0.0.1:{port}/v1")
        self.notify(f"Đã copy Base URL cổng Muse2API nội bộ: http://127.0.0.1:{port}/v1")
        QMessageBox.information(
            self,
            "Cổng Muse2API Nội Bộ (Tương Thích OpenAI & MoonReel)",
            f"{info}\n\n"
            f"• Chat LLM: POST http://127.0.0.1:{port}/v1/chat/completions\n"
            f"• Tạo Ảnh Multi-Ref: POST http://127.0.0.1:{port}/v1/images/generations\n"
            f"• Tạo Video Hàng Loạt: POST http://127.0.0.1:{port}/v1/videos/generations\n"
            f"• Trạng Thái Dàn Acc: GET http://127.0.0.1:{port}/v1/pool/status",
        )

    def _open_hma_app(self) -> None:
        if launch_hma_gui(self.ctx.config.vpn.hma_exe_path):
            self.notify("Đã mở bảng điều khiển VPN trên máy.")
        else:
            QMessageBox.warning(self, "Không tìm thấy HMA", "Hãy bật bất kỳ ứng dụng VPN nào trên máy (NordVPN, Surfshark, HMA, WireGuard...).")

    def _copy_exe_path(self) -> None:
        exe_path = str(Path(sys.executable).resolve())
        QApplication.clipboard().setText(exe_path)
        self.notify(f"Đã copy đường dẫn vào Clipboard: {exe_path}")
        QMessageBox.information(
            self,
            "Đã Copy Đường Dẫn Cho HMA Split Tunneling",
            f"Đã copy:\n{exe_path}\n\n"
            "Mở HMA -> Settings -> Split Tunneling -> Chỉ cho ứng dụng được chọn đi qua VPN -> Dán đường dẫn này vào.",
        )

    def _import_ovpn_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Chọn các file cấu hình HMA Singapore (.ovpn)",
            "",
            "OpenVPN Config (*.ovpn *.conf)",
        )
        for f in files:
            src = Path(f)
            shutil.copy2(src, self.ctx.config.hma_ovpn_path / src.name)
        if files:
            self.notify(f"Đã nạp {len(files)} file .ovpn vào kho.")
            self.refresh_hma_status()

    def _apply_vpn(self) -> None:
        self.ctx.config.vpn.provider = str(self.prov_combo.currentData())
        self.ctx.config.vpn.socks_port = int(self.socks_spin.value())
        self.ctx.config.vpn.require_sg_exit = self.sg_only_chk.isChecked()
        self.ctx.config.vpn.block_vn_exit = True
        self.ctx.config.vpn.bind_hma_interface = self.bind_if_chk.isChecked()
        self.ctx.config.vpn.rotate_ip_on_account_switch = self.rot_ip_chk.isChecked()
        self.ctx.config.vpn.enforce_real_vpn_in_mock = self.real_hma_chk.isChecked()
        if self.ctx.config.vpn.rotate_ip_on_account_switch and self.ctx.config.vpn.provider in ("hma_app", "hma_ovpn"):
            self.ctx.config.scheduler.max_concurrency = 1
            self.conc_spin.setValue(1)

        sb_raw = self.singbox_key_edit.text().strip()
        if sb_raw and self.ctx.config.vpn.provider == "singbox":
            try:
                self.ctx.vpn.write_singbox_config(sb_raw)
            except Exception as exc:
                QMessageBox.critical(self, "Cấu hình sing-box không hợp lệ", str(exc))
                return

        self.ctx.config.save()

        async def _coro():
            await self.ctx.vpn.restart_tunnel()
            if self.ctx.vpn.provider != "proxy_only":
                return await self.ctx.vpn.ensure_safe_exit()
            return None

        self.runner.submit(
            _coro(),
            on_success=lambda res: (
                self.refresh_hma_status(),
                self.notify(
                    f"Kết nối [{self.ctx.vpn.provider.upper()}] an toàn"
                    + (f" • IP: {res.ip} ({res.country_code})" if res else "")
                ),
            ),
            on_error=lambda e: (
                self.refresh_hma_status(),
                QMessageBox.warning(
                    self,
                    "Cầu Dao Bảo Vệ Đã Khóa",
                    f"Chưa xác thực được kết nối VPN ngoài Việt Nam:\n{e}",
                ),
            ),
        )

    def _compare_ips(self) -> None:
        self.ip_result_lbl.setText("Đang kiểm tra trực tiếp trên Internet (Mạng Máy vs Đường Ống Tool)...")
        self.refresh_hma_status()

        def _on_ok(comp: dict) -> None:
            d = comp["direct"]
            v = comp["vpn"]
            d_str = f"{d.ip} ({d.country_code})" if d.ok else f"Lỗi ({d.error})"
            v_str = (
                f"{v.ip} ({v.country_code}{'•MOCK' if v.is_mock else ''})"
                if v.ok
                else f"Lỗi ({v.error})"
            )
            self.ip_result_lbl.setText(
                f"Mạng Máy: {d_str}  |  Tool [{self.ctx.vpn.provider.upper()}]: {v_str}\n"
                f"➜ {comp['routing_label']}"
            )

        self.runner.submit(
            self.ctx.vpn.compare_direct_vs_vpn(force_real=True),
            on_success=_on_ok,
            on_error=lambda e: self.ip_result_lbl.setText(f"Lỗi kiểm tra IP: {e}"),
        )

    def refresh_hma_status(self) -> None:
        uni = self.ctx.vpn.get_universal_vpn_status()
        exit_res = self.ctx.vpn.last_exit_result
        if uni.active_adapters:
            names = ", ".join(f"{a.description or a.friendly_name} ({', '.join(a.ipv4_addresses[:1])})" for a in uni.active_adapters[:2])
            ad_line = f"<b style='color:#34D399;'>ĐÃ PHÁT HIỆN CARD VPN</b> — {names}"
        elif uni.system_proxy_url:
            ad_line = f"<b style='color:#34D399;'>ĐÃ PHÁT HIỆN SYSTEM PROXY</b> — {uni.system_proxy_url}"
        else:
            ad_line = "<b style='color:#FBBF24;'>Chưa thấy card VPN cục bộ</b> (Đang kiểm tra qua IP thoát thực tế)"

        if exit_res and exit_res.ok and exit_res.country_code.upper() not in ("VN", "CN"):
            ip_line = (
                f"<b style='color:#34D399;'>HỢP LỆ NGOÀI VIỆT NAM: {exit_res.ip} ({exit_res.country_code})</b> "
                f"— {exit_res.org or 'Đã mở khóa an toàn'}"
            )
        elif exit_res and exit_res.ok:
            ip_line = (
                f"<b style='color:#FB7185;'>ĐANG BỊ CHẶN: {exit_res.ip} ({exit_res.country_code})</b> "
                f"— Bắt buộc bật VPN sang Singapore hoặc quốc gia ngoài Việt Nam!"
            )
        else:
            ip_line = "<b style='color:#FBBF24;'>Đang chờ kiểm tra IP thoát...</b>"

        rule_txt = "Chỉ Singapore (SG)" if self.ctx.config.vpn.require_sg_exit else "Mọi quốc gia ngoài Việt Nam (SG, US, JP, KR, TW, EU...)"
        self.hma_box.setText(
            f"<b style='color:#F8FAFC;'>Chính sách bắt buộc:</b> "
            f"<span style='color:#22D3EE;'>{rule_txt}</span><br>"
            f"• Thiết bị VPN / Proxy trên máy: {ad_line}<br>"
            f"• Trạng thái IP thoát hiện tại: {ip_line}<br>"
            f"• Hỗ trợ: NordVPN, Surfshark, ExpressVPN, HMA, ProtonVPN, WireGuard, OpenVPN, V2RayN, Clash, WARP+..."
        )

    def refresh_logs(self) -> None:
        text = "\n".join(self.ctx.log_buffer.get_lines(limit=160)) or "(Chưa có log hệ thống)"
        if self.log_view.toPlainText() != text:
            self.log_view.setPlainText(text)
            sb = self.log_view.verticalScrollBar()
            sb.setValue(sb.maximum())
