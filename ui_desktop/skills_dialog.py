from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sqlmodel import select

from core.context import StudioContext
from core.database import Job
from engine.camera_presets import CameraPresetConfig
from engine.video_reverse_skill import VideoReverseResult
from engine.video_skills_hub import (
    DIRECTOR_LENS_OVERLAYS,
    POV_PHYSICS_PROFILES,
    VIRAL_HOOK_PATTERNS,
    FpvRouteSpec,
    VideoSkillSpec,
)
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.theme import STUDIO_STYLESHEET, load_image_pixmap, make_badge
from ui_desktop.video_player import reveal_in_explorer
from ui_desktop.widgets import icon_btn


class SkillHubDialog(QDialog):
    """
    5-Tab Interactive AI Video Skills Hub synthesizing top GitHub & forum workflows:
      0. Kho Tuyệt Kỹ & 16 Đạo Diễn (beshuaxian + DirectorSKILL + rediumvex 2s Hooks)
      1. Bác Sĩ Chẩn Đoán & Nâng Cấp Prompt (smixs/visual-skills + Rylaispirit + I2V Subtraction)
      2. Mổ Xẻ Video Viral → Phân Cảnh & Clone (LunarXuan/video-prompt-reverse ZNCC Deconstructor)
      3. Cú Máy Bay FPV & Điểm Dừng 1..N (zhouwei713/fpv-immersive-video-prompting)
      4. Bảng Nhân Vật 3 Góc & Nạp SKILL.md (character-sheet-lite + Custom SKILL.md Importer)
    """

    def __init__(
        self,
        ctx: StudioContext,
        runner: AsyncioEngineRunner,
        *,
        initial_tab: int = 0,
        initial_video_path: Path | None = None,
        default_project_name: str = "Du_An_Video_01",
        selected_ingredients_fn: Callable[[], tuple[int | None, list[int], str, str, str]] | None = None,
        on_apply_prompt: Callable[[str, CameraPresetConfig | None, str, str, str], None] | None = None,
        on_jobs_enqueued: Callable[[str, int], None] | None = None,
        on_custom_skills_changed: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.runner = runner
        self.default_project_name = default_project_name or "Du_An_Video_01"
        self.selected_ingredients_fn = selected_ingredients_fn
        self.on_apply_prompt = on_apply_prompt
        self.on_jobs_enqueued = on_jobs_enqueued
        self.on_custom_skills_changed = on_custom_skills_changed
        self._reverse_result: VideoReverseResult | None = None
        self._reverse_video_path: Path | None = initial_video_path

        self.setWindowTitle("Kho Tuyệt Kỹ Làm Video AI Toàn Mạng — Tổng Hợp GitHub & Diễn Đàn Điện Ảnh")
        self.resize(1180, 780)
        self.setMinimumSize(1020, 680)
        self.setStyleSheet(STUDIO_STYLESHEET)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Header Banner
        hdr = QFrame()
        hdr.setObjectName("Card")
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(16, 11, 16, 11)
        t_col = QVBoxLayout()
        t_col.setSpacing(2)
        title_lbl = QLabel("KHO TUYỆT KỸ VIDEO AI THỰC CHIẾN (GITHUB • SEEDANCE • VEO • KLING • REDDIT)")
        title_lbl.setStyleSheet("color: #F8FAFC; font-size: 15px; font-weight: 800;")
        sub_lbl = QLabel(
            "Tích hợp mã nguồn thật từ visual-skills, DirectorSKILL, ai-shortfilm-prompts, video-prompt-reverse, "
            "fpv-immersive, ViMax & higgsfield-seedance2."
        )
        sub_lbl.setObjectName("MutedText")
        t_col.addWidget(title_lbl)
        t_col.addWidget(sub_lbl)
        hl.addLayout(t_col, 1)
        hl.addWidget(make_badge("CHẠY OFFLINE + ĐA TÀI KHOẢN", "teal"))
        close_btn = QPushButton("Đóng")
        close_btn.setObjectName("BtnSecondary")
        close_btn.clicked.connect(self.close)
        hl.addWidget(close_btn)
        root.addWidget(hdr)

        self.tab_widget = QTabWidget()
        self.tab_widget.addTab(self._build_catalog_tab(), "1. Kho Skill & 16 Đạo Diễn")
        self.tab_widget.addTab(self._build_prompt_doctor_tab(), "2. Bác Sĩ Chẩn Đoán Prompt")
        self.tab_widget.addTab(self._build_reverse_video_tab(), "3. Mổ Xẻ & Clone Video Viral (.MP4)")
        self.tab_widget.addTab(self._build_fpv_route_tab(), "4. Cú Máy FPV & Điểm Dừng 1..N")
        self.tab_widget.addTab(self._build_charsheet_and_import_tab(), "5. Bảng Nhân Vật 3 Góc & Nạp SKILL.md")
        root.addWidget(self.tab_widget, 1)

        if 0 <= initial_tab < self.tab_widget.count():
            self.tab_widget.setCurrentIndex(initial_tab)
        if initial_video_path is not None and initial_video_path.is_file():
            self.rev_path_edit.setText(str(initial_video_path))
            self.tab_widget.setCurrentIndex(2)

    def _current_ingredients(self) -> tuple[int | None, list[int], str, str, str]:
        if self.selected_ingredients_fn is not None:
            return self.selected_ingredients_fn()
        return None, [], "", "", ""

    def _enqueue_prompts_direct(
        self,
        prompts_and_presets: list[tuple[str, CameraPresetConfig | None, str | None, str | None, str]],
        *,
        project_name: str,
    ) -> int:
        proj = project_name.strip() or self.default_project_name
        primary_id, extra_ids, _, _, _ = self._current_ingredients()
        with self.ctx.db.session() as sess:
            last = sess.exec(
                select(Job).where(Job.project_name == proj).order_by(Job.scene_order.desc())  # type: ignore[union-attr]
            ).first()
            base_order = last.scene_order if last else 0

            for idx, (p_txt, cam_cfg, first_fp, last_fp, j_mode) in enumerate(prompts_and_presets, start=1):
                eff_mode = j_mode
                if eff_mode == "t2v" and primary_id is not None:
                    eff_mode = "char_ref"
                job = Job(
                    project_name=proj,
                    scene_order=base_order + idx,
                    mode=eff_mode,
                    prompt=p_txt,
                    character_id=primary_id,
                    extra_ingredient_ids_json=json.dumps(extra_ids[:10]),
                    first_frame_path=first_fp,
                    last_frame_path=last_fp,
                    camera_preset_json=(cam_cfg or CameraPresetConfig()).to_json(),
                    voice_id=self.ctx.config.ai.default_voice,
                    status="queued",
                )
                sess.add(job)
            sess.commit()

        async def _wake_sched() -> None:
            if self.ctx.scheduler.state != "running":
                self.ctx.scheduler.start()
            self.ctx.scheduler.notify_new_work()

        if self.runner.loop is not None and self.runner.loop.is_running():
            self.runner.submit(_wake_sched())
        else:
            self.ctx.scheduler.notify_new_work()

        if self.on_jobs_enqueued is not None:
            self.on_jobs_enqueued(proj, len(prompts_and_presets))
        return len(prompts_and_presets)

    # ==================================================================
    # Tab 0: Kho Tuyệt Kỹ & 16 Đạo Diễn
    # ==================================================================
    def _build_catalog_tab(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(12)

        # Left list of skills
        left = QFrame()
        left.setObjectName("Card")
        left.setFixedWidth(410)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 12, 12, 12)
        ll.setSpacing(8)

        flt_row = QHBoxLayout()
        self.cat_filter_combo = QComboBox()
        self.cat_filter_combo.addItem("Tất cả nhóm kỹ năng", "ALL")
        for cat in (
            "Thương mại & Bán hàng",
            "Phim ngắn & Kể chuyện",
            "Hành động & Tốc độ",
            "Hoạt hình & Nghệ thuật",
            "Kênh Xây Kênh & Viral",
            "Skill Cộng Đồng (SKILL.md)",
        ):
            self.cat_filter_combo.addItem(cat, cat)
        self.cat_filter_combo.currentIndexChanged.connect(lambda _i: self._reload_skill_catalog_list())

        self.skill_search_edit = QLineEdit()
        self.skill_search_edit.setPlaceholderText("Tìm skill (VD: TikTok, Pixar, Cổ trang, FPV...)")
        self.skill_search_edit.textChanged.connect(lambda _t: self._reload_skill_catalog_list())
        flt_row.addWidget(self.cat_filter_combo, 1)
        ll.addLayout(flt_row)
        ll.addWidget(self.skill_search_edit)

        self.skill_list = QListWidget()
        self.skill_list.currentRowChanged.connect(self._on_catalog_skill_selected)
        ll.addWidget(self.skill_list, 1)
        lay.addWidget(left)

        # Right preview & compiler
        right = QFrame()
        right.setObjectName("Card")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(14, 14, 14, 14)
        rl.setSpacing(9)

        self.cat_skill_title = QLabel("Chọn một tuyệt kỹ bên trái")
        self.cat_skill_title.setStyleSheet("color: #F8FAFC; font-size: 15px; font-weight: 800;")
        self.cat_skill_title.setWordWrap(True)
        self.cat_skill_meta = QLabel("")
        self.cat_skill_meta.setTextFormat(Qt.TextFormat.RichText)
        self.cat_skill_meta.setWordWrap(True)
        rl.addWidget(self.cat_skill_title)
        rl.addWidget(self.cat_skill_meta)

        combo_grid = QGridLayout()
        combo_grid.setHorizontalSpacing(8)
        combo_grid.setVerticalSpacing(4)
        ld = QLabel("PHONG CÁCH ĐẠO DIỄN (DirectorSKILL)")
        ld.setObjectName("FieldLabel")
        lh = QLabel("MỒI CÂU VIRAL 2 GIÂY ĐẦU (Scroll-Stopper)")
        lh.setObjectName("FieldLabel")

        self.cat_dir_combo = QComboBox()
        for d in DIRECTOR_LENS_OVERLAYS.values():
            self.cat_dir_combo.addItem(d.name_vi, d.director_id)
        self.cat_dir_combo.currentIndexChanged.connect(lambda _i: self._update_catalog_preview())

        self.cat_hook_combo = QComboBox()
        for hk in VIRAL_HOOK_PATTERNS.values():
            self.cat_hook_combo.addItem(hk.title_vi, hk.hook_id)
        self.cat_hook_combo.currentIndexChanged.connect(lambda _i: self._update_catalog_preview())

        combo_grid.addWidget(ld, 0, 0)
        combo_grid.addWidget(lh, 0, 1)
        combo_grid.addWidget(self.cat_dir_combo, 1, 0)
        combo_grid.addWidget(self.cat_hook_combo, 1, 1)
        rl.addLayout(combo_grid)

        li = QLabel("NHẬP Ý TƯỞNG / CHỦ THỂ CỦA BẠN (HỖ TRỢ TIẾNG VIỆT & MÃ @NHÂN_VẬT)")
        li.setObjectName("FieldLabel")
        self.cat_idea_edit = QLineEdit("Cô gái cầm lọ serum bước ra ban công nắng sớm sang trọng")
        self.cat_idea_edit.textChanged.connect(lambda _t: self._update_catalog_preview())
        rl.addWidget(li)
        rl.addWidget(self.cat_idea_edit)

        lp = QLabel("BẢN PROMPT ĐIỆN ẢNH ĐÃ ĐÓNG GÓI CHUẨN 5 TẦNG (SẴN SÀNG TẠO VIDEO)")
        lp.setObjectName("FieldLabel")
        self.cat_preview_area = QPlainTextEdit()
        rl.addWidget(lp)
        rl.addWidget(self.cat_preview_area, 1)

        act = QHBoxLayout()
        btn_apply = icon_btn("Áp Dụng Sang Xưởng Tạo Video", "wand", variant="primary")
        btn_apply.setMinimumHeight(38)
        btn_apply.clicked.connect(self._apply_catalog_to_studio)
        btn_run_now = icon_btn("Đẩy Hàng Đợi & Tạo Video Ngay", "play", variant="success", icon_color="#FFFFFF")
        btn_run_now.setMinimumHeight(38)
        btn_run_now.clicked.connect(self._enqueue_catalog_now)
        act.addWidget(btn_apply, 1)
        act.addWidget(btn_run_now, 1)
        rl.addLayout(act)

        lay.addWidget(right, 1)
        self._filtered_skills: list[VideoSkillSpec] = []
        self._reload_skill_catalog_list()
        return page

    def _reload_skill_catalog_list(self) -> None:
        cat_flt = str(self.cat_filter_combo.currentData() or "ALL")
        kw = self.skill_search_edit.text().strip().lower()
        all_sk = self.ctx.skills_hub.list_all_skills()
        self._filtered_skills = [
            s
            for s in all_sk
            if (cat_flt == "ALL" or s.category_vi == cat_flt)
            and (not kw or kw in s.title_vi.lower() or kw in s.summary_vi.lower() or kw in s.source_repo.lower())
        ]
        self.skill_list.clear()
        for sk in self._filtered_skills:
            item = QListWidgetItem(f"{sk.title_vi}\n   ↳ {sk.category_vi} • {sk.source_repo}")
            self.skill_list.addItem(item)
        if self._filtered_skills:
            self.skill_list.setCurrentRow(0)

    def _on_catalog_skill_selected(self, row: int) -> None:
        if row < 0 or row >= len(self._filtered_skills):
            return
        sk = self._filtered_skills[row]
        self.cat_skill_title.setText(sk.title_vi)
        self.cat_skill_meta.setText(
            f"<span style='color:#38BDF8;'><b>Nguồn mã nguồn:</b> {sk.source_repo}</span><br>"
            f"<span style='color:#CBD5E1;'>{sk.summary_vi}</span>"
        )
        d_idx = self.cat_dir_combo.findData(sk.default_director_id)
        if d_idx >= 0:
            self.cat_dir_combo.blockSignals(True)
            self.cat_dir_combo.setCurrentIndex(d_idx)
            self.cat_dir_combo.blockSignals(False)
        h_idx = self.cat_hook_combo.findData(sk.default_hook_id)
        if h_idx >= 0:
            self.cat_hook_combo.blockSignals(True)
            self.cat_hook_combo.setCurrentIndex(h_idx)
            self.cat_hook_combo.blockSignals(False)
        self._update_catalog_preview()

    def _selected_catalog_skill(self) -> VideoSkillSpec | None:
        row = self.skill_list.currentRow()
        if 0 <= row < len(self._filtered_skills):
            return self._filtered_skills[row]
        return None

    def _update_catalog_preview(self) -> None:
        sk = self._selected_catalog_skill()
        skill_id = sk.skill_id if sk else "none"
        dir_id = str(self.cat_dir_combo.currentData() or "none")
        hook_id = str(self.cat_hook_combo.currentData() or "none")
        _, _, c_tags, p_tags, e_tags = self._current_ingredients()
        tag_prefix = " ".join(t for t in (c_tags, p_tags, e_tags) if t).strip()
        idea = self.cat_idea_edit.text().strip()
        full_idea = f"{tag_prefix} {idea}".strip() if tag_prefix and tag_prefix not in idea else idea

        rep = self.ctx.skills_hub.audit_and_upgrade_prompt(
            full_idea,
            mode="t2v",
            skill_id=skill_id,
            director_id=dir_id,
            hook_id=hook_id,
        )
        self.cat_preview_area.setPlainText(rep.upgraded_prompt)

    def _apply_catalog_to_studio(self) -> None:
        sk = self._selected_catalog_skill()
        prompt_txt = self.cat_preview_area.toPlainText().strip()
        if self.on_apply_prompt is not None and prompt_txt:
            self.on_apply_prompt(
                prompt_txt,
                sk.preset if sk else None,
                sk.skill_id if sk else "none",
                str(self.cat_dir_combo.currentData() or "none"),
                str(self.cat_hook_combo.currentData() or "none"),
            )
            self.accept()

    def _enqueue_catalog_now(self) -> None:
        sk = self._selected_catalog_skill()
        prompt_txt = self.cat_preview_area.toPlainText().strip()
        if not prompt_txt:
            return
        cnt = self._enqueue_prompts_direct(
            [(prompt_txt, sk.preset if sk else None, None, None, "t2v")],
            project_name=self.default_project_name,
        )
        QMessageBox.information(
            self,
            "Đã Đẩy Vào Hàng Đợi Đa Tài Khoản",
            f"Đã thêm {cnt} cảnh áp dụng tuyệt kỹ vào dự án '{self.default_project_name}' và bắt đầu tạo video!",
        )

    # ==================================================================
    # Tab 1: Bác Sĩ Chẩn Đoán & Nâng Cấp Prompt
    # ==================================================================
    def _build_prompt_doctor_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        top = QFrame()
        top.setObjectName("Card")
        tl = QVBoxLayout(top)
        tl.setContentsMargins(14, 12, 14, 12)
        tl.setSpacing(8)

        opt = QHBoxLayout()
        self.doc_mode_combo = QComboBox()
        self.doc_mode_combo.addItem("Kiểu kiểm định: Văn Bản → Video (T2V)", "t2v")
        self.doc_mode_combo.addItem("Kiểu kiểm định: Hình Ảnh → Video (Áp dụng I2V Subtraction)", "i2v")
        self.doc_skill_combo = QComboBox()
        self.doc_skill_combo.addItem("Skill bổ trợ: Tự động", "none")
        for sk in self.ctx.skills_hub.list_all_skills():
            self.doc_skill_combo.addItem(sk.title_vi, sk.skill_id)
        self.doc_hook_combo = QComboBox()
        for hk in VIRAL_HOOK_PATTERNS.values():
            self.doc_hook_combo.addItem(hk.title_vi, hk.hook_id)
        opt.addWidget(self.doc_mode_combo, 1)
        opt.addWidget(self.doc_skill_combo, 1)
        opt.addWidget(self.doc_hook_combo, 1)
        tl.addLayout(opt)

        l_in = QLabel("DÁN PROMPT THÔ CẦN CHẨN ĐOÁN (TIẾNG VIỆT HOẶC TIẾNG ANH)")
        l_in.setObjectName("FieldLabel")
        self.doc_input_area = QPlainTextEdit(
            "Cô gái mặc áo dài đỏ tóc đen dài buồn khóc đi dưới mưa bão nắng chiều hoàng hôn, camera dolly in và xoay orbit 360 rồi bay crane up"
        )
        self.doc_input_area.setMaximumHeight(96)
        tl.addWidget(l_in)
        tl.addWidget(self.doc_input_area)

        btn_audit = icon_btn("Chẩn Đoán Lỗi AI && Nâng Cấp Prompt Chuẩn Điện Ảnh", "sparkles", variant="primary")
        btn_audit.setMinimumHeight(36)
        btn_audit.clicked.connect(self._run_prompt_doctor)
        tl.addWidget(btn_audit)
        lay.addWidget(top)

        bot = QHBoxLayout()
        diag_card = QFrame()
        diag_card.setObjectName("Card")
        dl = QVBoxLayout(diag_card)
        dl.setContentsMargins(14, 12, 14, 12)
        self.doc_score_lbl = QLabel("Điểm chất lượng: Chưa kiểm định")
        self.doc_score_lbl.setStyleSheet("color: #34D399; font-size: 14px; font-weight: 800;")
        self.doc_diag_area = QPlainTextEdit()
        self.doc_diag_area.setReadOnly(True)
        dl.addWidget(self.doc_score_lbl)
        dl.addWidget(self.doc_diag_area, 1)

        out_card = QFrame()
        out_card.setObjectName("Card")
        ol = QVBoxLayout(out_card)
        ol.setContentsMargins(14, 12, 14, 12)
        lo = QLabel("PROMPT ĐÃ CHỮA LỖI & NÂNG CẤP (SẴN SÀNG CHẠY)")
        lo.setObjectName("FieldLabel")
        self.doc_output_area = QPlainTextEdit()
        ol.addWidget(lo)
        ol.addWidget(self.doc_output_area, 1)

        d_act = QHBoxLayout()
        b_use = icon_btn("Đưa Sang Xưởng Tạo Video", "wand", variant="teal", icon_color="#22D3EE")
        b_use.clicked.connect(self._apply_doctor_to_studio)
        b_go = icon_btn("Tạo Video Ngay", "play", variant="success", icon_color="#FFFFFF")
        b_go.clicked.connect(self._enqueue_doctor_now)
        d_act.addWidget(b_use, 1)
        d_act.addWidget(b_go, 1)
        ol.addLayout(d_act)

        bot.addWidget(diag_card, 1)
        bot.addWidget(out_card, 1)
        lay.addLayout(bot, 1)
        self._run_prompt_doctor()
        return page

    def _run_prompt_doctor(self) -> None:
        rep = self.ctx.skills_hub.audit_and_upgrade_prompt(
            self.doc_input_area.toPlainText(),
            mode=str(self.doc_mode_combo.currentData() or "t2v"),
            skill_id=str(self.doc_skill_combo.currentData() or "none"),
            hook_id=str(self.doc_hook_combo.currentData() or "none"),
        )
        self.doc_score_lbl.setText(
            f"Điểm Prompt: {rep.score_before}/100  ➔  Sau nâng cấp: {rep.score_after}/100"
        )
        lines = ["⚠ PHÁT HIỆN RỦI RO LÀM HỎNG VIDEO AI:"]
        for it in rep.issues_vi:
            lines.append(f"  • {it}")
        lines.append("\n✅ CÁC PHẪU THUẬT ĐÃ ÁP DỤNG:")
        for fx in rep.applied_fixes_vi:
            lines.append(f"  • {fx}")
        lines.append(f"\n🎯 {rep.retention_audit_vi}\n")
        lines.extend(rep.stage_breakdown_vi)
        self.doc_diag_area.setPlainText("\n".join(lines))
        self.doc_output_area.setPlainText(rep.upgraded_prompt)

    def _apply_doctor_to_studio(self) -> None:
        txt = self.doc_output_area.toPlainText().strip()
        if txt and self.on_apply_prompt is not None:
            self.on_apply_prompt(txt, None, "none", "none", "none")
            self.accept()

    def _enqueue_doctor_now(self) -> None:
        txt = self.doc_output_area.toPlainText().strip()
        if not txt:
            return
        self._enqueue_prompts_direct([(txt, None, None, None, "t2v")], project_name=self.default_project_name)
        QMessageBox.information(self, "Đã Đẩy Hàng Đợi", "Đã thêm prompt nâng cấp vào hàng đợi và bắt đầu chạy!")

    # ==================================================================
    # Tab 2: Mổ Xẻ Video Viral (.MP4) -> Phân Cảnh & Clone
    # ==================================================================
    def _build_reverse_video_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        ctrl = QFrame()
        ctrl.setObjectName("Card")
        cl = QVBoxLayout(ctrl)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(8)

        r1 = QHBoxLayout()
        self.rev_path_edit = QLineEdit()
        self.rev_path_edit.setPlaceholderText("Chọn tệp video TikTok / Reels / Shorts mẫu (.mp4, .mov, .mkv, .webm)...")
        btn_pick_v = icon_btn("Chọn Video Mẫu", "folder", variant="primary")
        btn_pick_v.clicked.connect(self._pick_reverse_video)
        self.rev_subj_edit = QLineEdit()
        self.rev_subj_edit.setPlaceholderText("Chủ thể thay thế (VD: @chubandau cầm #sanpham trong $boicanh — bỏ trống nếu giữ chung)")
        self.btn_run_rev = icon_btn("Mổ Xẻ Cắt Cảnh && Bóc Tách Prompt", "sparkles", variant="success", icon_color="#FFFFFF")
        self.btn_run_rev.clicked.connect(self._start_reverse_analysis)
        r1.addWidget(self.rev_path_edit, 2)
        r1.addWidget(btn_pick_v)
        r1.addWidget(self.rev_subj_edit, 2)
        r1.addWidget(self.btn_run_rev)
        cl.addLayout(r1)

        self.rev_summary_lbl = QLabel(
            "Thuật toán ZNCC (LunarXuan/video-prompt-reverse): Tự động tách từng cú cắt máy, lọc nhiễu chớp sáng Flash, "
            "đo hướng chuyển động camera, ánh sáng, trích xuất khung hình đầu–cuối nét nhất và vẽ bảng Storyboard Contact Sheet."
        )
        self.rev_summary_lbl.setObjectName("MutedText")
        self.rev_summary_lbl.setWordWrap(True)
        cl.addWidget(self.rev_summary_lbl)
        lay.addWidget(ctrl)

        mid = QHBoxLayout()
        sheet_card = QFrame()
        sheet_card.setObjectName("Card")
        sheet_card.setFixedWidth(360)
        sl = QVBoxLayout(sheet_card)
        sl.setContentsMargins(10, 10, 10, 10)
        sl.addWidget(QLabel("BẢNG STORYBOARD CONTACT SHEET"))
        self.rev_sheet_lbl = QLabel("Chưa phân tích video")
        self.rev_sheet_lbl.setFixedHeight(260)
        self.rev_sheet_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.rev_sheet_lbl.setStyleSheet("background-color:#090D16; border:1px dashed #293548; border-radius:8px; color:#64748B;")
        sl.addWidget(self.rev_sheet_lbl, 1)
        self.btn_open_sheet = icon_btn("Mở Thư Mục Ảnh Khung Hình Đã Tách", "folder", variant="teal", icon_color="#22D3EE")
        self.btn_open_sheet.setEnabled(False)
        self.btn_open_sheet.clicked.connect(self._open_reverse_folder)
        sl.addWidget(self.btn_open_sheet)
        mid.addWidget(sheet_card)

        tbl_card = QFrame()
        tbl_card.setObjectName("Card")
        tbl_lay = QVBoxLayout(tbl_card)
        tbl_lay.setContentsMargins(12, 10, 12, 10)
        self.rev_table = QTableWidget(0, 4)
        self.rev_table.setHorizontalHeaderLabels(["Cảnh", "Mốc Giây", "Góc Máy & Ánh Sáng Đo Được", "Prompt Điện Ảnh Tái Tạo"])
        self.rev_table.verticalHeader().setVisible(False)
        self.rev_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        th = self.rev_table.horizontalHeader()
        th.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.rev_table.setColumnWidth(0, 56)
        th.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.rev_table.setColumnWidth(1, 105)
        th.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.rev_table.setColumnWidth(2, 185)
        th.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        tbl_lay.addWidget(self.rev_table, 1)

        clone_row = QHBoxLayout()
        self.btn_clone_t2v = icon_btn(
            "Clone Nhịp Quay Bằng @Nhân Vật Của Tôi (Đẩy Hàng Đợi)",
            "play",
            variant="success",
            icon_color="#FFFFFF",
        )
        self.btn_clone_t2v.setEnabled(False)
        self.btn_clone_t2v.clicked.connect(lambda: self._clone_reverse_shots(use_keyframes=False))

        self.btn_clone_i2v = icon_btn(
            "Clone Kèm Khung Hình Đầu–Cuối Vừa Tách (I2V)",
            "camera",
            variant="primary",
        )
        self.btn_clone_i2v.setEnabled(False)
        self.btn_clone_i2v.clicked.connect(lambda: self._clone_reverse_shots(use_keyframes=True))
        clone_row.addWidget(self.btn_clone_t2v, 1)
        clone_row.addWidget(self.btn_clone_i2v, 1)
        tbl_lay.addLayout(clone_row)
        mid.addWidget(tbl_card, 1)

        lay.addLayout(mid, 1)
        return page

    def _pick_reverse_video(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn Video Mẫu Cần Mổ Xẻ Phân Cảnh",
            "",
            "Tệp Video (*.mp4 *.mov *.mkv *.webm *.avi)",
        )
        if fp:
            self.rev_path_edit.setText(fp)

    def _start_reverse_analysis(self) -> None:
        raw_p = self.rev_path_edit.text().strip()
        if not raw_p or not Path(raw_p).is_file():
            QMessageBox.warning(self, "Chưa chọn video", "Vui lòng chọn một tệp video mẫu (.mp4 / .mov) hợp lệ.")
            return
        vp = Path(raw_p)
        _, _, c_tags, p_tags, e_tags = self._current_ingredients()
        default_subj = " ".join(t for t in (c_tags, p_tags, e_tags) if t).strip()
        subj = self.rev_subj_edit.text().strip() or default_subj
        out_dir = self.ctx.config.project_output_dir(self.default_project_name) / f"reverse_{vp.stem[:24]}"

        self.btn_run_rev.setEnabled(False)
        self.btn_run_rev.setText("Đang Mổ Xẻ Khung Hình...")
        self.rev_summary_lbl.setText(f"Đang quét ZNCC & tách phân cảnh từ '{vp.name}'...")

        def _on_ok(res: VideoReverseResult) -> None:
            self.btn_run_rev.setEnabled(True)
            self.btn_run_rev.setText("Mổ Xẻ Cắt Cảnh && Bóc Tách Prompt")
            self._populate_reverse_result(res)

        def _on_err(err: BaseException) -> None:
            self.btn_run_rev.setEnabled(True)
            self.btn_run_rev.setText("Mổ Xẻ Cắt Cảnh && Bóc Tách Prompt")
            QMessageBox.critical(self, "Lỗi Phân Tích Video", str(err))

        self.runner.submit(
            self.ctx.video_reverse.analyze_video(vp, out_dir, subject_override=subj),
            on_success=_on_ok,
            on_error=_on_err,
        )

    def _populate_reverse_result(self, res: VideoReverseResult) -> None:
        self._reverse_result = res
        self.rev_summary_lbl.setText(
            f"Đã bóc tách thành công {len(res.shots)} phân cảnh từ '{res.source_video.name}' "
            f"({res.width}x{res.height} • {res.aspect_ratio} • {res.fps}fps • tổng {res.duration_sec}s)."
        )
        pix = load_image_pixmap(res.contact_sheet_path, 336, 250)
        if pix is not None:
            self.rev_sheet_lbl.setPixmap(pix)
        self.btn_open_sheet.setEnabled(True)
        self.btn_clone_t2v.setEnabled(bool(res.shots))
        self.btn_clone_i2v.setEnabled(bool(res.shots))

        self.rev_table.setRowCount(len(res.shots))
        for idx, sh in enumerate(res.shots):
            self.rev_table.setRowHeight(idx, 56)
            self.rev_table.setItem(idx, 0, QTableWidgetItem(f"C{sh.shot_order:02d}"))
            self.rev_table.setItem(idx, 1, QTableWidgetItem(f"{sh.start_sec:.1f}s – {sh.end_sec:.1f}s\n({sh.duration_sec:.1f}s)"))
            self.rev_table.setItem(idx, 2, QTableWidgetItem(f"{sh.shot_size}\n{sh.camera_motion} • {sh.lighting}"))
            self.rev_table.setItem(idx, 3, QTableWidgetItem(sh.synthesized_prompt))

    def _open_reverse_folder(self) -> None:
        if self._reverse_result is not None:
            reveal_in_explorer(self._reverse_result.contact_sheet_path)

    def _clone_reverse_shots(self, *, use_keyframes: bool) -> None:
        if not self._reverse_result or not self._reverse_result.shots:
            return
        rows: list[tuple[str, CameraPresetConfig | None, str | None, str | None, str]] = []
        for sh in self._reverse_result.shots:
            if use_keyframes:
                rows.append(
                    (
                        sh.synthesized_prompt,
                        sh.camera_preset,
                        str(sh.first_frame_path),
                        str(sh.last_frame_path),
                        "i2v",
                    )
                )
            else:
                rows.append((sh.synthesized_prompt, sh.camera_preset, None, None, "t2v"))
        cnt = self._enqueue_prompts_direct(rows, project_name=self.default_project_name)
        QMessageBox.information(
            self,
            "Đã Đẩy Toàn Bộ Phân Cảnh Clone Vào Hàng Đợi",
            f"Đã nạp {cnt} phân cảnh bóc tách từ video mẫu vào dự án '{self.default_project_name}' và tự động chia đa tài khoản chạy song song!",
        )

    # ==================================================================
    # Tab 3: Cú Máy Bay FPV & Điểm Dừng 1..N
    # ==================================================================
    def _build_fpv_route_tab(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(12)

        left = QFrame()
        left.setObjectName("Card")
        left.setFixedWidth(450)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(14, 12, 14, 12)
        ll.setSpacing(8)

        ll.addWidget(QLabel("GÓC NHÌN VẬT LÝ FPV (POV IDENTITY)"))
        self.fpv_pov_combo = QComboBox()
        for pid, (plbl, _pdesc) in POV_PHYSICS_PROFILES.items():
            self.fpv_pov_combo.addItem(plbl, pid)
        self.fpv_pov_combo.currentIndexChanged.connect(lambda _i: self._refresh_fpv_preview())
        ll.addWidget(self.fpv_pov_combo)

        ll.addWidget(QLabel("CHẾ ĐỘ DẪN ĐƯỜNG CAMERA"))
        self.fpv_mode_combo = QComboBox()
        self.fpv_mode_combo.addItem("Điểm dừng nhân vật đánh số 1 → N (Nội thất / Tương tác gần)", "numbered_stops")
        self.fpv_mode_combo.addItem("Đường bay bản đồ Red-Line (Đại cảnh / Thế giới mở)", "red_line_map")
        self.fpv_mode_combo.currentIndexChanged.connect(lambda _i: self._refresh_fpv_preview())
        ll.addWidget(self.fpv_mode_combo)

        r_dur = QHBoxLayout()
        self.fpv_start_edit = QLineEdit("Cổng gỗ ngập ánh nắng sớm và sương mỏng")
        self.fpv_start_edit.textChanged.connect(lambda _t: self._refresh_fpv_preview())
        self.fpv_dur_spin = QSpinBox()
        self.fpv_dur_spin.setRange(5, 15)
        self.fpv_dur_spin.setValue(10)
        self.fpv_dur_spin.setSuffix(" giây")
        self.fpv_dur_spin.valueChanged.connect(lambda _v: self._refresh_fpv_preview())
        r_dur.addWidget(self.fpv_start_edit, 3)
        r_dur.addWidget(self.fpv_dur_spin, 1)
        ll.addWidget(QLabel("ĐIỂM XUẤT PHÁT & THỜI LƯỢNG"))
        ll.addLayout(r_dur)

        ll.addWidget(QLabel("DANH SÁCH ĐIỂM DỪNG THEO THỨ TỰ (MỖI DÒNG = 1 ĐIỂM DỪNG)"))
        self.fpv_stops_area = QPlainTextEdit(
            "Quầy pha chế nơi nhân vật 1 mỉm cười rót cà phê khói bốc thơm\n"
            "Bàn gỗ cạnh cửa sổ nơi nhân vật 2 đang mở cuốn sách cổ\n"
            "Ban công ngập nắng nhìn ra toàn cảnh thung lũng mây hùng vĩ"
        )
        self.fpv_stops_area.textChanged.connect(self._refresh_fpv_preview)
        ll.addWidget(self.fpv_stops_area, 1)
        lay.addWidget(left)

        right = QFrame()
        right.setObjectName("Card")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(14, 12, 14, 12)
        rl.addWidget(QLabel("PROMPT CÚ MÁY LIỀN MẠCH FPV ONE-TAKE (TỰ ĐỘNG XÓA SỐ/VẠCH ĐỎ TRÊN VIDEO)"))
        self.fpv_output_area = QPlainTextEdit()
        rl.addWidget(self.fpv_output_area, 1)

        f_act = QHBoxLayout()
        b_fpv_apply = icon_btn("Đưa Sang Xưởng Tạo Video", "wand", variant="primary")
        b_fpv_apply.clicked.connect(
            lambda: (
                self.on_apply_prompt(
                    self.fpv_output_area.toPlainText().strip(),
                    CameraPresetConfig("wide", "fpv_drone", "ultrawide_16mm", "golden_hour"),
                    "none",
                    "none",
                    "none",
                ),
                self.accept(),
            )
            if self.on_apply_prompt
            else None
        )
        b_fpv_run = icon_btn("Tạo Video FPV Ngay", "play", variant="success", icon_color="#FFFFFF")
        b_fpv_run.clicked.connect(self._enqueue_fpv_now)
        f_act.addWidget(b_fpv_apply, 1)
        f_act.addWidget(b_fpv_run, 1)
        rl.addLayout(f_act)
        lay.addWidget(right, 1)

        self._refresh_fpv_preview()
        return page

    def _refresh_fpv_preview(self) -> None:
        stops = [ln.strip() for ln in self.fpv_stops_area.toPlainText().splitlines() if ln.strip()]
        spec = FpvRouteSpec(
            pov_id=str(self.fpv_pov_combo.currentData() or "fpv_drone"),
            route_mode=str(self.fpv_mode_combo.currentData() or "numbered_stops"),
            start_point=self.fpv_start_edit.text().strip() or "entrance",
            stops=stops,
            duration_sec=int(self.fpv_dur_spin.value()),
            aspect_mode=self.ctx.config.video.aspect_mode,
        )
        self.fpv_output_area.setPlainText(self.ctx.skills_hub.compile_fpv_route_prompt(spec))

    def _enqueue_fpv_now(self) -> None:
        txt = self.fpv_output_area.toPlainText().strip()
        if not txt:
            return
        preset = CameraPresetConfig("wide", "fpv_drone", "ultrawide_16mm", "golden_hour")
        self._enqueue_prompts_direct([(txt, preset, None, None, "t2v")], project_name=self.default_project_name)
        QMessageBox.information(self, "Đã Đẩy Cú Máy FPV", "Đã đưa cú máy FPV One-Take vào hàng đợi sản xuất!")

    # ==================================================================
    # Tab 4: Bảng Nhân Vật 3 Góc & Nạp Tệp SKILL.md Cộng Đồng
    # ==================================================================
    def _build_charsheet_and_import_tab(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(12)

        # Left: Character Turnaround Sheet Builder
        cs_card = QFrame()
        cs_card.setObjectName("Card")
        cl = QVBoxLayout(cs_card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(8)

        cl.addWidget(QLabel("TẠO PROMPT BẢNG THIẾT KẾ NHÂN VẬT 3 GÓC (CHARACTER SHEET)"))
        self.cs_name_edit = QLineEdit("Linh — Nữ Thám Tử Cyberpunk")
        self.cs_style_combo = QComboBox()
        self.cs_style_combo.addItem("Người thật điện ảnh (85mm Casting Sheet)", "cinematic_real")
        self.cs_style_combo.addItem("Hoạt hình 3D Pixar / Disney", "pixar_3d")
        self.cs_style_combo.addItem("Anime Nhật Bản 2D Cel-Shaded", "anime_2d")
        self.cs_style_combo.addItem("Cổ trang / Kiếm hiệp Phương Đông", "oriental_wuxia")
        self.cs_desc_area = QPlainTextEdit(
            "22-year-old Vietnamese woman, bob haircut with silver streak, wearing matte black leather trench coat over emerald silk shirt, leather boots"
        )
        self.cs_desc_area.setMaximumHeight(82)
        self.cs_out_area = QPlainTextEdit()

        self.cs_name_edit.textChanged.connect(lambda _t: self._refresh_charsheet_prompt())
        self.cs_style_combo.currentIndexChanged.connect(lambda _i: self._refresh_charsheet_prompt())
        self.cs_desc_area.textChanged.connect(self._refresh_charsheet_prompt)

        cl.addWidget(self.cs_name_edit)
        cl.addWidget(self.cs_style_combo)
        cl.addWidget(QLabel("MÔ TẢ NGOẠI HÌNH & TRANG PHỤC CỐ ĐỊNH"))
        cl.addWidget(self.cs_desc_area)
        cl.addWidget(QLabel("PROMPT BẢNG NHÂN VẬT CHUẨN ĐỂ TẠO ẢNH GỐC KHÓA MẶT"))
        cl.addWidget(self.cs_out_area, 1)

        btn_cs_use = icon_btn("Đưa Sang Xưởng Tạo Video", "wand", variant="teal", icon_color="#22D3EE")
        btn_cs_use.clicked.connect(
            lambda: (
                self.on_apply_prompt(self.cs_out_area.toPlainText().strip(), None, "none", "none", "none"),
                self.accept(),
            )
            if self.on_apply_prompt
            else None
        )
        cl.addWidget(btn_cs_use)
        lay.addWidget(cs_card, 1)

        # Right: Custom SKILL.md Importer
        imp_card = QFrame()
        imp_card.setObjectName("Card")
        il = QVBoxLayout(imp_card)
        il.setContentsMargins(14, 12, 14, 12)
        il.setSpacing(8)

        il.addWidget(QLabel("NẠP TỆP SKILL.MD TỪ GITHUB / CLAUDE CODE / DIỄN ĐÀN"))
        imp_desc = QLabel(
            "Bạn tải bất kỳ tệp <b>SKILL.md</b> làm video nào từ GitHub, Claude Code, Cursor hoặc diễn đàn về máy "
            "và bấm nút bên dưới — phần mềm sẽ tự bóc tách cấu trúc và nạp vĩnh viễn vào Kho Tuyệt Kỹ!"
        )
        imp_desc.setTextFormat(Qt.TextFormat.RichText)
        imp_desc.setWordWrap(True)
        imp_desc.setObjectName("MutedText")
        il.addWidget(imp_desc)

        imp_btns = QHBoxLayout()
        btn_import_md = icon_btn("Nhập Tệp SKILL.md (.md)", "upload", variant="primary")
        btn_import_md.clicked.connect(self._import_skill_md_dialog)
        btn_open_sk_dir = icon_btn("Mở Thư Mục Custom Skills", "folder", variant="secondary", icon_color="#CBD5E1")
        btn_open_sk_dir.clicked.connect(lambda: reveal_in_explorer(self.ctx.config.custom_skills_dir))
        imp_btns.addWidget(btn_import_md, 1)
        imp_btns.addWidget(btn_open_sk_dir, 1)
        il.addLayout(imp_btns)

        self.custom_skills_list = QListWidget()
        il.addWidget(self.custom_skills_list, 1)

        lay.addWidget(imp_card, 1)
        self._refresh_charsheet_prompt()
        self._reload_custom_skills_list()
        return page

    def _refresh_charsheet_prompt(self) -> None:
        txt = self.ctx.skills_hub.build_character_turnaround_prompt(
            self.cs_name_edit.text().strip() or "Protagonist",
            self.cs_desc_area.toPlainText().strip(),
            style_mode=str(self.cs_style_combo.currentData() or "cinematic_real"),
        )
        self.cs_out_area.setPlainText(txt)

    def _reload_custom_skills_list(self) -> None:
        self.custom_skills_list.clear()
        customs = self.ctx.skills_hub.load_custom_skills()
        if not customs:
            self.custom_skills_list.addItem("Chưa nạp tệp SKILL.md ngoài nào (Đang có sẵn 16 Tuyệt Kỹ + 16 Đạo Diễn + 12 Hook tích hợp).")
            return
        for sk in customs:
            self.custom_skills_list.addItem(f"{sk.title_vi}\n   ↳ {sk.summary_vi}")

    def _import_skill_md_dialog(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Chọn Tệp SKILL.md Tải Từ GitHub / Cộng Đồng",
            "",
            "Markdown Skill Files (*.md)",
        )
        if not files:
            return
        imported = 0
        for fp in files:
            self.ctx.skills_hub.import_custom_skill_file(fp)
            imported += 1
        self._reload_custom_skills_list()
        self._reload_skill_catalog_list()
        if self.on_custom_skills_changed is not None:
            self.on_custom_skills_changed()
        QMessageBox.information(
            self,
            "Đã Nạp SKILL.md Thành Công",
            f"Đã nạp {imported} tệp SKILL.md vào Kho Tuyệt Kỹ ({self.ctx.config.custom_skills_dir})!",
        )
