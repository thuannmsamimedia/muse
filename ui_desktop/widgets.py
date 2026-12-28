from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from ui_desktop.icons import svg_icon, svg_pixmap


class ToggleSwitch(QCheckBox):
    """
    Modern iOS / CapCut Pro pill toggle switch subclassing QCheckBox so `.isChecked()`,
    `.setChecked()`, and `.toggled` work seamlessly across the application.
    """

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(26)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        txt_w = fm.horizontalAdvance(self.text()) + 12 if self.text() else 0
        return QSize(42 + txt_w, 26)

    def hitButton(self, pos) -> bool:  # type: ignore[override]
        return self.contentsRect().contains(pos)

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        track_w, track_h = 38.0, 20.0
        y = (self.height() - track_h) / 2.0
        track_rect = QRectF(2.0, y, track_w, track_h)

        if self.isChecked():
            track_color = QColor("#6366F1") if self.isEnabled() else QColor("#4338CA")
            border_color = QColor("#818CF8")
            knob_x = 2.0 + track_w - track_h + 2.5
        else:
            track_color = QColor("#1E2638")
            border_color = QColor("#334155")
            knob_x = 2.0 + 2.5

        painter.setPen(QPen(border_color, 1.0))
        painter.setBrush(track_color)
        painter.drawRoundedRect(track_rect, track_h / 2.0, track_h / 2.0)

        knob_d = track_h - 5.0
        knob_rect = QRectF(knob_x, y + 2.5, knob_d, knob_d)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#F8FAFC" if self.isEnabled() else "#94A3B8"))
        painter.drawEllipse(knob_rect)

        if self.text():
            painter.setPen(QColor("#E2E8F0" if self.isEnabled() else "#64748B"))
            f = QFont(self.font())
            f.setPixelSize(12)
            f.setWeight(QFont.Weight.Medium)
            painter.setFont(f)
            txt_rect = QRectF(
                track_w + 11.0,
                0.0,
                max(10.0, self.width() - track_w - 12.0),
                float(self.height()),
            )
            painter.drawText(
                txt_rect,
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                self.text(),
            )
        painter.end()


class StatMetricCard(QFrame):
    """Sleek dark SaaS telemetry KPI card with glowing vector icon pill."""

    def __init__(
        self,
        title: str,
        icon_name: str,
        accent_hex: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("KpiCard")
        self.setMinimumHeight(82)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 11, 14, 11)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet(
            "color: #94A3B8; font-size: 11px; font-weight: 700; letter-spacing: 0.5px; background: transparent;"
        )

        icon_lbl = QLabel()
        icon_lbl.setFixedSize(26, 26)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_lbl.setPixmap(svg_pixmap(icon_name, accent_hex, 15))
        icon_lbl.setStyleSheet(
            f"background-color: rgba(99, 102, 241, 0.10); border: 1px solid {accent_hex}44; border-radius: 7px;"
        )

        top.addWidget(self.title_lbl)
        top.addStretch()
        top.addWidget(icon_lbl)
        lay.addLayout(top)

        self.value_lbl = QLabel("0")
        self.value_lbl.setStyleSheet(
            f"color: {accent_hex}; font-size: 21px; font-weight: 800; background: transparent;"
        )
        lay.addWidget(self.value_lbl)

    def set_value(self, text: str) -> None:
        self.value_lbl.setText(text)


