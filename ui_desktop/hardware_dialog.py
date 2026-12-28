from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.context import StudioContext
from core.hardware_probe import HardwareReport
from ui_desktop.icons import svg_pixmap
from ui_desktop.theme import STUDIO_STYLESHEET, make_badge
from ui_desktop.widgets import ToggleSwitch, icon_btn

READINESS_BADGE = {
    "READY": ("SẴN SÀNG 100%", "green"),
    "FALLBACK": ("CHẾ ĐỘ THAY THẾ", "amber"),
    "LIMITED": ("THIẾU PHẦN CỨNG", "red"),
}


class HardwareReadinessDialog(QDialog):
    """
    Obsidian Dark Hardware Auditor & Upfront Missing-Feature Warning Dialog.
    """

    def __init__(
        self,
        ctx: StudioContext,
        report: HardwareReport | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.report = report or ctx.refresh_hardware_report()
        self.setWindowTitle("Kiểm Định Phần Cứng & Trạng Thái 15 Tính Năng Studio")
        self.resize(960, 670)
        self.setStyleSheet(STUDIO_STYLESHEET)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        # 1. Hardware Summary Card
        hw_card = QFrame()
        hw_card.setObjectName("Card")
        hl = QVBoxLayout(hw_card)
        hl.setContentsMargins(16, 14, 16, 14)

        top_row = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(svg_pixmap("cpu", "#A5B4FC", 20))
        title = QLabel("Cấu Hình Phần Cứng Thực Tế Trên Máy")
        title.setObjectName("SectionTitle")
        tier_color = {"FULL_STUDIO": "green", "MID_GPU": "blue", "BASIC_CPU": "amber"}.get(
            self.report.tier, "slate"
        )
        top_row.addWidget(ic)
        top_row.addWidget(title)
        top_row.addStretch()
        top_row.addWidget(make_badge(self.report.tier_label, tier_color))
        hl.addLayout(top_row)

        specs_lbl = QLabel(
            f"<span style='color:#94A3B8;'>Vi xử lý:</span> <b style='color:#F8FAFC;'>{self.report.cpu_threads} luồng</b> &nbsp;•&nbsp; "
            f"<span style='color:#94A3B8;'>Bộ nhớ RAM:</span> <b style='color:#F8FAFC;'>{self.report.ram_total_gb:.1f} GB</b> &nbsp;•&nbsp; "
            f"<span style='color:#94A3B8;'>Ổ cứng trống:</span> <b style='color:#F8FAFC;'>{self.report.disk_free_gb:.1f} GB</b><br>"
            f"<span style='color:#94A3B8;'>Card đồ họa:</span> <b style='color:#38BDF8;'>{self.report.gpu_name}</b> "
            f"({f'{self.report.vram_mb} MB bộ nhớ rời' if self.report.vram_mb else 'Đồ họa tích hợp'}) &nbsp;•&nbsp; "
            f"<span style='color:#94A3B8;'>Mã hóa phần cứng:</span> <b style='color:#34D399;'>{'CÓ (NVIDIA)' if self.report.has_nvenc else 'KHÔNG (Dùng CPU)'}</b> &nbsp;•&nbsp; "
            f"<span style='color:#94A3B8;'>Tăng tốc đồ họa Vulkan:</span> <b style='color:#34D399;'>{'CÓ' if self.report.has_vulkan else 'KHÔNG'}</b>"
        )
        specs_lbl.setTextFormat(Qt.TextFormat.RichText)
        specs_lbl.setWordWrap(True)
        hl.addWidget(specs_lbl)
        root.addWidget(hw_card)

        # 2. Dark Translucent Upfront Alert Banner when features are missing/degraded
        fallback_items = [f for f in self.report.features if f.status in ("LIMITED", "FALLBACK")]
        if self.report.warnings or fallback_items:
            warn_frame = QFrame()
            is_hard = bool(self.report.warnings) or any(f.status == "LIMITED" for f in fallback_items)
            bg = "rgba(244, 63, 94, 0.12)" if is_hard else "rgba(245, 158, 11, 0.11)"
            bd = "rgba(244, 63, 94, 0.45)" if is_hard else "rgba(245, 158, 11, 0.40)"
            hdr_fg = "#FB7185" if is_hard else "#FBBF24"
            body_fg = "#FECDD3" if is_hard else "#FDE68A"

            warn_frame.setStyleSheet(
                f"background-color: {bg}; border: 1px solid {bd}; border-radius: 10px;"
            )
            wl = QVBoxLayout(warn_frame)
            wl.setContentsMargins(14, 11, 14, 11)
            wl.setSpacing(6)

            hdr_row = QHBoxLayout()
            aic = QLabel()
            aic.setPixmap(svg_pixmap("alert", hdr_fg, 17))
            hdr_txt = (
                "CẢNH BÁO TRƯỚC: MÁY HIỆN TẠI THIẾU PHẦN CỨNG CHO MỘT SỐ TÍNH NĂNG NẶNG"
                if is_hard
                else "GHI CHÚ VẬN HÀNH: PHẦN CỨNG ĐẠT CHUẨN — CÁC GÓI MỞ RỘNG ĐANG CHẠY CHẾ ĐỘ DỰ PHÒNG"
            )
            w_hdr = QLabel(hdr_txt)
            w_hdr.setStyleSheet(f"font-weight: 800; color: {hdr_fg}; font-size: 12.5px; border: none; background: transparent;")
            hdr_row.addWidget(aic)
            hdr_row.addWidget(w_hdr)
            hdr_row.addStretch()
            wl.addLayout(hdr_row)

            bullets: list[str] = [f"• {html.escape(w)}" for w in self.report.warnings]
            for fb in fallback_items:
                bullets.append(
                    f"• <b>{html.escape(fb.code)} {html.escape(fb.name)}:</b> {html.escape(fb.detail)}"
                )
            w_body = QLabel("<br>".join(bullets))
            w_body.setTextFormat(Qt.TextFormat.RichText)
            w_body.setWordWrap(True)
            w_body.setStyleSheet(f"color: {body_fg}; font-size: 11.8px; border: none; background: transparent;")
            wl.addWidget(w_body)
            root.addWidget(warn_frame)

        # 3. 15-Feature Readiness Table
        table = QTableWidget(len(self.report.features), 4)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setHorizontalHeaderLabels(["Mã", "Tính Năng Thương Mại", "Trạng Thái", "Cơ Chế Hoạt Động Trên Máy Này"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        th = table.horizontalHeader()
        th.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(0, 56)
        th.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        th.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(2, 160)
        th.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

        for idx, feat in enumerate(self.report.features):
            table.setRowHeight(idx, 40)
            c_item = QTableWidgetItem(feat.code)
            c_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(idx, 0, c_item)
            table.setItem(idx, 1, QTableWidgetItem(feat.name))

            b_txt, b_col = READINESS_BADGE.get(feat.status, (feat.status, "slate"))
            wrap = QWidget()
            bl = QHBoxLayout(wrap)
            bl.setContentsMargins(6, 4, 6, 4)
            bl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            bl.addWidget(make_badge(b_txt, b_col))
            table.setCellWidget(idx, 2, wrap)

            d_item = QTableWidgetItem(feat.detail)
            d_item.setToolTip(feat.detail)
            table.setItem(idx, 3, d_item)

        root.addWidget(table, 1)

        # 4. Footer
        btm = QHBoxLayout()
        self.startup_chk = ToggleSwitch("Tự động hiện cảnh báo khi mở phần mềm nếu máy thiếu cấu hình")
        self.startup_chk.setChecked(self.ctx.config.ai.show_hardware_warning_on_startup)
        self.startup_chk.toggled.connect(self._toggle_startup_pref)

        close_btn = icon_btn("Đã Hiểu && Vào Phần Mềm", "check", variant="primary")
        close_btn.clicked.connect(self.accept)

        btm.addWidget(self.startup_chk)
        btm.addStretch()
        btm.addWidget(close_btn)
        root.addLayout(btm)

    def _toggle_startup_pref(self, checked: bool) -> None:
        self.ctx.config.ai.show_hardware_warning_on_startup = bool(checked)
        self.ctx.config.save()
