from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sqlmodel import select

from core.context import StudioContext
from core.database import Account, Character, Job, utc_now
from engine.audio_ops import SFX_CATALOG, VOICE_CATALOG
from engine.camera_presets import (
    CAMERA_MOTION_LABELS,
    CAMERA_MOTION_PRESETS,
    LENS_LABELS,
    LENS_PRESETS,
    LIGHTING_LABELS,
    LIGHTING_PRESETS,
    SHOT_SIZE_LABELS,
    SHOT_SIZE_PRESETS,
    CameraPresetConfig,
)
from engine.importers import SAMPLE_CSV_CONTENT, import_jobs_from_tabular_bytes
from engine.templates_library import COMMERCIAL_TEMPLATES
from engine.video_skills_hub import DIRECTOR_LENS_OVERLAYS, VIRAL_HOOK_PATTERNS
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.icons import svg_icon, svg_pixmap
from ui_desktop.skills_dialog import SkillHubDialog
from ui_desktop.theme import load_image_pixmap, make_badge
from ui_desktop.video_player import EmbeddedVideoDock, reveal_in_explorer
from ui_desktop.widgets import MultiSelectIngredientPicker, ToggleSwitch, icon_btn

JOB_BADGE_COLORS = {
    "queued": "slate",
    "uploading": "blue",
    "submitted": "blue",
    "downloading": "indigo",
    "done": "green",
    "failed": "red",
    "policy_rejected": "amber",
    "paused": "amber",
}

JOB_STATUS_VI = {
    "queued": "ĐANG CHỜ",
    "uploading": "ĐANG TẠO VIDEO",
    "submitted": "ĐANG TẠO VIDEO",
    "downloading": "ĐANG TẢI VỀ",
    "done": "HOÀN TẤT",
    "failed": "THẤT BẠI",
    "policy_rejected": "VI PHẠM NỘI DUNG",
    "paused": "TẠM DỪNG",
}

JOB_MODE_VI = {
    "t2v": "VĂN BẢN → VIDEO",
    "i2v": "HÌNH ẢNH → VIDEO",
    "chain": "NỐI CẢNH",
    "char_ref": "NHÂN VẬT",
}

ALL_PROJECTS_LABEL = "Tất cả dự án"