class SidebarNavButton(QPushButton):
    """Left vertical navigation button styled like CapCut Pro / Linear / Runway."""

    def __init__(
        self,
        icon_name: str,
        title: str,
        subtitle: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(54)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 7, 12, 7)
        lay.setSpacing(11)

        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(28, 28)
        self.icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.icon_lbl)

        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        self.title_lbl = QLabel(title)
        self.sub_lbl = QLabel(subtitle)
        text_col.addWidget(self.title_lbl)
        text_col.addWidget(self.sub_lbl)
        lay.addLayout(text_col, 1)

        self.toggled.connect(self._update_visual)
        self._update_visual(False)

    def _update_visual(self, active: bool) -> None:
        if active:
            self.setStyleSheet(
                "QPushButton {"
                "  background-color: rgba(99, 102, 241, 0.16);"
                "  border: 1px solid rgba(129, 140, 248, 0.35);"
                "  border-left: 3px solid #818CF8;"
                "  border-radius: 9px;"
                "  text-align: left;"
                "}"
            )
            self.icon_lbl.setPixmap(svg_pixmap(self._icon_name, "#A5B4FC", 18))
            self.icon_lbl.setStyleSheet("background: rgba(99,102,241,0.22); border-radius: 7px;")
            self.title_lbl.setStyleSheet("color: #F8FAFC; font-size: 13px; font-weight: 700; background: transparent;")
            self.sub_lbl.setStyleSheet("color: #A5B4FC; font-size: 11px; background: transparent;")
        else:
            self.setStyleSheet(
                "QPushButton {"
                "  background-color: transparent;"
                "  border: 1px solid transparent;"
                "  border-radius: 9px;"
                "  text-align: left;"
                "}"
                "QPushButton:hover {"
                "  background-color: #161C2A;"
                "  border: 1px solid #232C40;"
                "}"
            )
            self.icon_lbl.setPixmap(svg_pixmap(self._icon_name, "#94A3B8", 18))
            self.icon_lbl.setStyleSheet("background: #151B28; border-radius: 7px;")
            self.title_lbl.setStyleSheet("color: #CBD5E1; font-size: 13px; font-weight: 600; background: transparent;")
            self.sub_lbl.setStyleSheet("color: #64748B; font-size: 11px; background: transparent;")


