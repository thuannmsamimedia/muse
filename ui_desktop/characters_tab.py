from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sqlmodel import select

from core.context import StudioContext
from core.database import Account, Character, CharacterAccountMap
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.icons import svg_icon
from ui_desktop.theme import load_image_pixmap, make_badge
from ui_desktop.widgets import icon_btn

KIND_BADGES = {
    "character": ("@NHÂN VẬT", "indigo"),
    "product": ("#SẢN PHẨM", "teal"),
    "environment": ("$BỐI CẢNH", "amber"),
}


def _make_placeholder_png(kind: str = "character") -> bytes:
    img = np.zeros((256, 256, 3), dtype=np.uint8)
    if kind == "product":
        img[:] = (40, 65, 55)
        cv2.rectangle(img, (75, 55), (180, 210), (160, 235, 200), -1)
    elif kind == "environment":
        img[:] = (65, 45, 35)
        cv2.circle(img, (190, 70), 32, (90, 200, 255), -1)
        cv2.rectangle(img, (0, 160), (256, 256), (90, 110, 80), -1)
    else:
        img[:] = (45, 52, 70)
        cv2.circle(img, (128, 105), 52, (180, 210, 240), -1)
        cv2.ellipse(img, (128, 225), (78, 55), 0, 180, 360, (120, 165, 220), -1)
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes() if ok else b""


