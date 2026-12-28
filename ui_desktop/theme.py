from __future__ import annotations

from pathlib import Path

import cv2
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QLabel


STUDIO_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #0B0E14;
    color: #E2E8F0;
    font-family: -apple-system, "SF Pro Text", "Helvetica Neue", "Segoe UI", Arial, sans-serif;
    font-size: 12.5px;
}
QWidget {
    color: #E2E8F0;
    font-family: -apple-system, "SF Pro Text", "Helvetica Neue", "Segoe UI", Arial, sans-serif;
}
QFrame#SidebarRail {
    background-color: #0E121A;
    border-right: 1px solid #1E2638;
}
QFrame#TopHeader {
    background-color: #0E121A;
    border-bottom: 1px solid #1E2638;
}
QFrame#WorkspacePage {
    background-color: #0B0E14;
}
QFrame#Card {
    background-color: #131824;
    border: 1px solid #222B3E;
    border-radius: 12px;
}
QFrame#SubCard {
    background-color: #0F141F;
    border: 1px solid #1E2638;
    border-radius: 9px;
}
QFrame#KpiCard {
    background-color: #131824;
    border: 1px solid #222B3E;
    border-radius: 11px;
}
QFrame#KpiCard:hover {
    border: 1px solid #374362;
}
QLabel {
    background: transparent;
    color: #CBD5E1;
}
QLabel#PageTitle {
    color: #F8FAFC;
    font-size: 16.5px;
    font-weight: 800;
}
QLabel#PageSubtitle {
    color: #64748B;
    font-size: 12px;
}
QLabel#SectionTitle {
    color: #F1F5F9;
    font-size: 13.5px;
    font-weight: 700;
}
QLabel#FieldLabel {
    color: #94A3B8;
    font-size: 11.5px;
    font-weight: 600;
}
QLabel#MutedText {
    color: #64748B;
    font-size: 11.5px;
}
QPushButton {
    background-color: #6366F1;
    color: #FFFFFF;
    border: 1px solid #7C82F9;
    border-radius: 7px;
    padding: 5px 12px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #4F46E5;
    border-color: #818CF8;
}
QPushButton:pressed {
    background-color: #4338CA;
}
QPushButton:disabled {
    background-color: #1E2638;
    border-color: #2A344A;
    color: #64748B;
}
QPushButton#BtnSuccess {
    background-color: #059669;
    border: 1px solid #10B981;
    color: #FFFFFF;
}
QPushButton#BtnSuccess:hover {
    background-color: #047857;
}
QPushButton#BtnWarning {
    background-color: rgba(245, 158, 11, 0.18);
    border: 1px solid rgba(245, 158, 11, 0.48);
    color: #FBBF24;
}
QPushButton#BtnWarning:hover {
    background-color: rgba(245, 158, 11, 0.30);
    color: #FDE68A;
}
QPushButton#BtnDanger {
    background-color: rgba(244, 63, 94, 0.16);
    border: 1px solid rgba(244, 63, 94, 0.42);
    color: #FB7185;
}
QPushButton#BtnDanger:hover {
    background-color: rgba(244, 63, 94, 0.30);
    color: #FFE4E6;
}
QPushButton#BtnTeal {
    background-color: rgba(6, 182, 212, 0.18);
    border: 1px solid rgba(6, 182, 212, 0.45);
    color: #22D3EE;
}
QPushButton#BtnTeal:hover {
    background-color: rgba(6, 182, 212, 0.30);
    color: #A5F3FC;
}
QPushButton#BtnSecondary {
    background-color: #1A2130;
    border: 1px solid #2B364F;
    color: #E2E8F0;
}
QPushButton#BtnSecondary:hover {
    background-color: #232C40;
    border-color: #3E4E70;
}
QPushButton#BtnGhost {
    background-color: transparent;
    border: 1px solid #242E42;
    color: #94A3B8;
}
QPushButton#BtnGhost:hover {
    background-color: #182030;
    color: #F1F5F9;
}
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: #0C1018;
    border: 1px solid #253047;
    border-radius: 7px;
    padding: 6px 10px;
    color: #F1F5F9;
    selection-background-color: #4F46E5;
}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid #6366F1;
    background-color: #0E131E;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: #131824;
    border: 1px solid #2E3A54;
    color: #F1F5F9;
    selection-background-color: #4F46E5;
    selection-color: #FFFFFF;
    padding: 4px;
    outline: none;
}
QTableWidget {
    background-color: #111622;
    alternate-background-color: #141A28;
    border: 1px solid #20293C;
    border-radius: 9px;
    gridline-color: #1B2334;
    color: #E2E8F0;
    selection-background-color: rgba(99, 102, 241, 0.22);
    selection-color: #FFFFFF;
    outline: none;
}
QTableWidget::item {
    padding: 5px 8px;
    border-bottom: 1px solid #1A2132;
}
QHeaderView::section {
    background-color: #161D2C;
    color: #94A3B8;
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    padding: 9px 8px;
    border: none;
    border-bottom: 1px solid #253047;
}
QProgressBar {
    border: 1px solid #253047;
    border-radius: 5px;
    background-color: #0B0E15;
    text-align: center;
    font-size: 10.5px;
    font-weight: 700;
    color: #F8FAFC;
    min-height: 16px;
    max-height: 16px;
}
QProgressBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #4F46E5, stop:1 #06B6D4);
    border-radius: 4px;
}
QScrollArea {
    border: none;
    background: transparent;
}
QScrollBar:vertical {
    background: #0D111A;
    width: 8px;
    margin: 0px;
    border-radius: 4px;
}
QScrollBar::handle:vertical {
    background: #28334A;
    min-height: 28px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: #3F4E70;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QScrollBar:horizontal {
    background: #0D111A;
    height: 8px;
    border-radius: 4px;
}
QScrollBar::handle:horizontal {
    background: #28334A;
    min-width: 28px;
    border-radius: 4px;
}
QStatusBar {
    background-color: #0E121A;
    color: #94A3B8;
    border-top: 1px solid #1E2638;
    font-size: 11.5px;
}
QMessageBox {
    background-color: #131824;
}
"""

# Translucent luminous SaaS pill badges (bg, border, text_fg)
BADGE_PALETTE: dict[str, tuple[str, str, str]] = {
    "green": ("rgba(16, 185, 129, 0.15)", "rgba(16, 185, 129, 0.42)", "#34D399"),
    "red": ("rgba(244, 63, 94, 0.16)", "rgba(244, 63, 94, 0.45)", "#FB7185"),
    "amber": ("rgba(245, 158, 11, 0.16)", "rgba(245, 158, 11, 0.42)", "#FBBF24"),
    "blue": ("rgba(59, 130, 246, 0.16)", "rgba(59, 130, 246, 0.42)", "#60A5FA"),
    "indigo": ("rgba(99, 102, 241, 0.18)", "rgba(129, 140, 248, 0.45)", "#A5B4FC"),
    "purple": ("rgba(168, 85, 247, 0.18)", "rgba(192, 132, 252, 0.45)", "#D8B4FE"),
    "teal": ("rgba(6, 182, 212, 0.16)", "rgba(34, 211, 238, 0.42)", "#22D3EE"),
    "slate": ("rgba(148, 163, 184, 0.12)", "rgba(148, 163, 184, 0.28)", "#CBD5E1"),
    "dark": ("#161D2C", "#2A364F", "#94A3B8"),
}


def make_badge(text: str, color: str = "slate") -> QLabel:
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    style_badge(lbl, text, color)
    return lbl


def style_badge(lbl: QLabel, text: str, color: str = "slate") -> None:
    bg, bd, fg = BADGE_PALETTE.get(color, BADGE_PALETTE["slate"])
    lbl.setText(text)
    lbl.setStyleSheet(
        f"background-color: {bg}; border: 1px solid {bd}; color: {fg}; "
        f"border-radius: 10px; padding: 3px 9px; font-size: 11px; font-weight: 700;"
    )


def load_image_pixmap(path: str | Path, width: int = 72, height: int = 72) -> QPixmap | None:
    p = Path(path)
    if not p.exists():
        return None
    pix = QPixmap(str(p))
    if pix.isNull():
        return None
    return pix.scaled(
        width,
        height,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )


def extract_video_thumbnail_pixmap(
    video_path: str | Path,
    width: int = 240,
    height: int = 135,
) -> QPixmap | None:
    p = Path(video_path)
    if not p.exists():
        return None
    cap = cv2.VideoCapture(str(p))
    if not cap.isOpened():
        return None
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total > 4:
            cap.set(cv2.CAP_PROP_POS_FRAMES, float(total // 2))
        ok, frame = cap.read()
        if not ok or frame is None:
            return None
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()
        pix = QPixmap.fromImage(qimg)
        return pix.scaled(
            width,
            height,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
    finally:
        cap.release()