def icon_btn(
    text: str,
    icon_name: str,
    variant: str = "primary",
    icon_color: str = "#FFFFFF",
) -> QPushButton:
    safe_text = text.replace("&&", "\x00").replace("&", "&&").replace("\x00", "&&")
    btn = QPushButton(safe_text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setIcon(svg_icon(icon_name, icon_color, 15))
    btn.setIconSize(QSize(15, 15))
    obj_map = {
        "primary": "",
        "success": "BtnSuccess",
        "warning": "BtnWarning",
        "danger": "BtnDanger",
        "teal": "BtnTeal",
        "secondary": "BtnSecondary",
        "ghost": "BtnGhost",
    }
    obj = obj_map.get(variant, "")
    if obj:
        btn.setObjectName(obj)
    return btn


class MultiSelectIngredientPicker(QPushButton):
    """
    Persistent checkable multi-select dropdown for selecting 1..10 Characters (@tag),
    Products/Props (#tag), or Environments ($tag) simultaneously into a single film scene.
    """

    selection_changed = Signal()

    def __init__(
        self,
        placeholder: str = "— Tích chọn nhiều —",
        empty_hint: str = "Chưa có mục nào trong Kho Nguyên Liệu",
        accent_hex: str = "#818CF8",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._placeholder = placeholder
        self._empty_hint = empty_hint
        self._accent_hex = accent_hex
        self._items: list[tuple[int, str, str]] = []  # (id, display_label, tag)
        self._checkboxes: dict[int, QCheckBox] = {}
        self._checked_ids: set[int] = set()

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(32)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._menu = QMenu(self)
        self._menu.setStyleSheet(
            "QMenu { background-color: #0F1420; border: 1px solid #334155; border-radius: 9px; padding: 0px; }"
        )
        self._container = QWidget()
        self._container.setObjectName("MultiRefPopup")
        self._container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._container.setStyleSheet(
            "QWidget#MultiRefPopup { background-color: #0F1420; border: 1px solid #334155; border-radius: 9px; }"
        )
        self._container_lay = QVBoxLayout(self._container)
        self._container_lay.setContentsMargins(10, 8, 10, 8)
        self._container_lay.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self._btn_all = QPushButton("✓ Chọn hết")
        self._btn_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_all.setFixedHeight(24)
        self._btn_all.setStyleSheet(
            "QPushButton { background-color: #4F46E5; color: #FFFFFF; "
            "border: 1px solid #6366F1; border-radius: 5px; font-size: 11px; font-weight: 700; padding: 2px 9px; }"
            "QPushButton:hover { background-color: #6366F1; }"
            "QPushButton:disabled { background-color: #1E2638; color: #64748B; border-color: #2E3B56; }"
        )
        self._btn_all.clicked.connect(self.select_all)

        self._btn_none = QPushButton("✕ Bỏ chọn")
        self._btn_none.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_none.setFixedHeight(24)
        self._btn_none.setStyleSheet(
            "QPushButton { background-color: #1A2234; color: #CBD5E1; "
            "border: 1px solid #2E3B56; border-radius: 5px; font-size: 11px; font-weight: 600; padding: 2px 8px; }"
            "QPushButton:hover { background-color: #243049; }"
        )
        self._btn_none.clicked.connect(self.clear_selection)

        self._cnt_lbl = QLabel("Đã chọn: 0")
        self._cnt_lbl.setStyleSheet("color: #34D399; font-size: 11px; font-weight: 700;")

        hdr.addWidget(self._btn_all)
        hdr.addWidget(self._btn_none)
        hdr.addStretch(1)
        hdr.addWidget(self._cnt_lbl)
        self._container_lay.addLayout(hdr)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._list_host = QWidget()
        self._list_host.setStyleSheet("background: transparent;")
        self._list_lay = QVBoxLayout(self._list_host)
        self._list_lay.setContentsMargins(0, 2, 2, 2)
        self._list_lay.setSpacing(4)
        self._scroll.setWidget(self._list_host)
        self._container_lay.addWidget(self._scroll)

        act = QWidgetAction(self._menu)
        act.setDefaultWidget(self._container)
        self._menu.addAction(act)

        self.clicked.connect(self._open_popup)
        self._refresh_button_display()

    def count(self) -> int:
        return len(self._items)

    def _open_popup(self) -> None:
        pop_w = max(self.width(), 300)
        row_h = max(44, min(230, len(self._items) * 32 + 12)) if self._items else 44
        self._scroll.setFixedHeight(row_h)
        self._container.setFixedWidth(pop_w)
        pos = self.mapToGlobal(QPoint(0, self.height() + 2))
        self._menu.exec(pos)

    def set_items(self, items: list[tuple[int, str, str]]) -> None:
        """Populate `(item_id, display_label, tag)` choices while preserving existing ticked IDs."""
        valid_ids = {int(i[0]) for i in items if i[0]}
        self._checked_ids = {cid for cid in self._checked_ids if cid in valid_ids}
        self._items = [(int(cid), str(lbl), str(tag)) for cid, lbl, tag in items if cid]

        while self._list_lay.count():
            child = self._list_lay.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()
        self._checkboxes.clear()

        has_any = bool(self._items)
        self._btn_all.setEnabled(has_any)
        self._btn_none.setEnabled(has_any)

        if not self._items:
            empty_lbl = QLabel(self._empty_hint)
            empty_lbl.setWordWrap(True)
            empty_lbl.setStyleSheet("color: #64748B; font-size: 11.5px; padding: 6px 2px;")
            self._list_lay.addWidget(empty_lbl)
        else:
            for cid, lbl, _tag in self._items:
                safe_lbl = lbl.replace("&", "&&")
                chk = QCheckBox(safe_lbl)
                chk.setCursor(Qt.CursorShape.PointingHandCursor)
                chk.setChecked(cid in self._checked_ids)
                chk.setStyleSheet(
                    "QCheckBox { background-color: #151C2C; color: #F1F5F9; font-size: 12px; font-weight: 600; padding: 6px 8px; border-radius: 6px; }"
                    "QCheckBox:hover { background-color: #1E2942; }"
                    "QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1.5px solid #475569; background: #090D16; }"
                    f"QCheckBox::indicator:checked {{ background-color: {self._accent_hex}; border-color: #A5B4FC; }}"
                )
                chk.toggled.connect(lambda checked, item_id=cid: self._on_item_toggled(item_id, checked))
                self._checkboxes[cid] = chk
                self._list_lay.addWidget(chk)
            self._list_lay.addStretch(1)

        self._refresh_button_display()

    def _on_item_toggled(self, item_id: int, checked: bool) -> None:
        if checked:
            self._checked_ids.add(item_id)
        else:
            self._checked_ids.discard(item_id)
        self._refresh_button_display()
        self.selection_changed.emit()

    def select_all(self) -> None:
        self._checked_ids = {cid for cid, _lbl, _tag in self._items}
        for cid, chk in self._checkboxes.items():
            chk.blockSignals(True)
            chk.setChecked(cid in self._checked_ids)
            chk.blockSignals(False)
        self._refresh_button_display()
        self.selection_changed.emit()

    def clear_selection(self) -> None:
        if not self._checked_ids and not any(c.isChecked() for c in self._checkboxes.values()):
            return
        self._checked_ids.clear()
        for chk in self._checkboxes.values():
            chk.blockSignals(True)
            chk.setChecked(False)
            chk.blockSignals(False)
        self._refresh_button_display()
        self.selection_changed.emit()

    def set_selected_ids(self, ids: list[int]) -> None:
        valid = {cid for cid, _l, _t in self._items}
        self._checked_ids = {int(i) for i in ids if int(i) in valid}
        for cid, chk in self._checkboxes.items():
            chk.blockSignals(True)
            chk.setChecked(cid in self._checked_ids)
            chk.blockSignals(False)
        self._refresh_button_display()
        self.selection_changed.emit()

    def selected_pairs(self) -> list[tuple[int, str]]:
        return [(cid, tag) for cid, _lbl, tag in self._items if cid in self._checked_ids]

    def selected_ids(self) -> list[int]:
        return [cid for cid, _lbl, _tag in self._items if cid in self._checked_ids]

    def selected_tags(self) -> list[str]:
        return [tag for cid, _lbl, tag in self._items if cid in self._checked_ids and tag]

    def _refresh_button_display(self) -> None:
        chosen = [(cid, lbl, tag) for cid, lbl, tag in self._items if cid in self._checked_ids]
        self._cnt_lbl.setText(f"Đã chọn: {len(chosen)}")

        if not chosen:
            raw_txt = f"{self._placeholder}  ▾"
            self.setToolTip("Bấm để tích chọn 1 hoặc nhiều mục tham chiếu cùng lúc (tối đa 10 ảnh/cảnh)")
            self.setStyleSheet(
                "QPushButton { background-color: #0D121D; color: #94A3B8; border: 1px solid #24324B; "
                "border-radius: 7px; padding: 4px 10px; text-align: left; font-size: 12px; font-weight: 600; }"
                "QPushButton:hover { border-color: #4F46E5; color: #E2E8F0; }"
            )
        else:
            if len(chosen) == 1:
                short_name = chosen[0][1].split(" (", 1)[0]
                if len(short_name) > 13:
                    short_name = short_name[:12] + "…"
                raw_txt = f"✓ {short_name} ({chosen[0][2]}) ▾"
            else:
                raw_txt = f"✓ Đã chọn {len(chosen)} mục  ▾"

            full_list = "\n".join(f"• {lbl}" for _c, lbl, _t in chosen)
            self.setToolTip(f"Đang tích chọn {len(chosen)} tham chiếu:\n{full_list}")
            self.setStyleSheet(
                f"QPushButton {{ background-color: rgba(99, 102, 241, 0.16); color: #F8FAFC; "
                f"border: 1px solid {self._accent_hex}; border-radius: 7px; padding: 4px 10px; "
                f"text-align: left; font-size: 12px; font-weight: 700; }}"
                "QPushButton:hover { background-color: rgba(99, 102, 241, 0.25); }"
            )

        self.setText(raw_txt.replace("&", "&&"))