class StudioTab(QWidget):
    """
    100% Vietnamese Split-Workspace Video Creation Studio featuring 3 dedicated modes:
      0. Văn Bản → Video (Prompt-to-Video: single or multi-line batch + optional auto-chain)
      1. Hình Ảnh → Video (Image-to-Video: First/Last frame thumbnail cards + multi-image batch)
      2. AI Tự Dựng Phim (AI Storyboard Director + 12 Commercial Templates)
    """

    def __init__(
        self,
        ctx: StudioContext,
        runner: AsyncioEngineRunner,
        notify_cb,
        *,
        on_open_gallery_project=None,
        on_output_dir_changed=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.runner = runner
        self.notify = notify_cb
        self.on_open_gallery_project = on_open_gallery_project
        self.on_output_dir_changed = on_output_dir_changed
        self.setAcceptDrops(True)
        self._last_sig: tuple = ()
        self._row_output_paths: list[str] = []

        self._i2v_first_frames: list[Path] = []
        self._i2v_last_frame: Path | None = None

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        # ==============================================================
        # Left Panel (432px): 3-Mode Video Creation Inspector
        # ==============================================================
        inspector = QFrame()
        inspector.setObjectName("Card")
        inspector.setFixedWidth(432)
        il = QVBoxLayout(inspector)
        il.setContentsMargins(15, 14, 15, 14)
        il.setSpacing(9)

        # 3-Way Creation Mode Switcher
        seg_frame = QFrame()
        seg_frame.setObjectName("SubCard")
        seg_lay = QHBoxLayout(seg_frame)
        seg_lay.setContentsMargins(4, 4, 4, 4)
        seg_lay.setSpacing(4)

        self.btn_mode_t2v = QPushButton("Văn Bản → Video")
        self.btn_mode_i2v = QPushButton("Hình Ảnh → Video")
        self.btn_mode_agent = QPushButton("AI Tự Dựng Phim")
        self._mode_buttons = (self.btn_mode_t2v, self.btn_mode_i2v, self.btn_mode_agent)

        self._mode_grp = QButtonGroup(self)
        self._mode_grp.setExclusive(True)
        for idx, b in enumerate(self._mode_buttons):
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(32)
            self._mode_grp.addButton(b, idx)
            seg_lay.addWidget(b, 1)
        il.addWidget(seg_frame)

        # Shared Project Name, Parallel Account Concurrency, & Multi-Take Header
        proj_grid = QGridLayout()
        proj_grid.setHorizontalSpacing(7)
        proj_grid.setVerticalSpacing(4)

        lp = QLabel("TÊN DỰ ÁN")
        lp.setObjectName("FieldLabel")
        self.ag_proj_edit = QLineEdit("Du_An_Video_01")
        self.ag_proj_edit.textChanged.connect(lambda _t: self.refresh_output_folder_bar())

        lc = QLabel("ACC CÙNG LÚC")
        lc.setObjectName("FieldLabel")
        self.conc_quick_spin = QSpinBox()
        self.conc_quick_spin.setRange(1, 50)
        self.conc_quick_spin.setValue(max(1, int(self.ctx.config.scheduler.max_concurrency)))
        self.conc_quick_spin.setToolTip(
            "Số tài khoản chạy song song cùng lúc (VD: đặt 12 → 12 cảnh chia cho 12 acc làm & tải cùng 1 lúc)"
        )
        self.conc_quick_spin.valueChanged.connect(self._on_quick_concurrency_changed)

        lt = QLabel("BẢN QUAY")
        lt.setObjectName("FieldLabel")
        self.takes_spin = QSpinBox()
        self.takes_spin.setRange(1, 4)
        self.takes_spin.setValue(1)
        self.takes_spin.setToolTip("Quay 1–4 bản song song và tự động chọn bản sắc nét nhất")

        proj_grid.addWidget(lp, 0, 0)
        proj_grid.addWidget(lc, 0, 1)
        proj_grid.addWidget(lt, 0, 2)
        proj_grid.addWidget(self.ag_proj_edit, 1, 0)
        proj_grid.addWidget(self.conc_quick_spin, 1, 1)
        proj_grid.addWidget(self.takes_spin, 1, 2)
        proj_grid.setColumnStretch(0, 4)
        proj_grid.setColumnStretch(1, 2)
        proj_grid.setColumnStretch(2, 2)
        il.addLayout(proj_grid)

        # Shared Multi-Select Ingredients Pickers (@Nhân vật, #Sản phẩm, $Bối cảnh — up to 10 refs/scene!)
        ing_grid = QGridLayout()
        ing_grid.setHorizontalSpacing(8)
        ing_grid.setVerticalSpacing(4)
        l_c = QLabel("@NHÂN VẬT (TÍCH NHIỀU)")
        l_c.setObjectName("FieldLabel")
        l_p = QLabel("#SẢN PHẨM / ĐẠO CỤ")
        l_p.setObjectName("FieldLabel")
        l_e = QLabel("$BỐI CẢNH KHÔNG GIAN (TÍCH NHIỀU)")
        l_e.setObjectName("FieldLabel")

        self.char_picker = MultiSelectIngredientPicker(
            "— Tích chọn @Nhân vật —",
            empty_hint="Chưa có nhân vật nào (qua tab Kho Nguyên Liệu để thêm)",
            accent_hex="#6366F1",
        )
        self.prod_picker = MultiSelectIngredientPicker(
            "— Tích chọn #Đạo cụ —",
            empty_hint="Chưa có sản phẩm/đạo cụ nào trong Kho Nguyên Liệu",
            accent_hex="#14B8A6",
        )
        self.env_picker = MultiSelectIngredientPicker(
            "— Tích chọn $Bối cảnh không gian —",
            empty_hint="Chưa có bối cảnh nào trong Kho Nguyên Liệu",
            accent_hex="#F59E0B",
        )
        # Keep backward-compatible aliases
        self.char_combo = self.char_picker
        self.prod_combo = self.prod_picker
        self.env_combo = self.env_picker

        self.char_picker.selection_changed.connect(self._refresh_multi_ref_summary)
        self.prod_picker.selection_changed.connect(self._refresh_multi_ref_summary)
        self.env_picker.selection_changed.connect(self._refresh_multi_ref_summary)

        ing_grid.addWidget(l_c, 0, 0)
        ing_grid.addWidget(l_p, 0, 1)
        ing_grid.addWidget(self.char_picker, 1, 0)
        ing_grid.addWidget(self.prod_picker, 1, 1)
        ing_grid.addWidget(l_e, 2, 0, 1, 2)
        ing_grid.addWidget(self.env_picker, 3, 0, 1, 2)
        il.addLayout(ing_grid)

        # Live Multi-Ref Counter & 1-Click @Tag Inserter Strip
        ref_strip = QFrame()
        ref_strip.setObjectName("SubCard")
        rs_lay = QHBoxLayout(ref_strip)
        rs_lay.setContentsMargins(8, 5, 8, 5)
        rs_lay.setSpacing(6)
        self.multi_ref_lbl = QLabel("Chưa ghim tham chiếu (tích chọn tới 10 nhân vật/đạo cụ cùng cảnh)")
        self.multi_ref_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.multi_ref_lbl.setWordWrap(True)
        self.multi_ref_lbl.setStyleSheet("color: #94A3B8; font-size: 11px;")
        self.btn_insert_tags = QPushButton("+ Chèn @Mã")
        self.btn_insert_tags.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_insert_tags.setFixedHeight(24)
        self.btn_insert_tags.setToolTip("Chèn nhanh các @mã đã tích chọn vào vị trí con trỏ ô câu lệnh để chỉ đạo từng nhân vật")
        self.btn_insert_tags.setStyleSheet(
            "QPushButton { background-color: rgba(20, 184, 166, 0.16); color: #2DD4BF; "
            "border: 1px solid rgba(45, 212, 191, 0.38); border-radius: 5px; font-size: 11px; font-weight: 700; padding: 2px 8px; }"
            "QPushButton:hover { background-color: rgba(20, 184, 166, 0.28); }"
            "QPushButton:disabled { background-color: #151B28; color: #475569; border-color: #232C40; }"
        )
        self.btn_insert_tags.setEnabled(False)
        self.btn_insert_tags.clicked.connect(self._insert_selected_tags_to_prompt)
        rs_lay.addWidget(self.multi_ref_lbl, 1)
        rs_lay.addWidget(self.btn_insert_tags)
        il.addWidget(ref_strip)

        # Shared Voiceover & Lip-Sync Row
        lv = QLabel("GIỌNG THUYẾT MINH TỰ ĐỘNG")
        lv.setObjectName("FieldLabel")
        self.voice_combo = QComboBox()
        for vid, vlabel in VOICE_CATALOG.items():
            self.voice_combo.addItem(vlabel, vid)
        il.addWidget(lv)
        il.addWidget(self.voice_combo)

        self.lipsync_chk = ToggleSwitch("Bật nhép khẩu hình nhân vật theo giọng đọc")
        self.lipsync_chk.toggled.connect(self._check_lipsync_hardware)
        il.addWidget(self.lipsync_chk)

        # Quick GitHub & Forum AI Video Skills Strip (Inline Skill + Director + 2s Hook + Prompt Doctor + Reverse MP4)
        sk_box = QFrame()
        sk_box.setObjectName("SubCard")
        sk_lay = QVBoxLayout(sk_box)
        sk_lay.setContentsMargins(8, 7, 8, 7)
        sk_lay.setSpacing(5)

        sk_hdr = QHBoxLayout()
        sk_hdr.setSpacing(5)
        sk_lbl = QLabel("TUYỆT KỸ AI (GITHUB & DIỄN ĐÀN)")
        sk_lbl.setStyleSheet("color: #38BDF8; font-size: 10.5px; font-weight: 800; letter-spacing: 0.4px;")
        self.btn_prompt_doctor = QPushButton("⚡ Nâng Prompt")
        self.btn_prompt_doctor.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prompt_doctor.setFixedHeight(23)
        self.btn_prompt_doctor.setToolTip("Chẩn đoán lỗi & nâng cấp câu lệnh hiện tại theo cấu trúc 5 tầng Mx-Shell + Quy tắc trừ I2V")
        self.btn_prompt_doctor.setStyleSheet(
            "QPushButton { background-color: rgba(99, 102, 241, 0.22); color: #A5B4FC; "
            "border: 1px solid rgba(129, 140, 248, 0.45); border-radius: 5px; font-size: 10.5px; font-weight: 700; padding: 1px 7px; }"
            "QPushButton:hover { background-color: rgba(99, 102, 241, 0.36); }"
        )
        self.btn_prompt_doctor.clicked.connect(self._quick_upgrade_active_prompt)

        self.btn_reverse_mp4 = QPushButton("Mổ Xẻ Video")
        self.btn_reverse_mp4.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reverse_mp4.setFixedHeight(23)
        self.btn_reverse_mp4.setToolTip("Bóc tách bất kỳ video TikTok/Reels (.mp4) nào ra danh sách cảnh, góc máy & prompt để Clone")
        self.btn_reverse_mp4.setStyleSheet(
            "QPushButton { background-color: rgba(16, 185, 129, 0.18); color: #34D399; "
            "border: 1px solid rgba(52, 211, 153, 0.42); border-radius: 5px; font-size: 10.5px; font-weight: 700; padding: 1px 7px; }"
            "QPushButton:hover { background-color: rgba(16, 185, 129, 0.32); }"
        )
        self.btn_reverse_mp4.clicked.connect(lambda: self.open_skills_hub(initial_tab=2))

        self.btn_open_skill_hub = QPushButton("Kho Skill")
        self.btn_open_skill_hub.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_skill_hub.setFixedHeight(23)
        self.btn_open_skill_hub.setToolTip("Mở trọn bộ Kho Tuyệt Kỹ Video AI (16+ Skill, 16 Đạo Diễn, FPV Điểm dừng 1..N, Nạp SKILL.md)")
        self.btn_open_skill_hub.setStyleSheet(
            "QPushButton { background-color: rgba(245, 158, 11, 0.18); color: #FBBF24; "
            "border: 1px solid rgba(251, 191, 36, 0.42); border-radius: 5px; font-size: 10.5px; font-weight: 700; padding: 1px 7px; }"
            "QPushButton:hover { background-color: rgba(245, 158, 11, 0.32); }"
        )
        self.btn_open_skill_hub.clicked.connect(lambda: self.open_skills_hub(initial_tab=0))

        sk_hdr.addWidget(sk_lbl)
        sk_hdr.addStretch()
        sk_hdr.addWidget(self.btn_prompt_doctor)
        sk_hdr.addWidget(self.btn_reverse_mp4)
        sk_hdr.addWidget(self.btn_open_skill_hub)
        sk_lay.addLayout(sk_hdr)

        sk_combos = QGridLayout()
        sk_combos.setHorizontalSpacing(6)
        sk_combos.setVerticalSpacing(4)
        self.skill_quick_combo = QComboBox()
        self.reload_skill_combos()
        self.director_quick_combo = QComboBox()
        for d in DIRECTOR_LENS_OVERLAYS.values():
            short_d = d.name_vi.split("—")[0].strip()
            self.director_quick_combo.addItem(short_d, d.director_id)
        self.hook_quick_combo = QComboBox()
        for hk in VIRAL_HOOK_PATTERNS.values():
            self.hook_quick_combo.addItem(hk.title_vi, hk.hook_id)

        sk_combos.addWidget(self.skill_quick_combo, 0, 0)
        sk_combos.addWidget(self.director_quick_combo, 0, 1)
        sk_combos.addWidget(self.hook_quick_combo, 1, 0, 1, 2)
        sk_lay.addLayout(sk_combos)
        il.addWidget(sk_box)

        # Stacked Sub-Panels (0 = Văn Bản → Video, 1 = Hình Ảnh → Video, 2 = AI Tự Dựng Phim)
        self.inspector_stack = QStackedWidget()

        # ==============================================================
        # Sub-Panel 0: Văn Bản → Video (Prompt-to-Video)
        # ==============================================================
        p_t2v = QWidget()
        ptl = QVBoxLayout(p_t2v)
        ptl.setContentsMargins(0, 2, 0, 0)
        ptl.setSpacing(7)

        lcam = QLabel("GÓC MÁY & ÁNH SÁNG ĐẠO DIỄN")
        lcam.setObjectName("FieldLabel")
        ptl.addWidget(lcam)

        cam_grid = QGridLayout()
        cam_grid.setHorizontalSpacing(8)
        cam_grid.setVerticalSpacing(5)
        self.shot_combo = QComboBox()
        for k in SHOT_SIZE_PRESETS:
            self.shot_combo.addItem(SHOT_SIZE_LABELS.get(k, k), k)
        self.motion_combo = QComboBox()
        for k in CAMERA_MOTION_PRESETS:
            self.motion_combo.addItem(CAMERA_MOTION_LABELS.get(k, k), k)
        self.lens_combo = QComboBox()
        for k in LENS_PRESETS:
            self.lens_combo.addItem(LENS_LABELS.get(k, k), k)
        self.light_combo = QComboBox()
        for k in LIGHTING_PRESETS:
            self.light_combo.addItem(LIGHTING_LABELS.get(k, k), k)
        cam_grid.addWidget(self.shot_combo, 0, 0)
        cam_grid.addWidget(self.motion_combo, 0, 1)
        cam_grid.addWidget(self.lens_combo, 1, 0)
        cam_grid.addWidget(self.light_combo, 1, 1)
        ptl.addLayout(cam_grid)

        opt_row = QHBoxLayout()
        self.t2v_chain_chk = ToggleSwitch("Tự nối mượt các cảnh")
        self.t2v_chain_chk.setToolTip("Khi nhập nhiều dòng, tự lấy khung hình nét nhất cuối cảnh trước làm đầu cảnh sau")
        self.sfx_combo = QComboBox()
        for sk, slbl in SFX_CATALOG.items():
            self.sfx_combo.addItem(slbl, sk)
        opt_row.addWidget(self.t2v_chain_chk)
        opt_row.addWidget(self.sfx_combo, 1)
        ptl.addLayout(opt_row)

        lp_txt = QLabel("NHẬP CÂU LỆNH TẠO VIDEO (MỖI DÒNG = 1 VIDEO)")
        lp_txt.setObjectName("FieldLabel")
        ptl.addWidget(lp_txt)

        self.t2v_prompt_area = QPlainTextEdit()
        self.t2v_prompt_area.setPlaceholderText(
            "Nhập mô tả cảnh muốn tạo video (thêm lời thoại sau dấu || nếu cần):\n"
            "VD: Cô gái mặc áo dài trắng bước đi dưới nắng chiều phố cổ, điện ảnh 4K || Vẻ đẹp dịu dàng vượt thời gian."
        )
        self.t2v_prompt_area.setMinimumHeight(88)
        ptl.addWidget(self.t2v_prompt_area, 1)

        t2v_act = QHBoxLayout()
        btn_t2v_now = icon_btn("Tạo Video Ngay", "play", variant="success", icon_color="#FFFFFF")
        btn_t2v_now.setMinimumHeight(36)
        btn_t2v_now.clicked.connect(lambda: self._enqueue_t2v_prompts(start_now=True))
        btn_t2v_queue = icon_btn("Thêm Hàng Đợi", "plus", variant="primary")
        btn_t2v_queue.setMinimumHeight(36)
        btn_t2v_queue.clicked.connect(lambda: self._enqueue_t2v_prompts(start_now=False))
        t2v_act.addWidget(btn_t2v_now, 3)
        t2v_act.addWidget(btn_t2v_queue, 2)
        ptl.addLayout(t2v_act)

        csv_row = QHBoxLayout()
        csv_btn = icon_btn("Nhập Tệp TXT / CSV / Excel", "upload", variant="secondary", icon_color="#CBD5E1")
        csv_btn.clicked.connect(self._pick_batch_file)
        smp_btn = icon_btn("Tải Tệp Mẫu", "download", variant="secondary", icon_color="#CBD5E1")
        smp_btn.clicked.connect(self._save_sample_csv)
        csv_row.addWidget(csv_btn, 1)
        csv_row.addWidget(smp_btn, 1)
        ptl.addLayout(csv_row)

        self.inspector_stack.addWidget(p_t2v)

        # ==============================================================
        # Sub-Panel 1: Hình Ảnh → Video (Image-to-Video)
        # ==============================================================
        p_i2v = QWidget()
        pil = QVBoxLayout(p_i2v)
        pil.setContentsMargins(0, 2, 0, 0)
        pil.setSpacing(7)

        l_img = QLabel("CHỌN ẢNH ĐẦU VÀO (HỖ TRỢ 1 ẢNH HOẶC NHIỀU ẢNH HÀNG LOẠT)")
        l_img.setObjectName("FieldLabel")
        pil.addWidget(l_img)

        frames_row = QHBoxLayout()
        frames_row.setSpacing(8)

        # First Frame Box
        f1_col = QVBoxLayout()
        f1_col.setSpacing(5)
        self.i2v_first_preview = QLabel("Chưa chọn ảnh gốc\n(Bắt buộc)")
        self.i2v_first_preview.setFixedHeight(104)
        self.i2v_first_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.i2v_first_preview.setWordWrap(True)
        self.i2v_first_preview.setStyleSheet(
            "background-color: #0D111A; border: 1.5px dashed #3B4A6B; "
            "border-radius: 9px; color: #94A3B8; font-size: 11px;"
        )
        btn_pick_first = icon_btn("Chọn Ảnh Đầu", "folder", variant="primary")
        btn_pick_first.clicked.connect(self._pick_i2v_first_image)
        f1_col.addWidget(self.i2v_first_preview)
        f1_col.addWidget(btn_pick_first)

        # Last Frame Box (Optional)
        f2_col = QVBoxLayout()
        f2_col.setSpacing(5)
        self.i2v_last_preview = QLabel("Ảnh khung cuối\n(Tùy chọn khóa đích)")
        self.i2v_last_preview.setFixedHeight(104)
        self.i2v_last_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.i2v_last_preview.setWordWrap(True)
        self.i2v_last_preview.setStyleSheet(
            "background-color: #0D111A; border: 1.5px dashed #263148; "
            "border-radius: 9px; color: #64748B; font-size: 11px;"
        )
        btn_pick_last = icon_btn("Chọn Ảnh Cuối", "folder", variant="secondary", icon_color="#CBD5E1")
        btn_pick_last.clicked.connect(self._pick_i2v_last_image)
        f2_col.addWidget(self.i2v_last_preview)
        f2_col.addWidget(btn_pick_last)

        frames_row.addLayout(f1_col, 1)
        frames_row.addLayout(f2_col, 1)
        pil.addLayout(frames_row)

        batch_img_row = QHBoxLayout()
        btn_multi_img = icon_btn("Chọn Nhiều Ảnh (Gộp Chung Cảnh / Hàng Loạt)", "upload", variant="teal", icon_color="#22D3EE")
        btn_multi_img.clicked.connect(self._pick_i2v_multi_images)
        btn_clr_img = icon_btn("Xóa Ảnh", "trash", variant="secondary", icon_color="#CBD5E1")
        btn_clr_img.clicked.connect(self._clear_i2v_images)
        batch_img_row.addWidget(btn_multi_img, 3)
        batch_img_row.addWidget(btn_clr_img, 1)
        pil.addLayout(batch_img_row)

        i2v_cam_row = QHBoxLayout()
        self.i2v_motion_combo = QComboBox()
        for k in CAMERA_MOTION_PRESETS:
            self.i2v_motion_combo.addItem(CAMERA_MOTION_LABELS.get(k, k), k)
        self.i2v_sfx_combo = QComboBox()
        for sk, slbl in SFX_CATALOG.items():
            self.i2v_sfx_combo.addItem(slbl, sk)
        i2v_cam_row.addWidget(self.i2v_motion_combo, 1)
        i2v_cam_row.addWidget(self.i2v_sfx_combo, 1)
        pil.addLayout(i2v_cam_row)

        i2v_pair_row = QHBoxLayout()
        self.i2v_pair_combo = QComboBox()
        self.i2v_pair_combo.addItem("Gộp tất cả ảnh vào CHUNG 1 CẢNH (4–10 nhân vật)", "multi_ref_scene")
        self.i2v_pair_combo.addItem("Ghép cặp 1–1 (Ảnh N → Dòng N tạo riêng)", "pair_1to1")
        self.i2v_pair_combo.addItem("Dùng chung 1 ảnh mẫu cho mọi dòng lệnh", "shared_ref")
        self.i2v_pair_combo.currentIndexChanged.connect(lambda _idx: self._refresh_i2v_multi_preview_text())
        self.i2v_norm_chk = ToggleSwitch("Chuẩn khung 16:9/9:16")
        self.i2v_norm_chk.setChecked(True)
        self.i2v_norm_chk.setToolTip("Tự chuẩn hóa kích thước ảnh gốc khớp đúng tỷ lệ khung video chống viền đen")
        i2v_pair_row.addWidget(self.i2v_pair_combo, 1)
        i2v_pair_row.addWidget(self.i2v_norm_chk)
        pil.addLayout(i2v_pair_row)

        li_p = QLabel("MÔ TẢ CHUYỂN ĐỘNG CHO ẢNH (& LỜI THOẠI SAU DẤU || NẾU CẦN)")
        li_p.setObjectName("FieldLabel")
        pil.addWidget(li_p)

        self.i2v_prompt_area = QPlainTextEdit()
        self.i2v_prompt_area.setPlaceholderText(
            "VD: Nhân vật mỉm cười tự nhiên, máy quay tiến chậm vào sản phẩm, ánh sáng lung linh || Sản phẩm chính hãng chất lượng cao!"
        )
        self.i2v_prompt_area.setMinimumHeight(70)
        pil.addWidget(self.i2v_prompt_area, 1)

        i2v_act = QHBoxLayout()
        btn_i2v_now = icon_btn("Tạo Video Từ Ảnh Ngay", "play", variant="success", icon_color="#FFFFFF")
        btn_i2v_now.setMinimumHeight(36)
        btn_i2v_now.clicked.connect(lambda: self._enqueue_i2v_jobs(start_now=True))
        btn_i2v_queue = icon_btn("Thêm Hàng Đợi", "plus", variant="primary")
        btn_i2v_queue.setMinimumHeight(36)
        btn_i2v_queue.clicked.connect(lambda: self._enqueue_i2v_jobs(start_now=False))
        i2v_act.addWidget(btn_i2v_now, 3)
        i2v_act.addWidget(btn_i2v_queue, 2)
        pil.addLayout(i2v_act)

        self.inspector_stack.addWidget(p_i2v)

        # ==============================================================
        # Sub-Panel 2: AI Tự Dựng Phim (AI Video Agent + 12 Templates)
        # ==============================================================
        p_agent = QWidget()
        pal = QVBoxLayout(p_agent)
        pal.setContentsMargins(0, 2, 0, 0)
        pal.setSpacing(8)

        tpl_row = QGridLayout()
        tpl_row.setHorizontalSpacing(8)
        ltpl = QLabel("KHUÔN MẪU KỊCH BẢN THƯƠNG MẠI")
        ltpl.setObjectName("FieldLabel")
        lcnt = QLabel("SỐ CẢNH")
        lcnt.setObjectName("FieldLabel")
        self.tpl_combo = QComboBox()
        for tpl in COMMERCIAL_TEMPLATES:
            self.tpl_combo.addItem(tpl.title, tpl.template_id)
        self.ag_scenes_spin = QSpinBox()
        self.ag_scenes_spin.setRange(2, 10)
        self.ag_scenes_spin.setValue(4)
        tpl_row.addWidget(ltpl, 0, 0)
        tpl_row.addWidget(lcnt, 0, 1)
        tpl_row.addWidget(self.tpl_combo, 1, 0)
        tpl_row.addWidget(self.ag_scenes_spin, 1, 1)
        tpl_row.setColumnStretch(0, 4)
        tpl_row.setColumnStretch(1, 1)
        pal.addLayout(tpl_row)

        lbrief = QLabel("MÔ TẢ NGẮN Ý TƯỞNG HOẶC SẢN PHẨM CẦN LÀM PHIM")
        lbrief.setObjectName("FieldLabel")
        self.brief_edit = QPlainTextEdit()
        self.brief_edit.setPlaceholderText(
            "Chỉ cần gõ ý tưởng ngắn bằng tiếng Việt, AI sẽ tự viết từng cảnh quay & lời thoại:\n"
            "VD: Tinh chất dưỡng sáng da mờ thâm sau 7 ngày, thấm nhanh cho da dầu..."
        )
        self.brief_edit.setMinimumHeight(105)
        pal.addWidget(lbrief)
        pal.addWidget(self.brief_edit, 1)

        btn_agent_gen = icon_btn("AI Tự Viết Kịch Bản && Đẩy Hàng Đợi", "sparkles", variant="primary")
        btn_agent_gen.setMinimumHeight(38)
        btn_agent_gen.clicked.connect(self._run_video_agent)

        btn_sb_preview = icon_btn("Tạo Bộ Ảnh Xem Trước Khóa Đầu–Cuối", "camera", variant="teal", icon_color="#22D3EE")
        btn_sb_preview.setMinimumHeight(35)
        btn_sb_preview.clicked.connect(self._generate_storyboards)

        pal.addWidget(btn_agent_gen)
        pal.addWidget(btn_sb_preview)
        self.inspector_stack.addWidget(p_agent)

        il.addWidget(self.inspector_stack, 1)

        self._mode_grp.idClicked.connect(self._switch_inspector_mode)
        self._switch_inspector_mode(0)

        root.addWidget(inspector)

        # ==============================================================
        # Right Panel: Full-Height Production Timeline & Queue
        # ==============================================================
        q_card = QFrame()
        q_card.setObjectName("Card")
        ql = QVBoxLayout(q_card)
        ql.setContentsMargins(16, 15, 16, 15)
        ql.setSpacing(12)

        q_bar = QHBoxLayout()
        q_bar.setSpacing(8)
        q_col = QVBoxLayout()
        q_col.setSpacing(2)
        self.q_title = QLabel("Hàng Đợi Sản Xuất")
        self.q_title.setObjectName("SectionTitle")
        q_sub = QLabel("Kéo thả .txt, .csv, .xlsx hoặc tệp ảnh")
        q_sub.setObjectName("MutedText")
        q_col.addWidget(self.q_title)
        q_col.addWidget(q_sub)
        q_bar.addLayout(q_col)
        q_bar.addStretch()

        self.filter_combo = QComboBox()
        self.filter_combo.setMinimumWidth(135)
        self.filter_combo.addItem(ALL_PROJECTS_LABEL)
        self.filter_combo.currentTextChanged.connect(lambda _t: self.refresh_queue(force=True))

        self.q_run_btn = icon_btn("Chạy Hàng Đợi", "play", variant="success", icon_color="#FFFFFF")
        self.q_run_btn.clicked.connect(self._toggle_queue_execution)

        retry_all_btn = icon_btn("Chạy Lại Lỗi", "refresh", variant="warning", icon_color="#FBBF24")
        retry_all_btn.clicked.connect(self._retry_failed)
        clear_done_btn = icon_btn("Xóa Cảnh Xong", "trash", variant="secondary", icon_color="#CBD5E1")
        clear_done_btn.clicked.connect(self._clear_done)

        q_bar.addWidget(self.filter_combo)
        q_bar.addWidget(self.q_run_btn)
        q_bar.addWidget(retry_all_btn)
        q_bar.addWidget(clear_done_btn)
        ql.addLayout(q_bar)

        # Live Queue Execution / Diagnostics Strip (shows immediately why jobs are running or waiting)
        self.q_state_banner = QFrame()
        self.q_state_banner.setObjectName("SubCard")
        qs_lay = QHBoxLayout(self.q_state_banner)
        qs_lay.setContentsMargins(11, 6, 11, 6)
        qs_lay.setSpacing(8)
        self.q_state_lbl = QLabel("")
        self.q_state_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.q_state_lbl.setWordWrap(True)
        self.q_state_lbl.setStyleSheet("font-size: 11.5px; color: #E2E8F0;")
        qs_lay.addWidget(self.q_state_lbl, 1)
        self.q_state_banner.setVisible(False)
        ql.addWidget(self.q_state_banner)

        # Prominent Output Folder Location Bar + Open / Change / Go to Gallery
        out_bar = QFrame()
        out_bar.setObjectName("SubCard")
        obl = QHBoxLayout(out_bar)
        obl.setContentsMargins(11, 7, 11, 7)
        obl.setSpacing(8)
        out_ic = QLabel()
        out_ic.setPixmap(svg_pixmap("folder", "#34D399", 16))
        self.out_dir_lbl = QLabel("")
        self.out_dir_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.out_dir_lbl.setWordWrap(True)
        self.out_dir_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        btn_open_out = icon_btn("Mở Thư Mục", "folder", variant="teal", icon_color="#22D3EE")
        btn_open_out.clicked.connect(self._open_active_output_folder)
        btn_pick_out = icon_btn("Đổi Nơi Lưu", "sliders", variant="secondary", icon_color="#CBD5E1")
        btn_pick_out.clicked.connect(self._change_output_folder)
        btn_goto_gal = icon_btn("Phòng Dựng & Ghép", "film", variant="primary")
        btn_goto_gal.clicked.connect(self._jump_to_gallery)

        obl.addWidget(out_ic)
        obl.addWidget(self.out_dir_lbl, 1)
        obl.addWidget(btn_open_out)
        obl.addWidget(btn_pick_out)
        obl.addWidget(btn_goto_gal)
        ql.addWidget(out_bar)

        self.table = QTableWidget(0, 6)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(True)
        self.table.setHorizontalHeaderLabels(
            ["Cảnh", "Dự Án & Kiểu Tạo", "Câu Lệnh & Tệp Xuất", "TK & Độ Nét", "Trạng Thái", "Xem & Thao Tác"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.cellDoubleClicked.connect(self._on_row_double_clicked)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 48)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 146)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(3, 124)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(4, 138)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(5, 198)
        ql.addWidget(self.table, 1)

        # Embedded In-App Video Preview Dock right inside Xưởng Tạo Video!
        self.video_dock = EmbeddedVideoDock(self)
        ql.addWidget(self.video_dock)

        root.addWidget(q_card, 1)

        self.reload_characters()
        self.refresh_output_folder_bar()
        self.refresh_queue(force=True)

    def _switch_inspector_mode(self, idx: int) -> None:
        self.inspector_stack.setCurrentIndex(idx)
        for i, btn in enumerate(self._mode_buttons):
            active = i == idx
            btn.blockSignals(True)
            btn.setChecked(active)
            btn.blockSignals(False)
            if active:
                btn.setStyleSheet(
                    "background-color: #6366F1; color: #FFFFFF; border: none; "
                    "border-radius: 6px; font-weight: 700; padding: 4px 6px;"
                )
            else:
                btn.setStyleSheet(
                    "background-color: transparent; color: #94A3B8; border: none; "
                    "border-radius: 6px; font-weight: 600; padding: 4px 6px;"
                )

    def _check_lipsync_hardware(self, checked: bool) -> None:
        if not checked:
            return
        hw = self.ctx.refresh_hardware_report()
        ls_feat = next((f for f in hw.features if f.code == "[15]"), None)
        if ls_feat and ls_feat.status != "READY":
            QMessageBox.warning(
                self,
                "Lưu Ý Phần Cứng Cho Nhép Khẩu Hình AI",
                f"Trạng thái trên máy hiện tại: {ls_feat.status}\n\n"
                f"{ls_feat.detail}\n\n"
                "Hệ thống vẫn sẽ chạy an toàn và tự lồng khớp giọng đọc nếu chưa cài nhân Nhép môi rời hoặc Khóa đám mây.",
            )

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                low = u.toLocalFile().lower()
                if low.endswith(
                    (".txt", ".csv", ".xlsx", ".xlsm", ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov", ".mkv", ".webm", ".md")
                ):
                    event.acceptProposedAction()
                    return

    def dropEvent(self, event: QDropEvent) -> None:
        img_files: list[Path] = []
        vid_files: list[Path] = []
        md_files: list[Path] = []
        for u in event.mimeData().urls():
            p = Path(u.toLocalFile())
            if not p.exists():
                continue
            suf = p.suffix.lower()
            if suf in (".txt", ".csv", ".xlsx", ".xlsm"):
                self._import_file_path(p)
            elif suf in (".png", ".jpg", ".jpeg", ".webp"):
                img_files.append(p)
            elif suf in (".mp4", ".mov", ".mkv", ".webm"):
                vid_files.append(p)
            elif suf == ".md":
                md_files.append(p)
        if md_files:
            for mf in md_files:
                self.ctx.skills_hub.import_custom_skill_file(mf)
            self.reload_skill_combos()
            self.notify(f"Đã nạp {len(md_files)} tệp SKILL.md vào Kho Tuyệt Kỹ AI!")
        if vid_files:
            self.open_skills_hub(initial_tab=2, initial_video_path=vid_files[0])
        if img_files:
            self._switch_inspector_mode(1)
            self._set_i2v_first_images(img_files)

    def reload_skill_combos(self) -> None:
        prev = str(self.skill_quick_combo.currentData() or "none") if hasattr(self, "skill_quick_combo") else "none"
        self.skill_quick_combo.blockSignals(True)
        self.skill_quick_combo.clear()
        self.skill_quick_combo.addItem("Tuyệt kỹ: Mặc định", "none")
        for sk in self.ctx.skills_hub.list_all_skills():
            self.skill_quick_combo.addItem(sk.title_vi, sk.skill_id)
        idx = self.skill_quick_combo.findData(prev)
        if idx >= 0:
            self.skill_quick_combo.setCurrentIndex(idx)
        self.skill_quick_combo.blockSignals(False)

    def _quick_upgrade_active_prompt(self) -> None:
        mode_idx = self.inspector_stack.currentIndex()
        editor = (
            self.t2v_prompt_area
            if mode_idx == 0
            else (self.i2v_prompt_area if mode_idx == 1 else self.brief_edit)
        )
        raw = editor.toPlainText().strip()
        if not raw:
            self.open_skills_hub(initial_tab=1)
            return
        sk_id = str(self.skill_quick_combo.currentData() or "none")
        dir_id = str(self.director_quick_combo.currentData() or "none")
        hk_id = str(self.hook_quick_combo.currentData() or "none")
        upgraded_lines: list[str] = []
        for ln in raw.splitlines():
            s = ln.strip()
            if not s:
                continue
            v_part, vo_part = ([x.strip() for x in s.split("||", 1)] if "||" in s else (s, ""))
            rep = self.ctx.skills_hub.audit_and_upgrade_prompt(
                v_part,
                mode="i2v" if mode_idx == 1 else "t2v",
                skill_id=sk_id,
                director_id=dir_id,
                hook_id=hk_id,
            )
            upgraded_lines.append(f"{rep.upgraded_prompt} || {vo_part}" if vo_part else rep.upgraded_prompt)
        editor.setPlainText("\n".join(upgraded_lines))
        self.notify("Bác Sĩ Prompt đã chuẩn hóa câu lệnh theo cấu trúc 5 tầng điện ảnh!")

    def open_skills_hub(self, initial_tab: int = 0, initial_video_path: Path | None = None) -> None:
        def _on_apply_from_hub(
            prompt_txt: str,
            preset: CameraPresetConfig | None,
            sk_id: str,
            dir_id: str,
            hk_id: str,
        ) -> None:
            self._switch_inspector_mode(0)
            self.t2v_prompt_area.setPlainText(prompt_txt)
            if preset is not None:
                for combo, val in (
                    (self.shot_combo, preset.shot_size),
                    (self.motion_combo, preset.camera_motion),
                    (self.lens_combo, preset.lens),
                    (self.light_combo, preset.lighting),
                ):
                    ci = combo.findData(val)
                    if ci >= 0:
                        combo.setCurrentIndex(ci)
            for combo, val in (
                (self.skill_quick_combo, sk_id),
                (self.director_quick_combo, dir_id),
                (self.hook_quick_combo, hk_id),
            ):
                ci = combo.findData(val)
                if ci >= 0:
                    combo.setCurrentIndex(ci)
            self.notify("Đã áp dụng tuyệt kỹ từ Kho Skill vào Xưởng Tạo Video!")

        dlg = SkillHubDialog(
            self.ctx,
            self.runner,
            initial_tab=initial_tab,
            initial_video_path=initial_video_path,
            default_project_name=self.ag_proj_edit.text().strip() or "Du_An_Video_01",
            selected_ingredients_fn=self._selected_ingredients,
            on_apply_prompt=_on_apply_from_hub,
            on_jobs_enqueued=lambda proj, cnt: (
                self.notify(f"Kho Tuyệt Kỹ đã đẩy {cnt} cảnh vào '{proj}' & bắt đầu tạo video!"),
                self.refresh_queue(force=True),
            ),
            on_custom_skills_changed=self.reload_skill_combos,
            parent=self,
        )
        dlg.exec()

    def reload_characters(self) -> None:
        chars: list[tuple[int, str, str]] = []
        prods: list[tuple[int, str, str]] = []
        envs: list[tuple[int, str, str]] = []

        with self.ctx.db.session() as sess:
            items = sess.exec(select(Character).order_by(Character.id)).all()
        for it in items:
            if it.id is None:
                continue
            label = f"{it.name} ({it.tag})"
            entry = (it.id, label, it.tag)
            if it.asset_kind == "product":
                prods.append(entry)
            elif it.asset_kind == "environment":
                envs.append(entry)
            else:
                chars.append(entry)

        self.char_picker.set_items(chars)
        self.prod_picker.set_items(prods)
        self.env_picker.set_items(envs)
        self._refresh_multi_ref_summary()

    def _refresh_multi_ref_summary(self) -> None:
        all_tags = (
            self.char_picker.selected_tags()
            + self.prod_picker.selected_tags()
            + self.env_picker.selected_tags()
        )
        self.btn_insert_tags.setEnabled(bool(all_tags))
        if not all_tags:
            self.multi_ref_lbl.setText(
                "<span style='color:#94A3B8;'>Chưa ghim tham chiếu (tích chọn tới 10 nhân vật/đạo cụ cùng cảnh)</span>"
            )
            return
        total = len(all_tags)
        shown = ", ".join(all_tags[:5]) + (f" +{total - 5}" if total > 5 else "")
        if total <= 10:
            self.multi_ref_lbl.setText(
                f"<b style='color:#34D399;'>Đang ghim {total}/10 ảnh tham chiếu:</b> "
                f"<span style='color:#E2E8F0;'>{shown}</span>"
            )
        else:
            self.multi_ref_lbl.setText(
                f"<b style='color:#FBBF24;'>Đã chọn {total} mục (vượt trần 10 ảnh/cảnh của Muse — lấy 10 mục đầu):</b> "
                f"<span style='color:#E2E8F0;'>{shown}</span>"
            )

    def _insert_selected_tags_to_prompt(self) -> None:
        tags = (
            self.char_picker.selected_tags()
            + self.prod_picker.selected_tags()
            + self.env_picker.selected_tags()
        )[:10]
        if not tags:
            return
        snippet = " ".join(tags) + " "
        mode_idx = self.inspector_stack.currentIndex()
        editor = (
            self.t2v_prompt_area
            if mode_idx == 0
            else (self.i2v_prompt_area if mode_idx == 1 else self.brief_edit)
        )
        editor.insertPlainText(snippet)
        editor.setFocus()

    def _selected_ingredients(self) -> tuple[int | None, list[int], str, str, str]:
        c_ids = self.char_picker.selected_ids()
        p_ids = self.prod_picker.selected_ids()
        e_ids = self.env_picker.selected_ids()
        c_tags = self.char_picker.selected_tags()
        p_tags = self.prod_picker.selected_tags()
        e_tags = self.env_picker.selected_tags()

        seen: set[int] = set()
        all_ids: list[int] = []
        for iid in [*c_ids, *p_ids, *e_ids]:
            if iid and iid not in seen:
                seen.add(iid)
                all_ids.append(iid)
        all_ids = all_ids[:10]

        primary_id = all_ids[0] if all_ids else None
        extra_ids = all_ids[1:] if len(all_ids) > 1 else []
        return primary_id, extra_ids, " ".join(c_tags), " ".join(p_tags), " ".join(e_tags)

    def _toggle_queue_execution(self) -> None:
        if self.ctx.scheduler.state in ("running", "paused_waiting_quota"):
            self.ctx.scheduler.pause()
            self.notify("Đã tạm dừng hàng đợi tạo video.")
            self.refresh_queue(force=True)
        else:
            self._maybe_start_scheduler(True)

    def _maybe_start_scheduler(self, start_now: bool) -> None:
        if start_now:
            self.runner.submit(
                self._start_sched_coro(),
                on_success=lambda _: self.refresh_queue(force=True),
                on_error=lambda e: self.notify(f"Lưu ý khi khởi chạy hàng đợi: {e}"),
            )
        else:
            self.ctx.scheduler.notify_new_work()

    async def _start_sched_coro(self) -> None:
        if self.ctx.vpn.kill_switch_active:
            try:
                await self.ctx.vpn.ensure_safe_exit()
            except Exception:
                pass
        self.ctx.scheduler.start()
        self.ctx.scheduler.notify_new_work()

    # ------------------------------------------------------------------
    # Mode 0: Văn Bản → Video (Prompt-to-Video)
    # ------------------------------------------------------------------
    def _enqueue_t2v_prompts(self, *, start_now: bool = False) -> None:
        lines = [ln.strip() for ln in self.t2v_prompt_area.toPlainText().splitlines() if ln.strip()]
        if not lines:
            QMessageBox.warning(self, "Thiếu câu lệnh", "Vui lòng nhập ít nhất 1 câu lệnh mô tả để tạo video.")
            return

        proj = self.ag_proj_edit.text().strip() or "Du_An_Video_01"
        primary_id, extra_ids, _, _, _ = self._selected_ingredients()
        use_chain = self.t2v_chain_chk.isChecked()
        cam_cfg = CameraPresetConfig(
            shot_size=str(self.shot_combo.currentData() or "auto"),
            camera_motion=str(self.motion_combo.currentData() or "auto"),
            lens=str(self.lens_combo.currentData() or "auto"),
            lighting=str(self.light_combo.currentData() or "auto"),
        )
        voice_id = str(self.voice_combo.currentData() or "vi-VN-HoaiMyNeural")
        sfx_tag = str(self.sfx_combo.currentData() or "none")
        takes = int(self.takes_spin.value())
        lipsync = self.lipsync_chk.isChecked()

        with self.ctx.db.session() as sess:
            last = sess.exec(
                select(Job).where(Job.project_name == proj).order_by(Job.scene_order.desc())  # type: ignore[union-attr]
            ).first()
            base_order = last.scene_order if last else 0

        for idx, raw_line in enumerate(lines, start=1):
            if "||" in raw_line:
                v_prompt, vo_txt = [x.strip() for x in raw_line.split("||", 1)]
            else:
                v_prompt, vo_txt = raw_line, ""

            v_prompt = self.ctx.skills_hub.apply_quick_skill_and_hook(
                v_prompt,
                skill_id=str(self.skill_quick_combo.currentData() or "none"),
                director_id=str(self.director_quick_combo.currentData() or "none"),
                hook_id=(str(self.hook_quick_combo.currentData() or "none") if idx == 1 else "none"),
                is_i2v=(use_chain and idx > 1),
            )

            cid = primary_id
            e_ids = list(extra_ids)
            for det in self.ctx.character_vault.find_all_ingredients_in_prompt(v_prompt):
                if det.id is not None:
                    if cid is None:
                        cid = det.id
                    elif det.id != cid and det.id not in e_ids:
                        e_ids.append(det.id)

            if use_chain:
                mode = "chain"
            elif cid is not None:
                mode = "char_ref"
            else:
                mode = "t2v"

            with self.ctx.db.session() as sess:
                job = Job(
                    project_name=proj,
                    scene_order=base_order + idx,
                    mode=mode,
                    prompt=v_prompt,
                    character_id=cid,
                    extra_ingredient_ids_json=json.dumps(e_ids),
                    narration_text=vo_txt or None,
                    voice_id=voice_id,
                    camera_preset_json=cam_cfg.to_json(),
                    sfx_tag=sfx_tag,
                    enable_lipsync=lipsync,
                    takes_count=takes,
                    status="queued",
                )
                sess.add(job)
                sess.commit()

        self.t2v_prompt_area.clear()
        self._maybe_start_scheduler(start_now)
        action_msg = "và bắt đầu tạo video ngay" if start_now else "vào hàng đợi"
        self.notify(f"Đã thêm {len(lines)} video (Văn bản → Video) cho '{proj}' {action_msg}!")
        self.refresh_queue(force=True)

    # ------------------------------------------------------------------
    # Mode 1: Hình Ảnh → Video (Image-to-Video)
    # ------------------------------------------------------------------
    def _refresh_i2v_multi_preview_text(self) -> None:
        if len(self._i2v_first_frames) <= 1:
            return
        pair_mode = str(self.i2v_pair_combo.currentData() or "multi_ref_scene")
        self.i2v_first_preview.clear()
        if pair_mode == "multi_ref_scene":
            used_cnt = min(10, len(self._i2v_first_frames))
            self.i2v_first_preview.setText(
                f"Đã ghim {used_cnt} ảnh tham chiếu\n(Gộp chung vào 1 cảnh)"
            )
        else:
            self.i2v_first_preview.setText(
                f"Đã chọn {len(self._i2v_first_frames)} ảnh\n(Tạo {len(self._i2v_first_frames)} video riêng)"
            )

    def _set_i2v_first_images(self, paths: list[Path]) -> None:
        self._i2v_first_frames = [p for p in paths if p.exists()]
        if not self._i2v_first_frames:
            self._clear_i2v_images()
            return
        first = self._i2v_first_frames[0]
        pix = load_image_pixmap(first, 175, 96)
        if len(self._i2v_first_frames) == 1:
            if pix is not None:
                self.i2v_first_preview.setPixmap(pix)
            else:
                self.i2v_first_preview.setText(first.name)
            self.notify(f"Đã chọn ảnh đầu vào: {first.name}")
        else:
            self._refresh_i2v_multi_preview_text()
            self.notify(f"Đã chọn {len(self._i2v_first_frames)} ảnh tham chiếu!")

    def _pick_i2v_first_image(self) -> None:
        f1, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn Ảnh Khung Đầu Tạo Video",
            "",
            "Tệp Hình Ảnh (*.png *.jpg *.jpeg *.webp)",
        )
        if f1:
            self._set_i2v_first_images([Path(f1)])

    def _pick_i2v_multi_images(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Chọn Nhiều Ảnh Để Tạo Video Hàng Loạt",
            "",
            "Tệp Hình Ảnh (*.png *.jpg *.jpeg *.webp)",
        )
        if files:
            self._set_i2v_first_images([Path(f) for f in files])

    def _pick_i2v_last_image(self) -> None:
        f2, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn Ảnh Khung Cuối (Khóa Đích Chuyển Cảnh)",
            "",
            "Tệp Hình Ảnh (*.png *.jpg *.jpeg *.webp)",
        )
        if f2:
            p = Path(f2)
            self._i2v_last_frame = p
            pix = load_image_pixmap(p, 175, 96)
            if pix is not None:
                self.i2v_last_preview.setPixmap(pix)
            else:
                self.i2v_last_preview.setText(p.name)
            self.notify(f"Đã khóa ảnh khung cuối: {p.name}")

    def _clear_i2v_images(self) -> None:
        self._i2v_first_frames = []
        self._i2v_last_frame = None
        self.i2v_first_preview.clear()
        self.i2v_first_preview.setText("Chưa chọn ảnh gốc\n(Bắt buộc)")
        self.i2v_last_preview.clear()
        self.i2v_last_preview.setText("Ảnh khung cuối\n(Tùy chọn khóa đích)")

    def _enqueue_i2v_jobs(self, *, start_now: bool = False) -> None:
        if not self._i2v_first_frames:
            QMessageBox.warning(
                self,
                "Chưa chọn hình ảnh",
                "Vui lòng bấm 'Chọn Ảnh Đầu' (hoặc kéo thả ảnh vào cửa sổ) trước khi tạo video từ ảnh.",
            )
            return

        proj = self.ag_proj_edit.text().strip() or "Du_An_Video_01"
        primary_id, extra_ids, _, _, _ = self._selected_ingredients()
        cam_cfg = CameraPresetConfig(
            camera_motion=str(self.i2v_motion_combo.currentData() or "auto"),
        )
        voice_id = str(self.voice_combo.currentData() or "vi-VN-HoaiMyNeural")
        sfx_tag = str(self.i2v_sfx_combo.currentData() or "none")
        takes = int(self.takes_spin.value())
        lipsync = self.lipsync_chk.isChecked()

        raw_lines = [ln.strip() for ln in self.i2v_prompt_area.toPlainText().splitlines() if ln.strip()]
        default_motion_prompt = "Chuyển động tự nhiên mượt mà, ánh sáng điện ảnh sắc nét, giữ nguyên chi tiết chủ thể"

        with self.ctx.db.session() as sess:
            last = sess.exec(
                select(Job).where(Job.project_name == proj).order_by(Job.scene_order.desc())  # type: ignore[union-attr]
            ).first()
            base_order = last.scene_order if last else 0

        pair_mode = str(self.i2v_pair_combo.currentData() or "multi_ref_scene")
        auto_norm = self.i2v_norm_chk.isChecked()
        prepared_imgs: list[Path] = list(self._i2v_first_frames)

        last_frame_str = (
            str(self._i2v_last_frame)
            if (self._i2v_last_frame and (len(prepared_imgs) == 1 or pair_mode == "multi_ref_scene"))
            else None
        )

        # Support 3 production modes:
        #   - `multi_ref_scene`: Attach ALL selected images (up to 10 characters/props) into EACH scene!
        #   - `shared_ref`: 1 shared anchor/style image applied across N prompt lines!
        #   - `pair_1to1`: Image 1 -> Line 1, Image 2 -> Line 2...
        if pair_mode == "multi_ref_scene" and len(prepared_imgs) > 1:
            scene_lines = raw_lines if raw_lines else [default_motion_prompt]
            multi_ref_list = [str(p) for p in prepared_imgs[:10]]
            params_str = json.dumps(
                {"normalize_aspect": bool(auto_norm), "extra_ref_paths": multi_ref_list},
                ensure_ascii=False,
            )
            for idx, line in enumerate(scene_lines, start=1):
                if "||" in line:
                    v_prompt, vo_txt = [x.strip() for x in line.split("||", 1)]
                else:
                    v_prompt, vo_txt = line, ""
                if not v_prompt:
                    v_prompt = default_motion_prompt
                v_prompt = self.ctx.skills_hub.apply_quick_skill_and_hook(
                    v_prompt,
                    skill_id=str(self.skill_quick_combo.currentData() or "none"),
                    director_id=str(self.director_quick_combo.currentData() or "none"),
                    hook_id=str(self.hook_quick_combo.currentData() or "none"),
                    is_i2v=True,
                )

                cid = primary_id
                e_ids = list(extra_ids)
                for det in self.ctx.character_vault.find_all_ingredients_in_prompt(v_prompt):
                    if det.id is not None:
                        if cid is None:
                            cid = det.id
                        elif det.id != cid and det.id not in e_ids:
                            e_ids.append(det.id)

                with self.ctx.db.session() as sess:
                    job = Job(
                        project_name=proj,
                        scene_order=base_order + idx,
                        mode="char_ref",
                        prompt=v_prompt,
                        character_id=cid,
                        extra_ingredient_ids_json=json.dumps(e_ids[:10]),
                        first_frame_path=None,
                        last_frame_path=last_frame_str,
                        narration_text=vo_txt or None,
                        voice_id=voice_id,
                        camera_preset_json=cam_cfg.to_json(),
                        sfx_tag=sfx_tag,
                        enable_lipsync=lipsync,
                        takes_count=takes,
                        params_json=params_str,
                        status="queued",
                    )
                    sess.add(job)
                    sess.commit()
            count = len(scene_lines)
        else:
            if pair_mode == "shared_ref" and len(raw_lines) > 1:
                shared_anchor = prepared_imgs[0]
                pairs: list[tuple[Path, str]] = [(shared_anchor, ln) for ln in raw_lines]
            else:
                pairs = []
                for idx, img_path in enumerate(prepared_imgs, start=1):
                    if idx <= len(raw_lines):
                        ln = raw_lines[idx - 1]
                    elif raw_lines:
                        ln = raw_lines[0]
                    else:
                        ln = default_motion_prompt
                    pairs.append((img_path, ln))

            params_str = json.dumps({"normalize_aspect": bool(auto_norm)}, ensure_ascii=False)
            for idx, (img_path, line) in enumerate(pairs, start=1):
                if "||" in line:
                    v_prompt, vo_txt = [x.strip() for x in line.split("||", 1)]
                else:
                    v_prompt, vo_txt = line, ""
                if not v_prompt:
                    v_prompt = default_motion_prompt
                v_prompt = self.ctx.skills_hub.apply_quick_skill_and_hook(
                    v_prompt,
                    skill_id=str(self.skill_quick_combo.currentData() or "none"),
                    director_id=str(self.director_quick_combo.currentData() or "none"),
                    hook_id=str(self.hook_quick_combo.currentData() or "none"),
                    is_i2v=True,
                )

                cid = primary_id
                e_ids = list(extra_ids)
                for det in self.ctx.character_vault.find_all_ingredients_in_prompt(v_prompt):
                    if det.id is not None:
                        if cid is None:
                            cid = det.id
                        elif det.id != cid and det.id not in e_ids:
                            e_ids.append(det.id)

                with self.ctx.db.session() as sess:
                    job = Job(
                        project_name=proj,
                        scene_order=base_order + idx,
                        mode="i2v" if pair_mode in ("pair_1to1", "multi_ref_scene") else "char_ref",
                        prompt=v_prompt,
                        character_id=cid,
                        extra_ingredient_ids_json=json.dumps(e_ids[:10]),
                        first_frame_path=str(img_path),
                        last_frame_path=last_frame_str,
                        narration_text=vo_txt or None,
                        voice_id=voice_id,
                        camera_preset_json=cam_cfg.to_json(),
                        sfx_tag=sfx_tag,
                        enable_lipsync=lipsync,
                        takes_count=takes,
                        params_json=params_str,
                        status="queued",
                    )
                    sess.add(job)
                    sess.commit()
            count = len(pairs)
        self.i2v_prompt_area.clear()
        self._clear_i2v_images()
        self._maybe_start_scheduler(start_now)
        action_msg = "và bắt đầu tạo ngay" if start_now else "vào hàng đợi"
        self.notify(f"Đã thêm {count} video (Hình ảnh → Video) cho '{proj}' {action_msg}!")
        self.refresh_queue(force=True)

    # ------------------------------------------------------------------
    # Mode 2: AI Tự Dựng Phim (AI Storyboard Agent)
    # ------------------------------------------------------------------
    def _run_video_agent(self) -> None:
        proj = self.ag_proj_edit.text().strip() or "Du_An_Video_01"
        tpl_id = str(self.tpl_combo.currentData() or "affiliate_5scene")
        brief = self.brief_edit.toPlainText().strip() or self.tpl_combo.currentText()
        scene_cnt = int(self.ag_scenes_spin.value())
        primary_id, extra_ids, c_tag, p_tag, e_tag = self._selected_ingredients()
        voice_id = str(self.voice_combo.currentData() or "vi-VN-HoaiMyNeural")
        takes = int(self.takes_spin.value())
        lipsync = self.lipsync_chk.isChecked()

        self.notify(f"Trợ lý AI đang dàn dựng {scene_cnt} phân cảnh cho '{proj}'...")

        def _on_planned(scenes) -> None:
            with self.ctx.db.session() as sess:
                last = sess.exec(
                    select(Job).where(Job.project_name == proj).order_by(Job.scene_order.desc())  # type: ignore[union-attr]
                ).first()
                base_ord = last.scene_order if last else 0

                for sc in scenes:
                    job = Job(
                        project_name=proj,
                        scene_order=base_ord + sc.scene_order,
                        mode="chain" if not sc.is_broll else "char_ref",
                        prompt=sc.prompt,
                        character_id=primary_id,
                        extra_ingredient_ids_json=json.dumps(extra_ids),
                        narration_text=sc.narration_text,
                        voice_id=voice_id,
                        camera_preset_json=sc.camera_preset.to_json(),
                        sfx_tag=sc.sfx_tag,
                        is_broll=sc.is_broll,
                        enable_lipsync=(lipsync and not sc.is_broll),
                        takes_count=takes,
                        status="queued",
                    )
                    sess.add(job)
                sess.commit()

            self._maybe_start_scheduler(True)
            self.notify(f"Trợ lý AI đã tạo {len(scenes)} phân cảnh & bắt đầu chạy hàng đợi cho '{proj}'!")
            self.filter_combo.setCurrentText(ALL_PROJECTS_LABEL)
            self.refresh_queue(force=True)

        self.runner.submit(
            self.ctx.director_agent.generate_storyboard_plan(
                brief,
                scene_count=scene_cnt,
                template_id=tpl_id,
                character_tag=c_tag,
                product_tag=p_tag,
                env_tag=e_tag,
                skill_id=str(self.skill_quick_combo.currentData() or "none"),
                director_id=str(self.director_quick_combo.currentData() or "none"),
                hook_id=str(self.hook_quick_combo.currentData() or "none"),
            ),
            on_success=_on_planned,
            on_error=lambda e: QMessageBox.critical(self, "Lỗi Dựng Kịch Bản AI", str(e)),
        )

    def _generate_storyboards(self) -> None:
        proj = self.filter_combo.currentText()
        if proj == ALL_PROJECTS_LABEL:
            proj = self.ag_proj_edit.text().strip()
        if not proj:
            QMessageBox.warning(self, "Chọn dự án", "Hãy chọn hoặc nhập tên dự án cần tạo bộ ảnh phác thảo.")
            return
        self.notify(f"Đang tạo bộ ảnh xem trước & khóa khung hình đầu–cuối cho '{proj}'...")
        self.runner.submit(
            self.ctx.scheduler.generate_project_storyboards(proj, lock_as_keyframes=True),
            on_success=lambda paths: (
                self.refresh_queue(force=True),
                QMessageBox.information(
                    self,
                    "Đã Tạo & Khóa Ảnh Xem Trước",
                    f"Đã sinh {len(paths)} ảnh phác thảo và khóa tự động cặp khung hình đầu–cuối cho '{proj}'!",
                ),
            ),
            on_error=lambda e: QMessageBox.warning(self, "Lỗi Tạo Ảnh Phác Thảo", str(e)),
        )

    # ------------------------------------------------------------------
    # CSV / Excel Batch & Queue Controls
    # ------------------------------------------------------------------
    def _pick_batch_file(self) -> None:
        fpath, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn Tệp Kịch Bản Hàng Loạt (.txt / .csv / .xlsx)",
            "",
            "Tệp Hàng Loạt (*.txt *.csv *.xlsx *.xlsm)",
        )
        if fpath:
            self._import_file_path(Path(fpath))

    def _import_file_path(self, path: Path) -> None:
        try:
            primary_id, extra_ids, _, _, _ = self._selected_ingredients()
            created = import_jobs_from_tabular_bytes(
                path.read_bytes(),
                path.name,
                db=self.ctx.db,
                vault=self.ctx.character_vault,
                default_project_name=self.ag_proj_edit.text().strip() or "Du_An_Video_01",
            )
            if created and primary_id is not None:
                with self.ctx.db.session() as sess:
                    for cj in created:
                        db_j = sess.get(Job, cj.id) if cj.id is not None else None
                        if db_j is not None:
                            merged_ids: list[int] = []
                            if db_j.character_id is not None:
                                merged_ids.append(db_j.character_id)
                            for pick_id in [primary_id, *extra_ids]:
                                if pick_id not in merged_ids:
                                    merged_ids.append(pick_id)
                            merged_ids = merged_ids[:10]
                            db_j.character_id = merged_ids[0]
                            db_j.extra_ingredient_ids_json = json.dumps(merged_ids[1:])
                            if db_j.mode == "t2v":
                                db_j.mode = "char_ref"
                            sess.add(db_j)
                    sess.commit()
            self._maybe_start_scheduler(True)
            self.notify(f"Đã nạp {len(created)} phân cảnh từ {path.name} và bắt đầu tạo video!")
            self.refresh_queue(force=True)
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi Đọc Tệp Bảng Tính", str(exc))

    def _save_sample_csv(self) -> None:
        fpath, _ = QFileDialog.getSaveFileName(
            self,
            "Lưu Tệp CSV Mẫu",
            "kich_ban_mau_muse.csv",
            "Tệp CSV (*.csv)",
        )
        if fpath:
            Path(fpath).write_bytes(SAMPLE_CSV_CONTENT.encode("utf-8-sig"))
            self.notify(f"Đã lưu tệp CSV mẫu tại: {fpath}")

    def _move_scene(self, job_id: int, delta: int) -> None:
        if self.ctx.video_ops.reorder_project_scene(job_id, delta):
            self.refresh_queue(force=True)

    def _retry_failed(self) -> None:
        cnt = 0
        with self.ctx.db.session() as sess:
            rows = sess.exec(
                select(Job).where(Job.status.in_(["failed", "paused"]))  # type: ignore[attr-defined]
            ).all()
            for j in rows:
                j.status = "queued"
                j.remote_task_id = None
                j.assigned_account_id = None
                j.retry_count = 0
                j.error_log = None
                j.updated_at = utc_now()
                sess.add(j)
                cnt += 1
            sess.commit()
        self._maybe_start_scheduler(True)
        self.notify(f"Đã đưa {cnt} phân cảnh lỗi vào chạy lại ngay.")
        self.refresh_queue(force=True)

    def _clear_done(self) -> None:
        with self.ctx.db.session() as sess:
            for j in sess.exec(select(Job).where(Job.status == "done")).all():
                sess.delete(j)
            sess.commit()
        self.refresh_queue(force=True)

    def _requeue_one(self, job_id: int) -> None:
        with self.ctx.db.session() as sess:
            j = sess.get(Job, job_id)
            if j is not None:
                j.status = "queued"
                j.remote_task_id = None
                j.assigned_account_id = None
                j.retry_count = 0
                j.error_log = None
                j.updated_at = utc_now()
                sess.add(j)
                sess.commit()
        self._maybe_start_scheduler(True)
        self.refresh_queue(force=True)

    def _active_project_name(self) -> str:
        flt = self.filter_combo.currentText()
        if flt and flt != ALL_PROJECTS_LABEL:
            return flt
        return self.ag_proj_edit.text().strip()

    def _on_quick_concurrency_changed(self, val: int) -> None:
        new_conc = max(1, min(50, int(val)))
        self.ctx.config.scheduler.max_concurrency = new_conc
        try:
            self.ctx.config.save()
        except Exception:
            pass
        self.ctx.scheduler.notify_new_work()

    def _update_queue_runner_controls(self, visible_jobs: list[Job]) -> None:
        cfg_conc = max(1, int(self.ctx.config.scheduler.max_concurrency))
        if self.conc_quick_spin.value() != cfg_conc:
            self.conc_quick_spin.blockSignals(True)
            self.conc_quick_spin.setValue(cfg_conc)
            self.conc_quick_spin.blockSignals(False)

        st = self.ctx.scheduler.state
        active = st in ("running", "paused_waiting_quota")
        self.q_run_btn.setText("Tạm Dừng" if active else "Chạy Hàng Đợi")
        self.q_run_btn.setIcon(svg_icon("pause" if active else "play", "#FFFFFF", 14))
        self.q_run_btn.setObjectName("BtnWarning" if active else "BtnSuccess")
        self.q_run_btn.style().unpolish(self.q_run_btn)
        self.q_run_btn.style().polish(self.q_run_btn)

        queued_cnt = sum(1 for j in visible_jobs if j.status == "queued")
        running_jobs = [j for j in visible_jobs if j.status in ("uploading", "submitted", "downloading")]
        running_cnt = len(running_jobs)
        distinct_accs = len({j.assigned_account_id for j in running_jobs if j.assigned_account_id is not None})

        if self.ctx.vpn.kill_switch_active and (queued_cnt > 0 or running_cnt > 0):
            reason = self.ctx.scheduler.last_block_reason or "Cầu Dao VPN đang khóa — vui lòng bật VPN để chạy tiếp."
            self.q_state_lbl.setText(f"<b style='color:#FB7185;'>⚠ Tạm giữ hàng đợi (VPN):</b> {reason}")
            self.q_state_banner.setVisible(True)
        elif st == "paused_waiting_quota" and queued_cnt > 0:
            self.q_state_lbl.setText(
                "<b style='color:#FBBF24;'>⏳ Đang chờ hồi hạn mức:</b> "
                "Tất cả tài khoản hiện chạm giới hạn 5h/tuần — phần mềm sẽ tự động chạy tiếp ngay khi có tài khoản hồi."
            )
            self.q_state_banner.setVisible(True)
        elif st in ("stopped", "paused") and queued_cnt > 0:
            self.q_state_lbl.setText(
                f"<b style='color:#FBBF24;'>⏸ Có {queued_cnt} cảnh đang chờ chạy:</b> "
                f"Bấm nút <b style='color:#34D399;'>Chạy Hàng Đợi</b> để chia đều cho tối đa <b>{cfg_conc} tài khoản</b> làm cùng lúc."
            )
            self.q_state_banner.setVisible(True)
        elif running_cnt > 0:
            self.q_state_lbl.setText(
                f"<b style='color:#38BDF8;'>⚡ Đang tạo song song {running_cnt} cảnh trên {distinct_accs} tài khoản riêng biệt</b> "
                f"(tối đa {cfg_conc} acc cùng lúc • còn {queued_cnt} cảnh chờ • ~45–110 giây/đợt)..."
            )
            self.q_state_banner.setVisible(True)
        else:
            self.q_state_banner.setVisible(False)

    def refresh_output_folder_bar(self) -> None:
        target = self.ctx.config.project_output_dir(self._active_project_name())
        self.out_dir_lbl.setText(
            f"<span style='color:#94A3B8;'>Nơi lưu video:</span> "
            f"<b style='color:#34D399;'>{target}</b>"
        )
        self.out_dir_lbl.setToolTip(str(target))

    def _open_active_output_folder(self) -> None:
        target = self.ctx.config.project_output_dir(self._active_project_name())
        if not target.exists():
            target = self.ctx.config.outputs_dir
        reveal_in_explorer(target)

    def _change_output_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Chọn Thư Mục Xuất Video Mặc Định",
            str(self.ctx.config.outputs_dir),
        )
        if not chosen:
            return
        self.ctx.config.app.output_dir = str(Path(chosen).resolve())
        self.ctx.config.ensure_directories()
        self.ctx.config.save()
        self.refresh_output_folder_bar()
        if self.on_output_dir_changed is not None:
            self.on_output_dir_changed()
        self.notify(f"Đã đổi thư mục xuất video sang: {self.ctx.config.outputs_dir}")

    def _jump_to_gallery(self) -> None:
        if self.on_open_gallery_project is not None:
            self.on_open_gallery_project(self._active_project_name())

    def _preview_job_inline(self, video_path: str, title: str) -> None:
        p = Path(video_path)
        if not p.is_file():
            QMessageBox.warning(self, "Không tìm thấy tệp video", f"Tệp chưa tồn tại:\n{p}")
            return
        self.video_dock.play_file(p, title, auto_play=True)

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._row_output_paths):
            vp = self._row_output_paths[row]
            if vp and Path(vp).is_file():
                sc_txt = self.table.item(row, 0).text() if self.table.item(row, 0) else f"Dòng {row+1}"
                self._preview_job_inline(vp, f"{self._active_project_name()} • {sc_txt}")

    def _delete_one(self, job_id: int) -> None:
        with self.ctx.db.session() as sess:
            j = sess.get(Job, job_id)
            if j is not None:
                sess.delete(j)
                sess.commit()
        self.refresh_queue(force=True)

    def refresh_queue(self, force: bool = False) -> None:
        with self.ctx.db.session() as sess:
            jobs = sess.exec(
                select(Job).order_by(Job.project_name.asc(), Job.scene_order.asc(), Job.id.asc())  # type: ignore[union-attr]
            ).all()
            acc_map = {a.id: a.email for a in sess.exec(select(Account)).all() if a.id is not None}
            char_map = {c.id: c.tag for c in sess.exec(select(Character)).all() if c.id is not None}

        projects = [ALL_PROJECTS_LABEL] + sorted({j.project_name for j in jobs})
        cur_filter = self.filter_combo.currentText() or ALL_PROJECTS_LABEL
        if [self.filter_combo.itemText(i) for i in range(self.filter_combo.count())] != projects:
            self.filter_combo.blockSignals(True)
            self.filter_combo.clear()
            self.filter_combo.addItems(projects)
            if cur_filter in projects:
                self.filter_combo.setCurrentText(cur_filter)
            else:
                cur_filter = ALL_PROJECTS_LABEL
            self.filter_combo.blockSignals(False)

        visible = jobs if cur_filter == ALL_PROJECTS_LABEL else [j for j in jobs if j.project_name == cur_filter]
        self.refresh_output_folder_bar()
        self._update_queue_runner_controls(visible)

        done_orders_by_proj: dict[str, set[int]] = {}
        all_orders_by_proj: dict[str, list[int]] = {}
        for jb in jobs:
            all_orders_by_proj.setdefault(jb.project_name, []).append(jb.scene_order)
            if jb.status == "done" and jb.output_path:
                done_orders_by_proj.setdefault(jb.project_name, set()).add(jb.scene_order)

        sig = (
            self.ctx.scheduler.state,
            self.ctx.vpn.kill_switch_active,
            tuple(
                (
                    j.id,
                    j.scene_order,
                    j.mode,
                    j.status,
                    j.assigned_account_id,
                    j.retry_count,
                    j.qa_score,
                    j.first_frame_path,
                    j.storyboard_path,
                    j.output_path,
                    j.error_log,
                    j.prompt,
                    j.narration_text,
                    j.character_id,
                    j.extra_ingredient_ids_json,
                    j.params_json,
                )
                for j in visible
            ),
        )
        if not force and sig == self._last_sig:
            return
        self._last_sig = sig

        self._row_output_paths = [j.output_path or "" for j in visible]
        self.q_title.setText(f"Hàng Đợi Sản Xuất ({len(visible)} cảnh)")
        for r_old in range(self.table.rowCount()):
            for c_old in (4, 5):
                old_w = self.table.cellWidget(r_old, c_old)
                if old_w is not None:
                    old_w.hide()
                    old_w.setParent(None)
                    old_w.deleteLater()
        self.table.setRowCount(0)
        self.table.setRowCount(len(visible))
        for idx, j in enumerate(visible):
            assert j.id is not None
            self.table.setRowHeight(idx, 62)

            sc_item = QTableWidgetItem(f"C{j.scene_order:02d}")
            sc_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(idx, 0, sc_item)

            tags = [JOB_MODE_VI.get(j.mode, j.mode.upper())]
            ref_tags: list[str] = []
            if j.character_id and j.character_id in char_map:
                ref_tags.append(char_map[j.character_id])
            if j.extra_ingredient_ids_json:
                try:
                    for eid in json.loads(j.extra_ingredient_ids_json):
                        etag = char_map.get(int(eid))
                        if etag and etag not in ref_tags:
                            ref_tags.append(etag)
                except Exception:
                    pass
            if ref_tags:
                if len(ref_tags) <= 2:
                    tags.append(", ".join(ref_tags))
                else:
                    tags.append(f"{ref_tags[0]} +{len(ref_tags) - 1}")
            if j.is_broll:
                tags.append("CẢNH PHỤ")
            proj_txt = f"{j.project_name}\n{' • '.join(tags)}"
            proj_item = QTableWidgetItem(proj_txt)
            tip_refs = f"\nTham chiếu đã gắn ({len(ref_tags)}): {', '.join(ref_tags)}" if ref_tags else ""
            proj_item.setToolTip(proj_txt + tip_refs)
            self.table.setItem(idx, 1, proj_item)

            has_file = bool(j.status == "done" and j.output_path and Path(j.output_path).is_file())
            extra_file_cnt = 0
            if j.params_json:
                try:
                    p_obj = json.loads(j.params_json)
                    if isinstance(p_obj, dict) and isinstance(p_obj.get("extra_ref_paths"), list):
                        extra_file_cnt = len(p_obj["extra_ref_paths"])
                except Exception:
                    pass
            if extra_file_cnt > 1:
                img_part = f"[{extra_file_cnt} ảnh đa tham chiếu] "
            elif j.first_frame_path:
                img_part = f"[Ảnh: {Path(j.first_frame_path).name}] "
            else:
                img_part = ""
            vo_part = f"\nThoại: {j.narration_text}" if j.narration_text else ""
            out_part = f"\nĐã lưu: {Path(j.output_path).name}" if (j.output_path and has_file) else ""
            err_part = f"\n[Lỗi: {j.error_log}]" if j.error_log else ""
            full_txt = f"{img_part}{j.prompt}{vo_part}{out_part}{err_part}"
            p_item = QTableWidgetItem(full_txt)
            tip_txt = full_txt + (f"\nĐường dẫn đầy đủ: {j.output_path}" if j.output_path else "")
            p_item.setToolTip(tip_txt)
            self.table.setItem(idx, 2, p_item)

            acc_lbl = acc_map.get(j.assigned_account_id, "Chưa gán") if j.assigned_account_id else "Chưa gán"
            if "@" in acc_lbl:
                acc_lbl = acc_lbl.split("@", 1)[0]
            qa_str = f"{j.takes_count} bản" + (f" • {j.qa_score:.0f}đ" if j.qa_score is not None else "")
            meta_item = QTableWidgetItem(f"{acc_lbl}\n{qa_str}")
            meta_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(idx, 3, meta_item)

            st_wrap = QWidget()
            sl = QHBoxLayout(st_wrap)
            sl.setContentsMargins(4, 4, 4, 4)
            sl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            st_text = JOB_STATUS_VI.get(j.status, j.status.upper())
            st_color = JOB_BADGE_COLORS.get(j.status, "slate")
            if j.status == "queued" and j.mode == "chain" and j.scene_order > 1:
                prev_orders = [o for o in all_orders_by_proj.get(j.project_name, []) if o < j.scene_order]
                if prev_orders:
                    immediate_prev = max(prev_orders)
                    if immediate_prev not in done_orders_by_proj.get(j.project_name, set()):
                        st_text = f"CHỜ C{immediate_prev:02d}"
                        st_color = "indigo"
            sl.addWidget(make_badge(st_text, st_color))
            self.table.setCellWidget(idx, 4, st_wrap)

            act = QWidget()
            al = QHBoxLayout(act)
            al.setContentsMargins(4, 6, 4, 6)
            al.setSpacing(4)

            if has_file and j.output_path:
                btn_play = icon_btn("Xem", "play", variant="success", icon_color="#FFFFFF")
                btn_play.setToolTip(f"Xem trực tiếp video ngay trong phần mềm\n({j.output_path})")
                btn_play.clicked.connect(
                    lambda _c=False, vp=j.output_path, pn=j.project_name, sc=j.scene_order: self._preview_job_inline(
                        vp, f"{pn} • Cảnh {sc:02d}"
                    )
                )
                al.addWidget(btn_play)

                btn_dir = QPushButton()
                btn_dir.setObjectName("BtnTeal")
                btn_dir.setIcon(svg_icon("folder", "#22D3EE", 13))
                btn_dir.setIconSize(QSize(13, 13))
                btn_dir.setFixedWidth(27)
                btn_dir.setToolTip(f"Mở thư mục & trỏ vào tệp:\n{j.output_path}")
                btn_dir.clicked.connect(lambda _c=False, vp=j.output_path: reveal_in_explorer(vp))
                al.addWidget(btn_dir)
            else:
                for ic_n, delta_v, tip in (("up", -1, "Đẩy cảnh lên trên"), ("down", 1, "Đẩy cảnh xuống dưới")):
                    b_mv = QPushButton()
                    b_mv.setObjectName("BtnSecondary")
                    b_mv.setIcon(svg_icon(ic_n, "#CBD5E1", 13))
                    b_mv.setIconSize(QSize(13, 13))
                    b_mv.setFixedWidth(27)
                    b_mv.setToolTip(tip)
                    b_mv.clicked.connect(lambda _c=False, jid=j.id, dv=delta_v: self._move_scene(jid, dv))
                    al.addWidget(b_mv)

            btn_re = QPushButton()
            btn_re.setObjectName("BtnSecondary")
            btn_re.setIcon(svg_icon("refresh", "#22D3EE", 13))
            btn_re.setIconSize(QSize(13, 13))
            btn_re.setFixedWidth(27)
            btn_re.setToolTip("Chạy lại cảnh này")
            btn_re.clicked.connect(lambda _c=False, jid=j.id: self._requeue_one(jid))

            btn_rm = QPushButton()
            btn_rm.setObjectName("BtnDanger")
            btn_rm.setIcon(svg_icon("trash", "#FB7185", 13))
            btn_rm.setIconSize(QSize(13, 13))
            btn_rm.setFixedWidth(27)
            btn_rm.setToolTip("Xóa cảnh này")
            btn_rm.clicked.connect(lambda _c=False, jid=j.id: self._delete_one(jid))

            al.addWidget(btn_re)
            al.addWidget(btn_rm)
            self.table.setCellWidget(idx, 5, act)