class CharactersTab(QWidget):
    """
    Feature [03]: Multi-Ingredient Vault managing Characters (@tag), Products (#tag),
    and Environments ($tag) in a spacious Left-Inspector + Right-Vault studio layout.
    """

    def __init__(
        self,
        ctx: StudioContext,
        runner: AsyncioEngineRunner,
        notify_cb,
        on_characters_changed=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.runner = runner
        self.notify = notify_cb
        self.on_characters_changed = on_characters_changed
        self._selected_image_path: Path | None = None

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        # ==============================================================
        # Left Panel (340px): Create New Ingredient Inspector
        # ==============================================================
        form_card = QFrame()
        form_card.setObjectName("Card")
        form_card.setFixedWidth(350)
        fl = QVBoxLayout(form_card)
        fl.setContentsMargins(16, 16, 16, 16)
        fl.setSpacing(10)

        title = QLabel("Thêm Nguyên Liệu Đồng Nhất")
        title.setObjectName("SectionTitle")
        sub = QLabel("Khóa cố định gương mặt diễn viên, mẫu sản phẩm và bối cảnh xuyên suốt mọi tài khoản.")
        sub.setObjectName("MutedText")
        sub.setWordWrap(True)
        fl.addWidget(title)
        fl.addWidget(sub)

        # Large Portrait Drop/Preview Box
        self.preview_lbl = QLabel("Chưa chọn ảnh tham chiếu\n(Để trống sẽ tự sinh ảnh mẫu)")
        self.preview_lbl.setFixedHeight(140)
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_lbl.setStyleSheet(
            "background-color: #0D111A; border: 1.5px dashed #2E3B56; "
            "border-radius: 10px; color: #64748B; font-size: 11.5px;"
        )
        fl.addWidget(self.preview_lbl)

        pick_btn = icon_btn("Chọn Ảnh Gốc (.png / .jpg)", "folder", variant="secondary", icon_color="#CBD5E1")
        pick_btn.clicked.connect(self._pick_image)
        fl.addWidget(pick_btn)

        lbl_k = QLabel("PHÂN LOẠI NGUYÊN LIỆU")
        lbl_k.setObjectName("FieldLabel")
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("Nhân vật / Diễn viên (@mã)", "character")
        self.kind_combo.addItem("Sản phẩm / Đồ vật (#mã)", "product")
        self.kind_combo.addItem("Bối cảnh / Không gian ($mã)", "environment")
        self.kind_combo.currentIndexChanged.connect(self._on_kind_changed)
        fl.addWidget(lbl_k)
        fl.addWidget(self.kind_combo)

        lbl_n = QLabel("TÊN HIỂN THỊ")
        lbl_n.setObjectName("FieldLabel")
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("VD: Linh / Serum VitC / Studio Sáng")
        fl.addWidget(lbl_n)
        fl.addWidget(self.name_edit)

        row_ts = QHBoxLayout()
        col_t = QVBoxLayout()
        lt = QLabel("MÃ GỌI TRONG CÂU LỆNH")
        lt.setObjectName("FieldLabel")
        self.tag_edit = QLineEdit()
        self.tag_edit.setPlaceholderText("@linh")
        col_t.addWidget(lt)
        col_t.addWidget(self.tag_edit)

        col_s = QVBoxLayout()
        ls = QLabel("MÃ HẠT GIỐNG")
        ls.setObjectName("FieldLabel")
        self.seed_spin = QSpinBox()
        self.seed_spin.setRange(0, 2147483647)
        self.seed_spin.setValue(7788)
        col_s.addWidget(ls)
        col_s.addWidget(self.seed_spin)

        row_ts.addLayout(col_t, 3)
        row_ts.addLayout(col_s, 2)
        fl.addLayout(row_ts)

        lbl_l = QLabel("ĐẶC ĐIỂM NHẬN DIỆN CỐ ĐỊNH")
        lbl_l.setObjectName("FieldLabel")
        self.lock_edit = QLineEdit()
        self.lock_edit.setPlaceholderText("VD: Nữ người mẫu Việt Nam, tóc đen ngang vai, áo khoác bạc...")
        fl.addWidget(lbl_l)
        fl.addWidget(self.lock_edit)

        fl.addStretch(1)
        save_btn = icon_btn("Lưu Vào Kho Nguyên Liệu", "plus", variant="primary")
        save_btn.setMinimumHeight(38)
        save_btn.clicked.connect(self._save_character)
        fl.addWidget(save_btn)

        root.addWidget(form_card)

        # ==============================================================
        # Right Panel: Active Ingredients Vault List
        # ==============================================================
        list_card = QFrame()
        list_card.setObjectName("Card")
        ll = QVBoxLayout(list_card)
        ll.setContentsMargins(16, 16, 16, 16)
        ll.setSpacing(12)

        hdr_row = QHBoxLayout()
        hcol = QVBoxLayout()
        hcol.setSpacing(2)
        lt_hdr = QLabel("Thư Viện Nguyên Liệu Đã Khóa")
        lt_hdr.setObjectName("SectionTitle")
        lt_sub = QLabel("Có thể ghép đồng thời @Nhân_vật + #Sản_phẩm + $Bối_cảnh vào cùng một phân cảnh AI.")
        lt_sub.setObjectName("MutedText")
        hcol.addWidget(lt_hdr)
        hcol.addWidget(lt_sub)
        hdr_row.addLayout(hcol)
        hdr_row.addStretch()
        ll.addLayout(hdr_row)

        self.table = QTableWidget(0, 7)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setHorizontalHeaderLabels(
            ["Ảnh", "Phân Loại", "Tên & Hạt Giống", "Mã Gọi", "Đặc Điểm Cố Định", "Đồng Bộ", "Thao Tác"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 68)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 115)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(6, 175)
        ll.addWidget(self.table, 1)

        root.addWidget(list_card, 1)
        self.refresh_data()

    def _on_kind_changed(self) -> None:
        kind = str(self.kind_combo.currentData() or "character")
        placeholders = {
            "character": "@linh",
            "product": "#serum_vitc",
            "environment": "$cyber_alley",
        }
        self.tag_edit.setPlaceholderText(placeholders.get(kind, "@tag"))

    def _pick_image(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn ảnh tham chiếu gốc",
            "",
            "Images (*.png *.jpg *.jpeg *.webp)",
        )
        if not file_path:
            return
        self._selected_image_path = Path(file_path)
        pix = load_image_pixmap(self._selected_image_path, 130, 130)
        if pix is not None:
            self.preview_lbl.setPixmap(pix)

    def _save_character(self) -> None:
        name = self.name_edit.text().strip()
        tag = self.tag_edit.text().strip()
        kind = str(self.kind_combo.currentData() or "character")
        if not name or not tag:
            QMessageBox.warning(self, "Thiếu thông tin", "Vui lòng nhập Tên hiển thị và Mã Tag.")
            return
        try:
            source: Path | bytes
            fname = "reference.png"
            if self._selected_image_path and self._selected_image_path.exists():
                source = self._selected_image_path
                fname = self._selected_image_path.name
            else:
                source = _make_placeholder_png(kind)

            char = self.ctx.character_vault.create_character(
                name=name,
                tag=tag,
                asset_kind=kind,
                primary_face_source=source,
                primary_filename=fname,
                character_lock_prompt=self.lock_edit.text().strip(),
                default_seed=int(self.seed_spin.value()),
            )
            self.name_edit.clear()
            self.tag_edit.clear()
            self._selected_image_path = None
            self.preview_lbl.clear()
            self.preview_lbl.setText("Chưa chọn ảnh tham chiếu\n(Để trống sẽ tự sinh ảnh mẫu)")
            self.notify(f"Đã lưu [{char.asset_kind}] {char.name} ({char.tag})")
            self.refresh_data()
            if self.on_characters_changed:
                self.on_characters_changed()
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi Lưu Nguyên Liệu", str(exc))

    def _sync_character_all(self, char_id: int, tag: str) -> None:
        async def _coro() -> tuple[int, int]:
            with self.ctx.db.session() as sess:
                accs = sess.exec(
                    select(Account).where(Account.status.in_(["ready", "out_of_quota"]))  # type: ignore[attr-defined]
                ).all()
            ok_cnt = 0
            for acc in accs:
                await self.ctx.character_vault.ensure_character_synced(char_id, acc)
                ok_cnt += 1
            return ok_cnt, len(accs)

        self.notify(f"Đang đồng bộ ảnh {tag} lên toàn dàn tài khoản...")
        self.runner.submit(
            _coro(),
            on_success=lambda res: (
                self.notify(f"Đã đồng bộ {tag} lên {res[0]}/{res[1]} tài khoản."),
                self.refresh_data(),
            ),
            on_error=lambda e: QMessageBox.warning(self, "Đồng Bộ Lỗi", str(e)),
        )

    def _delete_char(self, char_id: int, tag: str) -> None:
        if (
            QMessageBox.question(self, "Xóa nguyên liệu", f"Xóa hồ sơ {tag} khỏi kho?")
            == QMessageBox.StandardButton.Yes
        ):
            self.ctx.db.delete_character_cascade(char_id)
            self.refresh_data()
            if self.on_characters_changed:
                self.on_characters_changed()

    def refresh_data(self) -> None:
        with self.ctx.db.session() as sess:
            chars = sess.exec(select(Character).order_by(Character.id)).all()
            maps = sess.exec(select(CharacterAccountMap)).all()

        counts: dict[int, int] = {}
        for m in maps:
            counts[m.character_id] = counts.get(m.character_id, 0) + 1

        for r_old in range(self.table.rowCount()):
            for c_old in (0, 1, 6):
                old_w = self.table.cellWidget(r_old, c_old)
                if old_w is not None:
                    old_w.hide()
                    old_w.setParent(None)
                    old_w.deleteLater()
        self.table.setRowCount(0)
        self.table.setRowCount(len(chars))
        for idx, ch in enumerate(chars):
            assert ch.id is not None
            self.table.setRowHeight(idx, 60)

            img_lbl = QLabel()
            img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pix = load_image_pixmap(ch.primary_face_path, 46, 46)
            if pix is not None:
                img_lbl.setPixmap(pix)
            else:
                img_lbl.setText("—")
            self.table.setCellWidget(idx, 0, img_lbl)

            k_txt, k_col = KIND_BADGES.get(ch.asset_kind, ("@NHÂN VẬT", "indigo"))
            k_wrap = QWidget()
            kl = QHBoxLayout(k_wrap)
            kl.setContentsMargins(4, 4, 4, 4)
            kl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            kl.addWidget(make_badge(k_txt, k_col))
            self.table.setCellWidget(idx, 1, k_wrap)

            seed_txt = str(ch.default_seed) if ch.default_seed is not None else "Tự động"
            self.table.setItem(idx, 2, QTableWidgetItem(f"{ch.name}\nHạt giống: {seed_txt}"))
            self.table.setItem(idx, 3, QTableWidgetItem(ch.tag))
            self.table.setItem(idx, 4, QTableWidgetItem(ch.character_lock_prompt or "—"))
            self.table.setItem(idx, 5, QTableWidgetItem(f"{counts.get(ch.id, 0)} TK"))

            act = QWidget()
            al = QHBoxLayout(act)
            al.setContentsMargins(4, 6, 4, 6)
            al.setSpacing(5)
            btn_sync = icon_btn("Đồng Bộ Dàn", "upload", variant="teal", icon_color="#22D3EE")
            btn_sync.clicked.connect(lambda _c=False, cid=ch.id, tg=ch.tag: self._sync_character_all(cid, tg))

            btn_del = QPushButton()
            btn_del.setObjectName("BtnDanger")
            btn_del.setIcon(svg_icon("trash", "#FB7185", 14))
            btn_del.setIconSize(QSize(14, 14))
            btn_del.setFixedWidth(32)
            btn_del.clicked.connect(lambda _c=False, cid=ch.id, tg=ch.tag: self._delete_char(cid, tg))

            al.addWidget(btn_sync)
            al.addWidget(btn_del)
            self.table.setCellWidget(idx, 6, act)
