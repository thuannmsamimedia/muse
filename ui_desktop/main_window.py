from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from core.context import StudioContext
from ui_desktop.accounts_tab import AccountsTab
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.characters_tab import CharactersTab
from ui_desktop.film_tab import FilmTab
from ui_desktop.gallery_tab import GalleryTab
from ui_desktop.hardware_dialog import HardwareReadinessDialog
from ui_desktop.icons import svg_icon, svg_pixmap
from ui_desktop.settings_tab import SettingsTab
from ui_desktop.studio_tab import StudioTab
from ui_desktop.theme import STUDIO_STYLESHEET, make_badge, style_badge
from ui_desktop.widgets import SidebarNavButton, icon_btn


class _SidebarStackAdapter(QStackedWidget):
    """QStackedWidget with tab-compatible helpers (count, setCurrentIndex) for clean navigation."""

    tab_switched = Signal(int)

    def __init__(self, nav_buttons: list[SidebarNavButton], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._nav_buttons = nav_buttons
        self.currentChanged.connect(self._sync_nav)

    def _sync_nav(self, idx: int) -> None:
        for i, btn in enumerate(self._nav_buttons):
            btn.blockSignals(True)
            btn.setChecked(i == idx)
            btn._update_visual(i == idx)
            btn.blockSignals(False)
        self.tab_switched.emit(idx)


PAGE_META = [
    ("users", "Quản Lý Tài Khoản", "Dàn tài khoản & Limit 5h", "Quản Lý Dàn Tài Khoản"),
    ("layers", "Kho Nguyên Liệu", "@Nhân vật • #Sản phẩm", "Kho Nguyên Liệu Đồng Nhất"),
    ("sparkles", "Xưởng Tạo Video", "Văn bản • Hình ảnh • AI", "Xưởng Tạo Video AI"),
    ("film", "Phòng Dựng & Xuất", "Ghép phim, CapCut & 4K", "Phòng Dựng & Xuất Video"),
    ("sliders", "Cài Đặt & Mạng VPN", "Bắt buộc VPN ngoài VN", "Cài Đặt & Kiểm Soát Mạng VPN"),
]

FILM_PAGES = [
    ("film", "Tạo phim", "Ảnh, Codex và Muse", "Dựng phim từ ảnh"),
    ("users", "Tài khoản Muse", "Phiên đăng nhập", "Tài khoản Muse"),
    ("sliders", "Cài đặt", "Mạng và nơi lưu", "Cài đặt Muse"),
]

PROVIDER_SHORT_VI = {
    "any_vpn": "MỌI VPN",
    "hma_app": "HMA VPN",
    "hma_ovpn": "OPENVPN",
    "singbox": "VPS RIÊNG",
    "proxy_only": "PROXY RIÊNG",
}

SCHED_STATE_VI = {
    "running": ("ĐANG CHẠY", "green"),
    "paused": ("TẠM DỪNG", "amber"),
    "paused_waiting_quota": ("CHỜ HỒI HẠN MỨC", "amber"),
    "stopped": ("ĐANG DỪNG", "slate"),
}


class MainWindow(QMainWindow):
    """Obsidian Dark Cinema Commercial Desktop Window (PySide6 / Qt6) with Mandatory Non-VN VPN Lock Gate."""

    kill_switch_changed_sig = Signal(bool, str)

    def __init__(
        self,
        ctx: StudioContext,
        runner: AsyncioEngineRunner,
        *,
        enable_startup_hw_popup: bool = True,
        film_only: bool = False,
    ) -> None:
        super().__init__()
        self.ctx = ctx
        self.runner = runner
        self._film_only = film_only
        self._pages = FILM_PAGES if film_only else PAGE_META
        self._vpn_gate_probe_inflight: bool = False
        self._vpn_gate_recheck_queued: bool = False
        self._startup_post_unlock_done: bool = False
        self._enable_startup_hw_popup: bool = enable_startup_hw_popup

        self.setWindowTitle("Muse Studio Pro — Phần Mềm Sản Xuất Video AI Đa Tài Khoản")
        self.resize(1460, 900)
        self.setMinimumSize(*(1050, 700) if film_only else (1240, 760))
        self.setStyleSheet(STUDIO_STYLESHEET)

        self._root_gate_stack = QStackedWidget()
        self.setCentralWidget(self._root_gate_stack)

        # Page 0: Full-Window Mandatory Non-VN VPN Security Lock Screen
        self.vpn_gate_page = self._build_vpn_lock_gate_page()
        self._root_gate_stack.addWidget(self.vpn_gate_page)

        # Page 1: Full Studio Workspace
        central = QWidget()
        self._root_gate_stack.addWidget(central)
        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        # ==============================================================
        # 1. Left Vertical Navigation Sidebar Rail (CapCut / Runway Style)
        # ==============================================================
        sidebar = QFrame()
        sidebar.setObjectName("SidebarRail")
        sidebar.setFixedWidth(193 if film_only else 238)
        sb_lay = QVBoxLayout(sidebar)
        sb_lay.setContentsMargins(14, 16, 14, 14)
        sb_lay.setSpacing(8)

        # Brand Logo Block
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        logo_box = QLabel()
        logo_box.setFixedSize(36, 36)
        logo_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo_box.setPixmap(svg_pixmap("logo", "#FFFFFF", 20))
        logo_box.setStyleSheet(
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #6366F1, stop:1 #06B6D4);"
            "border-radius: 9px;"
        )
        brand_txt = QVBoxLayout()
        brand_txt.setSpacing(0)
        b_name = QLabel("MUSE STUDIO")
        b_name.setStyleSheet("color: #F8FAFC; font-size: 14.5px; font-weight: 800; letter-spacing: 0.8px;")
        b_ver = QLabel("BẢN THƯƠNG MẠI CAO CẤP")
        b_ver.setStyleSheet("color: #818CF8; font-size: 10px; font-weight: 700; letter-spacing: 0.4px;")
        brand_txt.addWidget(b_name)
        if not film_only:
            brand_txt.addWidget(b_ver)
        brand_row.addWidget(logo_box)
        brand_row.addLayout(brand_txt, 1)
        sb_lay.addLayout(brand_row)
        sb_lay.addSpacing(10)

        nav_sect = QLabel("DANH MỤC CHỨC NĂNG")
        nav_sect.setStyleSheet("color: #475569; font-size: 10.5px; font-weight: 800; letter-spacing: 0.8px; padding-left: 4px;")
        if not film_only:
            sb_lay.addWidget(nav_sect)

        self._nav_buttons: list[SidebarNavButton] = []
        self._btn_group = QButtonGroup(self)
        self._btn_group.setExclusive(True)

        for idx, (ic_name, title, sub, _hdr) in enumerate(self._pages):
            nbtn = SidebarNavButton(ic_name, title, sub)
            self._btn_group.addButton(nbtn, idx)
            self._nav_buttons.append(nbtn)
            sb_lay.addWidget(nbtn)

        sb_lay.addSpacing(6)
        self.sidebar_skills_btn = icon_btn("Kho Tuyệt Kỹ Video AI", "wand", variant="primary")
        self.sidebar_skills_btn.setMinimumHeight(36)
        self.sidebar_skills_btn.setToolTip(
            "Mở Kho Tuyệt Kỹ Video AI tổng hợp từ GitHub & diễn đàn (16+ Skill, 16 Đạo Diễn, Bác Sĩ Prompt, Mổ Xẻ Video Viral, FPV)"
        )
        self.sidebar_skills_btn.clicked.connect(self._open_skills_hub_from_sidebar)
        if not film_only:
            sb_lay.addWidget(self.sidebar_skills_btn)

        sb_lay.addStretch(1)

        # Sidebar Bottom Hardware & GPU Card
        hw_card = QFrame()
        hw_card.setObjectName("SubCard")
        hw_lay = QVBoxLayout(hw_card)
        hw_lay.setContentsMargins(11, 10, 11, 10)
        hw_lay.setSpacing(6)

        hw_hdr = QHBoxLayout()
        hw_ic = QLabel()
        hw_ic.setPixmap(svg_pixmap("cpu", "#34D399", 15))
        hw_title = QLabel("PHẦN CỨNG MÁY")
        hw_title.setStyleSheet("color: #94A3B8; font-size: 10.5px; font-weight: 800; letter-spacing: 0.5px;")
        hw_hdr.addWidget(hw_ic)
        hw_hdr.addWidget(hw_title)
        hw_hdr.addStretch()
        hw_lay.addLayout(hw_hdr)

        self.sb_gpu_lbl = QLabel("Đang kiểm tra GPU...")
        self.sb_gpu_lbl.setWordWrap(True)
        self.sb_gpu_lbl.setStyleSheet("color: #E2E8F0; font-size: 11.5px; font-weight: 600;")
        hw_lay.addWidget(self.sb_gpu_lbl)

        self.hw_btn = QPushButton("Kiểm Định 15 Tính Năng")
        self.hw_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hw_btn.clicked.connect(self._open_hardware_dialog)
        hw_lay.addWidget(self.hw_btn)
        if not film_only:
            sb_lay.addWidget(hw_card)

        shell.addWidget(sidebar)

        # ==============================================================
        # 2. Right Workspace Area (Top Telemetry Bar + Warning Strip + Stacked Pages)
        # ==============================================================
        right_area = QFrame()
        right_area.setObjectName("WorkspacePage")
        right_lay = QVBoxLayout(right_area)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(0)

        # Top Telemetry Header
        header = QFrame()
        header.setObjectName("TopHeader")
        header.setFixedHeight(58)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(18, 8, 18, 8)
        hl.setSpacing(6)

        self.page_heading_lbl = QLabel(self._pages[0][3])
        self.page_heading_lbl.setObjectName("PageTitle")
        hl.addWidget(self.page_heading_lbl)
        hl.addStretch()

        self.mock_badge = make_badge("THỬ NGHIỆM", "purple")
        prov_vi = PROVIDER_SHORT_VI.get(self.ctx.vpn.provider, self.ctx.vpn.provider.upper())
        self.net_badge = make_badge(f"MẠNG: {prov_vi}", "slate")
        self.ip_badge = make_badge("IP: Đang kiểm tra...", "teal")
        self.ks_badge = make_badge("CẦU DAO: AN TOÀN", "green")
        self.quota_badge = make_badge("Điểm: 0/0", "indigo")
        self.sched_badge = make_badge("ĐANG DỪNG", "slate")

        check_ip_btn = icon_btn("Kiểm Tra VPN", "shield", variant="teal", icon_color="#22D3EE")
        check_ip_btn.clicked.connect(self._verify_ip_now)

        self.sched_btn = icon_btn("Chạy Hàng Đợi", "play", variant="success", icon_color="#FFFFFF")
        self.sched_btn.clicked.connect(self._toggle_scheduler)

        hl.addWidget(self.mock_badge)
        if not film_only:
            hl.addWidget(self.net_badge)
            hl.addWidget(self.ip_badge)
            hl.addWidget(self.ks_badge)
        hl.addWidget(self.quota_badge)
        hl.addWidget(self.sched_badge)
        if not film_only:
            hl.addWidget(check_ip_btn)
        hl.addWidget(self.sched_btn)
        right_lay.addWidget(header)

        # Persistent Upfront Warning Strip (Shown automatically on weak PCs)
        self.hw_warn_strip = QFrame()
        self.hw_warn_strip.setStyleSheet(
            "background-color: rgba(244, 63, 94, 0.14); border-bottom: 1px solid rgba(244, 63, 94, 0.42);"
        )
        wsl = QHBoxLayout(self.hw_warn_strip)
        wsl.setContentsMargins(20, 7, 20, 7)
        warn_ic = QLabel()
        warn_ic.setPixmap(svg_pixmap("alert", "#FB7185", 16))
        self.hw_warn_lbl = QLabel("")
        self.hw_warn_lbl.setStyleSheet("color: #FDA4AF; font-weight: 600; font-size: 12px;")
        self.hw_warn_lbl.setWordWrap(True)
        btn_detail = icon_btn("Xem Tính Năng Thiếu", "cpu", variant="danger", icon_color="#FB7185")
        btn_detail.clicked.connect(self._open_hardware_dialog)
        wsl.addWidget(warn_ic)
        wsl.addWidget(self.hw_warn_lbl, 1)
        wsl.addWidget(btn_detail)
        self.hw_warn_strip.setVisible(False)
        right_lay.addWidget(self.hw_warn_strip)

        # Stacked Pages Container
        self.tabs = _SidebarStackAdapter(self._nav_buttons)
        self.accounts_tab = AccountsTab(self.ctx, self.runner, self.show_status)
        self.settings_tab = SettingsTab(
            self.ctx,
            self.runner,
            self.show_status,
            on_hardware_refresh=self._on_settings_saved,
            film_only=film_only,
        )
        if film_only:
            self.film_tab = FilmTab(self.ctx, self.runner, self.show_status)
            self.tabs.addWidget(self.film_tab)
            self.tabs.addWidget(self.accounts_tab)
        else:
            self.gallery_tab = GalleryTab(
                self.ctx, self.runner, self.show_status,
                on_output_dir_changed=self._sync_output_dir_views,
            )
            self.studio_tab = StudioTab(
                self.ctx, self.runner, self.show_status,
                on_open_gallery_project=self._open_project_in_gallery,
                on_output_dir_changed=self._sync_output_dir_views,
            )
            self.characters_tab = CharactersTab(
                self.ctx, self.runner, self.show_status,
                on_characters_changed=self.studio_tab.reload_characters,
            )
            self.tabs.addWidget(self.accounts_tab)
            self.tabs.addWidget(self.characters_tab)
            self.tabs.addWidget(self.studio_tab)
            self.tabs.addWidget(self.gallery_tab)
        self.tabs.addWidget(self.settings_tab)

        self._btn_group.idClicked.connect(self.tabs.setCurrentIndex)
        self.tabs.tab_switched.connect(self._on_tab_changed)
        self._nav_buttons[0].setChecked(True)

        page_pad = QWidget()
        pp_lay = QVBoxLayout(page_pad)
        pp_lay.setContentsMargins(16, 12, 16, 10)
        pp_lay.addWidget(self.tabs, 1)
        right_lay.addWidget(page_pad, 1)

        shell.addWidget(right_area, 1)

        # Status Bar
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.show_status("Hệ thống Muse Studio Pro đã sẵn sàng hoạt động.")

        # Periodic Refresh Timer
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick_refresh)
        self._timer.start(1800)

        self.refresh_hardware_banner()
        self.refresh_header()

        self.kill_switch_changed_sig.connect(self._on_kill_switch_changed_ui)
        self.ctx.vpn.on_kill_switch_change(
            lambda active, reason: self.kill_switch_changed_sig.emit(bool(active), str(reason or ""))
        )

        self._gate_timer = QTimer(self)
        self._gate_timer.timeout.connect(self._poll_vpn_gate_unlock)

        if self._requires_mandatory_vpn_gate():
            exit_res = self.ctx.vpn.last_exit_result
            if exit_res is not None and self.ctx.vpn._is_valid_exit(exit_res) and not self.ctx.vpn.kill_switch_active:
                self._unlock_vpn_gate_ui()
            else:
                self._engage_vpn_gate_ui("Đang kiểm tra kết nối VPN ngoài Việt Nam...")
                QTimer.singleShot(150, self._poll_vpn_gate_unlock)
        else:
            self._root_gate_stack.setCurrentIndex(1)
            self._run_post_unlock_startup_hooks()

    @property
    def is_vpn_locked(self) -> bool:
        return self._root_gate_stack.currentIndex() == 0

    def _requires_mandatory_vpn_gate(self) -> bool:
        return bool(
            self.ctx.config.vpn.enforce_mandatory_vpn
            and not self.ctx.vpn.bypass_gate
            and (not self.ctx.config.use_mock_muse or self.ctx.config.vpn.enforce_real_vpn_in_mock)
        )

    def _build_vpn_lock_gate_page(self) -> QWidget:
        page = QFrame()
        page.setObjectName("WorkspacePage")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(32, 32, 32, 32)
        outer.addStretch(1)

        row = QHBoxLayout()
        row.addStretch(1)

        card = QFrame()
        card.setObjectName("Card")
        card.setFixedWidth(680)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(34, 30, 34, 30)
        cl.setSpacing(14)

        top_badge_row = QHBoxLayout()
        top_badge_row.setSpacing(10)
        shield_box = QLabel()
        shield_box.setFixedSize(46, 46)
        shield_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        shield_box.setPixmap(svg_pixmap("shield", "#FB7185", 24))
        shield_box.setStyleSheet(
            "background-color: rgba(244, 63, 94, 0.16); border: 1px solid rgba(244, 63, 94, 0.45); border-radius: 12px;"
        )
        self.gate_pill = make_badge("CỔNG BẢO VỆ BẮT BUỘC: CHƯA KẾT NỐI VPN NGOÀI VIỆT NAM", "red")
        top_badge_row.addWidget(shield_box)
        top_badge_row.addWidget(self.gate_pill)
        top_badge_row.addStretch()
        cl.addLayout(top_badge_row)

        heading = QLabel("Bắt Buộc Bật VPN Ngoài Việt Nam Để Sử Dụng")
        heading.setStyleSheet("color: #F8FAFC; font-size: 22px; font-weight: 800;")
        heading.setWordWrap(True)
        cl.addWidget(heading)

        desc = QLabel(
            "Để bảo vệ dàn tài khoản Muse.ai không bị khóa vùng, phần mềm yêu cầu kết nối mạng đi qua "
            "<b style='color:#22D3EE;'>Singapore</b> (khuyên dùng) hoặc <b style='color:#34D399;'>bất kỳ quốc gia nào "
            "ngoài Việt Nam</b> (Mỹ, Nhật, Hàn, Đài Loan, Châu Âu...).<br><br>"
            "• Tương thích tự động với <b>mọi phần mềm VPN</b>: NordVPN, Surfshark, ExpressVPN, HMA, ProtonVPN, "
            "WireGuard, OpenVPN, V2RayN, Clash, WARP+...<br>"
            "• Ngay khi bạn bật VPN lên, màn hình này sẽ <b>tự động nhận diện và mở khóa sau 4 giây</b>."
        )
        desc.setTextFormat(Qt.TextFormat.RichText)
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #CBD5E1; font-size: 13px; line-height: 1.5;")
        cl.addWidget(desc)

        self.gate_diag_lbl = QLabel("Đang kiểm tra địa chỉ IP thoát hiện tại...")
        self.gate_diag_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.gate_diag_lbl.setWordWrap(True)
        self.gate_diag_lbl.setStyleSheet(
            "background-color: #090D16; border: 1px solid #24324B; border-radius: 10px; "
            "padding: 14px; color: #E2E8F0; font-size: 12.5px;"
        )
        cl.addWidget(self.gate_diag_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.gate_retry_btn = icon_btn("Kiểm Tra VPN && Mở Khóa Ngay", "shield", variant="success", icon_color="#FFFFFF")
        self.gate_retry_btn.setMinimumHeight(40)
        self.gate_retry_btn.clicked.connect(self._poll_vpn_gate_unlock)

        self.gate_vps_btn = icon_btn("Cấu Hình Khóa VPS (VLESS / Trojan / SS)", "globe", variant="secondary", icon_color="#CBD5E1")
        self.gate_vps_btn.setMinimumHeight(40)
        self.gate_vps_btn.clicked.connect(self._configure_vps_from_gate)

        btn_row.addWidget(self.gate_retry_btn, 2)
        btn_row.addWidget(self.gate_vps_btn, 1)
        cl.addLayout(btn_row)

        self.gate_skip_btn = icon_btn("Bỏ Qua, Dùng IP Hiện Tại", "globe", variant="secondary", icon_color="#CBD5E1")
        self.gate_skip_btn.setMinimumHeight(36)
        self.gate_skip_btn.clicked.connect(self._skip_vpn_gate)
        cl.addWidget(self.gate_skip_btn)

        row.addWidget(card)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)
        return page

    def _engage_vpn_gate_ui(self, reason: str = "") -> None:
        if not self._requires_mandatory_vpn_gate():
            return
        if self.ctx.scheduler.state in ("running", "paused_waiting_quota"):
            self.ctx.scheduler.pause()
        uni = self.ctx.vpn.get_universal_vpn_status()
        exit_res = self.ctx.vpn.last_exit_result
        if exit_res and exit_res.ok:
            ip_html = f"<b style='color:#FB7185;'>{exit_res.ip} ({exit_res.country_code})</b> — {exit_res.org or 'Mạng gốc'}"
        else:
            ip_html = "<b style='color:#FBBF24;'>Chưa kết nối / Đang dò IP...</b>"
        tun_html = (
            f"<span style='color:#34D399;'>{uni.summary_vi}</span>"
            if uni.has_detected_tunnel
            else "<span style='color:#FBBF24;'>Chưa phát hiện VPN bật trên máy</span>"
        )
        extra_html = f"<br>• Chi tiết: <span style='color:#FDA4AF;'>{reason}</span>" if reason else ""
        self.gate_diag_lbl.setText(
            f"• IP & Quốc gia phát hiện: {ip_html}<br>"
            f"• Thiết bị VPN / Proxy trên máy: {tun_html}"
            f"{extra_html}"
        )
        self._root_gate_stack.setCurrentIndex(0)
        if not self._gate_timer.isActive():
            self._gate_timer.start(4000)

    def _unlock_vpn_gate_ui(self) -> None:
        if self._gate_timer.isActive():
            self._gate_timer.stop()
        self._root_gate_stack.setCurrentIndex(1)
        self.refresh_header()
        self.settings_tab.refresh_hma_status()
        exit_res = self.ctx.vpn.last_exit_result
        if exit_res and exit_res.ok:
            self.show_status(
                f"Đã mở khóa VPN an toàn: {exit_res.ip} ({exit_res.country_code}) — Sẵn sàng sử dụng!"
            )
        self._run_post_unlock_startup_hooks()

    def _run_post_unlock_startup_hooks(self) -> None:
        if self._startup_post_unlock_done or not self._enable_startup_hw_popup:
            return
        self._startup_post_unlock_done = True
        if (
            not self._film_only
            and self.ctx.config.ai.show_hardware_warning_on_startup
            and self.ctx.hardware_report.has_warnings
        ):
            QTimer.singleShot(350, self._open_hardware_dialog)
        if not self.ctx.config.use_mock_muse:
            QTimer.singleShot(1400, self._auto_sync_quotas_on_startup)

    def _on_kill_switch_changed_ui(self, active: bool, reason: str) -> None:
        self.refresh_header()
        if active and self._requires_mandatory_vpn_gate():
            self._engage_vpn_gate_ui(reason)
        elif not active and self.is_vpn_locked:
            self._unlock_vpn_gate_ui()

    def _poll_vpn_gate_unlock(self) -> None:
        if self._vpn_gate_probe_inflight:
            self._vpn_gate_recheck_queued = True
            return
        self._vpn_gate_probe_inflight = True
        self._vpn_gate_recheck_queued = False
        self.gate_retry_btn.setEnabled(False)
        self.gate_retry_btn.setText("Đang Kiểm Tra IP VPN...")

        def _done_ok(_res) -> None:
            self._vpn_gate_probe_inflight = False
            self._vpn_gate_recheck_queued = False
            self.gate_retry_btn.setEnabled(True)
            self.gate_retry_btn.setText("Kiểm Tra VPN && Mở Khóa Ngay")
            self._unlock_vpn_gate_ui()

        def _done_err(err: BaseException) -> None:
            self._vpn_gate_probe_inflight = False
            self.gate_retry_btn.setEnabled(True)
            self.gate_retry_btn.setText("Kiểm Tra VPN && Mở Khóa Ngay")
            self._engage_vpn_gate_ui(str(err))
            if self._vpn_gate_recheck_queued:
                self._vpn_gate_recheck_queued = False
                QTimer.singleShot(0, self._poll_vpn_gate_unlock)

        self.runner.submit(
            self.ctx.vpn.ensure_safe_exit(force_real=True),
            on_success=_done_ok,
            on_error=_done_err,
        )

    def _skip_vpn_gate(self) -> None:
        self.ctx.vpn.bypass_gate = True
        self.gate_skip_btn.setEnabled(False)

        def _done_ok(_res) -> None:
            self.gate_skip_btn.setEnabled(True)
            if self.is_vpn_locked:
                self._unlock_vpn_gate_ui()
            self.refresh_header()
            self.show_status("Đã bỏ qua kiểm tra VPN — Muse.ai thấy IP hiện tại của bạn.")

        def _done_err(err: BaseException) -> None:
            self.ctx.vpn.bypass_gate = False
            self.gate_skip_btn.setEnabled(True)
            self._engage_vpn_gate_ui(str(err))

        self.runner.submit(
            self.ctx.vpn.ensure_safe_exit(force_real=True),
            on_success=_done_ok,
            on_error=_done_err,
        )

    def _configure_vps_from_gate(self) -> None:
        key_txt, ok = QInputDialog.getText(
            self,
            "Cấu Hình Máy Chủ VPS Quốc Tế (Sing-box)",
            "Dán khóa vless://, trojan:// hoặc ss:// (Bỏ trống để quay về chế độ Tự nhận mọi VPN trên máy):",
        )
        if not ok:
            return
        cleaned = key_txt.strip()
        if not cleaned:
            self.ctx.config.vpn.provider = "any_vpn"
            self.ctx.config.save()
            self.runner.submit(self.ctx.vpn.restart_tunnel(), on_success=lambda _: self._poll_vpn_gate_unlock())
            return
        try:
            self.ctx.vpn.write_singbox_config(cleaned)
            self.ctx.config.vpn.provider = "singbox"
            self.ctx.config.save()
            self.runner.submit(self.ctx.vpn.restart_tunnel(), on_success=lambda _: self._poll_vpn_gate_unlock())
        except Exception as exc:
            QMessageBox.critical(self, "Khóa VPS Không Hợp Lệ", str(exc))

    def _auto_sync_quotas_on_startup(self) -> None:
        if self.ctx.config.use_mock_muse or self.ctx.vpn.kill_switch_active:
            return
        self.runner.submit(
            self.ctx.pool.sync_all_quotas(only_stale_sec=1800.0),
            on_success=lambda rows: (
                self.refresh_header(),
                self.accounts_tab.refresh_data(force=True),
                self.show_status(f"Đã tự động cập nhật hạn mức thật từ Muse.ai cho {len(rows)} tài khoản."),
            )
            if rows
            else None,
            on_error=lambda _e: None,
        )

    def show_status(self, message: str) -> None:
        self.status_bar.showMessage(f"  {message}", 8000)

    def _open_hardware_dialog(self) -> None:
        HardwareReadinessDialog(self.ctx, self.ctx.hardware_report, self).exec()
        self.refresh_hardware_banner()

    def _open_skills_hub_from_sidebar(self) -> None:
        self.tabs.setCurrentIndex(2)
        self.studio_tab.open_skills_hub(initial_tab=0)

    def refresh_hardware_banner(self) -> None:
        if self._film_only:
            return
        rep = self.ctx.hardware_report
        ok_cnt = sum(1 for f in rep.features if f.status in ("READY", "FALLBACK"))
        limited_cnt = sum(1 for f in rep.features if f.status == "LIMITED")
        short_gpu = rep.gpu_name.replace("NVIDIA GeForce ", "")[:24]

        if limited_cnt > 0 or rep.has_warnings:
            self.sb_gpu_lbl.setText(f"{short_gpu}\nRAM {rep.ram_total_gb:.0f}GB • Thiếu {limited_cnt} mục GPU")
            self.hw_btn.setText(f"Cảnh Báo ({limited_cnt} Mục Giới Hạn)")
            self.hw_btn.setObjectName("BtnWarning")
            warn_summary = " | ".join(rep.warnings) if rep.warnings else "Một số tính năng GPU bị giới hạn trên máy này."
            self.hw_warn_lbl.setText(f"CẢNH BÁO PHẦN CỨNG: {warn_summary}")
            self.hw_warn_strip.setVisible(True)
        else:
            vram_txt = f" {rep.vram_mb // 1024}GB" if rep.vram_mb >= 1024 else ""
            self.sb_gpu_lbl.setText(f"{short_gpu}{vram_txt}\nRAM {rep.ram_total_gb:.0f}GB • {ok_cnt}/15 Sẵn Sàng")
            self.hw_btn.setText("15/15 Tính Năng Đạt Chuẩn")
            self.hw_btn.setObjectName("BtnSuccess" if rep.tier == "FULL_STUDIO" else "BtnSecondary")
            self.hw_warn_strip.setVisible(False)

        self.hw_btn.style().unpolish(self.hw_btn)
        self.hw_btn.style().polish(self.hw_btn)

    def _on_tab_changed(self, index: int) -> None:
        if 0 <= index < len(self._pages):
            self.page_heading_lbl.setText(self._pages[index][3])
        if self._film_only:
            if index == 0:
                self.film_tab.refresh()
            elif index == 1:
                self.accounts_tab.refresh_data(force=True)
            elif index == 2:
                self.settings_tab.refresh_hma_status()
                self.settings_tab.refresh_logs()
            return
        if index == 0:
            self.accounts_tab.refresh_data(force=True)
        elif index == 1:
            self.characters_tab.refresh_data()
        elif index == 2:
            self.studio_tab.reload_characters()
            self.studio_tab.refresh_queue(force=True)
        elif index == 3:
            self.gallery_tab.refresh_gallery()
        elif index == 4:
            self.settings_tab.refresh_hma_status()
            self.settings_tab.refresh_logs()

    def _verify_ip_now(self) -> None:
        self.show_status("Đang xác thực kết nối VPN ngoài Việt Nam...")
        self.runner.submit(
            self.ctx.vpn.ensure_safe_exit(force_real=True),
            on_success=lambda res: (
                self.refresh_header(),
                self.settings_tab.refresh_hma_status(),
                QMessageBox.information(
                    self,
                    "Xác Thực VPN Thành Công",
                    f"Đường truyền ngoài Việt Nam an toàn!\nIP Thoát: {res.ip}\nQuốc gia: {res.country_code}\nNhà mạng: {res.org}",
                ),
            ),
            on_error=lambda e: (
                self.refresh_header(),
                self.settings_tab.refresh_hma_status(),
                self._engage_vpn_gate_ui(str(e)),
                QMessageBox.warning(
                    self,
                    "CẦU DAO BẢO VỆ ĐÃ KHÓA",
                    f"Chưa có kết nối VPN ngoài Việt Nam!\n\nChi tiết: {e}\n\n"
                    "Hãy bật phần mềm VPN bất kỳ kết nối sang Singapore, Mỹ, Nhật... rồi kiểm tra lại.",
                ),
            ),
        )

    def _toggle_scheduler(self) -> None:
        if self.ctx.scheduler.state in ("running", "paused_waiting_quota"):
            self.ctx.scheduler.pause()
            self.show_status("Đã tạm dừng hàng đợi tạo video.")
        elif self._film_only:
            self.tabs.setCurrentIndex(0)
            self.film_tab.resume()
        else:
            self.runner.submit(
                self._start_scheduler_async(),
                on_success=lambda _: (
                    self.refresh_header(),
                    self.show_status("Đang chạy hàng đợi sản xuất video tự động."),
                ),
            )
        self.refresh_header()

    async def _start_scheduler_async(self) -> None:
        self.ctx.scheduler.start()

    def refresh_header(self) -> None:
        if self.ctx.config.use_mock_muse:
            style_badge(self.mock_badge, "THỬ NGHIỆM", "purple")
        else:
            style_badge(self.mock_badge, "CHẠY THẬT", "green")

        prov_vi = PROVIDER_SHORT_VI.get(self.ctx.vpn.provider, self.ctx.vpn.provider.upper())
        style_badge(self.net_badge, f"MẠNG: {prov_vi}", "slate")

        exit_res = self.ctx.vpn.last_exit_result
        if exit_res and exit_res.ok:
            suffix = "•Giả lập" if exit_res.is_mock else ""
            if self.ctx.vpn.bypass_gate:
                suffix += "•Bỏ qua khóa"
            cc_ok = self.ctx.vpn._is_valid_exit(exit_res)
            style_badge(
                self.ip_badge,
                f"VPN: {exit_res.ip} ({exit_res.country_code}{suffix})",
                "teal" if cc_ok else "red",
            )
        else:
            style_badge(self.ip_badge, "VPN: Chưa xác thực", "amber")

        if self.ctx.vpn.kill_switch_active:
            style_badge(self.ks_badge, "CẦU DAO: ĐÃ KHÓA", "red")
        else:
            style_badge(self.ks_badge, "CẦU DAO: AN TOÀN", "green")

        fleet = self.ctx.pool.get_fleet_summary()
        if self.ctx.config.use_mock_muse:
            quota_lbl = f"Điểm: {fleet.remaining_credits}/{fleet.total_capacity}"
        elif fleet.measured_accounts > 0:
            quota_lbl = f"Tuần: {fleet.remaining_pct:.0f}% • 5h:{fleet.videos_5h}"
        else:
            quota_lbl = f"Tuần: Chưa đo • 5h:{fleet.videos_5h}"
        style_badge(
            self.quota_badge,
            quota_lbl,
            "indigo" if fleet.remaining_pct >= 10 or fleet.total_capacity == 0 else "amber",
        )

        st = self.ctx.scheduler.state
        st_label, st_color = SCHED_STATE_VI.get(st, ("ĐANG DỪNG", "slate"))
        style_badge(self.sched_badge, st_label, st_color)

        active = st in ("running", "paused_waiting_quota")
        self.sched_btn.setText("Tạm Dừng Chạy" if active else "Chạy Hàng Đợi")
        self.sched_btn.setIcon(svg_icon("pause" if active else "play", "#FFFFFF", 14))
        self.sched_btn.setObjectName("BtnWarning" if active else "BtnSuccess")
        self.sched_btn.style().unpolish(self.sched_btn)
        self.sched_btn.style().polish(self.sched_btn)

    def _tick_refresh(self) -> None:
        self.refresh_header()
        idx = self.tabs.currentIndex()
        if self._film_only:
            self.film_tab.refresh()
            if idx == 1:
                self.accounts_tab.refresh_data(force=False)
            elif idx == 2:
                self.settings_tab.refresh_logs()
            return
        if idx == 0:
            self.accounts_tab.refresh_data(force=False)
        elif idx == 2:
            self.studio_tab.refresh_queue(force=False)
        elif idx == 4:
            self.settings_tab.refresh_logs()

    def _open_project_in_gallery(self, project_name: str) -> None:
        self.tabs.setCurrentIndex(3)
        self.gallery_tab.select_project(project_name)

    def _sync_output_dir_views(self) -> None:
        if self._film_only:
            self.film_tab.reload_projects()
        else:
            self.studio_tab.refresh_output_folder_bar()
            self.gallery_tab.refresh_output_path_label()
        self.settings_tab.refresh_output_dir_field()

    def _on_settings_saved(self) -> None:
        self.refresh_hardware_banner()
        self._sync_output_dir_views()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._timer.stop()
        self._gate_timer.stop()
        if not self._film_only:
            try:
                self.studio_tab.video_dock.hide_dock()
            except Exception:
                pass
        try:
            self.runner.run_blocking(self.ctx.shutdown(), timeout=8.0)
        except Exception:
            pass
        self.runner.stop()
        super().closeEvent(event)
