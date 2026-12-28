from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from sqlmodel import select

from core.context import StudioContext
from core.database import Account, Job
from engine.importers import regen_scene_job
from engine.video_ops import COLOR_GRADE_CATALOG, TRANSITION_CATALOG
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.icons import svg_pixmap
from ui_desktop.theme import extract_video_thumbnail_pixmap, load_image_pixmap, make_badge
from ui_desktop.video_player import CinemaPlayerDialog, reveal_in_explorer
from ui_desktop.widgets import ToggleSwitch, icon_btn


MODE_LABELS_VI = {
    "t2v": "VĂN BẢN → VIDEO",
    "i2v": "HÌNH ẢNH → VIDEO",
    "chain": "NỐI CẢNH",
    "char_ref": "NHÂN VẬT",
}

STATUS_LABELS_VI = {
    "queued": ("ĐANG CHỜ", "slate"),
    "uploading": ("ĐANG TẢI LÊN", "teal"),
    "submitted": ("ĐANG TẠO VIDEO", "blue"),
    "downloading": ("ĐANG TẢI VỀ", "indigo"),
    "done": ("HOÀN TẤT", "green"),
    "failed": ("THẤT BẠI", "red"),
    "policy_rejected": ("VI PHẠM NỘI DUNG", "amber"),
    "paused": ("TẠM DỪNG", "amber"),
}


class NativeVideoPreviewDialog(QDialog):
    def __init__(self, video_path: Path, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.video_path = video_path
        self.setWindowTitle(title)
        self.resize(880, 560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)

        self._player = None
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PySide6.QtMultimediaWidgets import QVideoWidget

            video_widget = QVideoWidget()
            player = QMediaPlayer(self)
            audio = QAudioOutput(self)
            player.setAudioOutput(audio)
            player.setVideoOutput(video_widget)
            player.setSource(QUrl.fromLocalFile(str(video_path)))
            layout.addWidget(video_widget, 1)

            ctrl = QHBoxLayout()
            btn_play = icon_btn("Phát Lại", "play", variant="primary")
            btn_play.clicked.connect(lambda: (player.setPosition(0), player.play()))
            btn_pause = icon_btn("Tạm Dừng", "pause", variant="secondary", icon_color="#CBD5E1")
            btn_pause.clicked.connect(player.pause)
            btn_ext = icon_btn("Mở Bằng Windows Media Player", "external", variant="teal", icon_color="#22D3EE")
            btn_ext.clicked.connect(lambda: os.startfile(str(video_path)) if sys.platform == "win32" else None)  # noqa: S606
            ctrl.addWidget(btn_play)
            ctrl.addWidget(btn_pause)
            ctrl.addWidget(btn_ext)
            ctrl.addStretch()
            layout.addLayout(ctrl)

            self._player = player
            self._audio = audio
            player.play()
        except Exception as exc:
            lbl = QLabel(f"Không khởi tạo được QtMultimedia ({exc}). Đang mở trình phát mặc định...")
            layout.addWidget(lbl)
            if sys.platform == "win32":
                os.startfile(str(video_path))  # noqa: S606

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._player is not None:
            self._player.stop()
        super().closeEvent(event)


class RegenDialog(QDialog):
    def __init__(self, ctx: StudioContext, job: Job, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.job = job
        self.setWindowTitle(f"Sửa & Tạo Lại Phân Cảnh • {job.project_name} — Cảnh {job.scene_order}")
        self.resize(600, 420)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)

        form = QFormLayout()
        self.mode_combo = QComboBox()
        for code, lbl in (
            ("t2v", "Văn bản → Video (Độc lập)"),
            ("i2v", "Hình ảnh → Video (Theo khung hình)"),
            ("chain", "Nối cảnh liên hoàn tự động"),
            ("char_ref", "Giữ đồng nhất nguyên liệu / nhân vật"),
        ):
            self.mode_combo.addItem(lbl, code)
        m_idx = self.mode_combo.findData(job.mode)
        if m_idx >= 0:
            self.mode_combo.setCurrentIndex(m_idx)

        seed_str = ""
        if job.params_json:
            try:
                sv = json.loads(job.params_json).get("seed")
                if sv is not None:
                    seed_str = str(sv)
            except Exception:
                pass
        self.seed_edit = QLineEdit(seed_str)
        self.seed_edit.setPlaceholderText("Giữ nguyên nếu để trống")
        self.narration_edit = QLineEdit(job.narration_text or "")

        form.addRow("Kiểu tạo video:", self.mode_combo)
        form.addRow("Mã hạt giống:", self.seed_edit)
        form.addRow("Lời thoại AI:", self.narration_edit)
        layout.addLayout(form)

        lbl_p = QLabel("CÂU LỆNH MÔ TẢ HÌNH ẢNH CHO CẢNH NÀY")
        lbl_p.setObjectName("FieldLabel")
        layout.addWidget(lbl_p)
        self.prompt_area = QPlainTextEdit(job.prompt)
        layout.addWidget(self.prompt_area, 1)

        self.rechain_chk = ToggleSwitch(
            "Tự động nối lại các cảnh phía sau bằng khung hình sắc nét nhất mới"
        )
        self.rechain_chk.setChecked(True)
        layout.addWidget(self.rechain_chk)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("Hủy")
        cancel_btn.setObjectName("BtnSecondary")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = icon_btn("Tạo Lại Cảnh Ngay", "wand", variant="warning", icon_color="#FBBF24")
        ok_btn.clicked.connect(self._apply)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        layout.addLayout(btns)

    def _apply(self) -> None:
        assert self.job.id is not None
        seed_val: int | None = None
        if self.seed_edit.text().strip():
            try:
                seed_val = int(self.seed_edit.text().strip())
            except ValueError:
                QMessageBox.warning(self, "Seed không hợp lệ", "Seed phải là số nguyên.")
                return
        with self.ctx.db.session() as sess:
            db_j = sess.get(Job, self.job.id)
            if db_j is not None:
                db_j.narration_text = self.narration_edit.text().strip() or None
                db_j.voice_audio_path = None
                sess.add(db_j)
                sess.commit()

        regen_scene_job(
            self.ctx.db,
            self.job.id,
            new_prompt=self.prompt_area.toPlainText().strip(),
            new_mode=str(self.mode_combo.currentData() or self.job.mode),
            new_seed=seed_val,
            rechain_downstream=self.rechain_chk.isChecked(),
        )
        if self.ctx.scheduler.state != "running":
            self.ctx.scheduler.start()
        else:
            self.ctx.scheduler.notify_new_work()
        self.accept()


class GalleryTab(QWidget):
    """
    Obsidian Cinema Storyboard & Scene Card-Grid Gallery (Runway / Google Flow aesthetic)
    with FFmpeg Master Export, CapCut PC Draft Exporter, and 2K/4K 60fps Enhancer.
    """

    def __init__(
        self,
        ctx: StudioContext,
        runner: AsyncioEngineRunner,
        notify_cb,
        *,
        on_output_dir_changed=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.runner = runner
        self.notify = notify_cb
        self.on_output_dir_changed = on_output_dir_changed
        self._bgm_path: Path | None = None
        self._last_merged_path: Path | None = None
        self._thumb_cache: dict[tuple[str, int], object] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # ==============================================================
        # 1. Master Post-Production Toolbar Card
        # ==============================================================
        top_card = QFrame()
        top_card.setObjectName("Card")
        tl = QVBoxLayout(top_card)
        tl.setContentsMargins(16, 14, 16, 14)
        tl.setSpacing(10)

        bar1 = QHBoxLayout()
        bar1.setSpacing(10)
        self.proj_combo = QComboBox()
        self.proj_combo.setMinimumWidth(160)
        self.proj_combo.currentTextChanged.connect(lambda _t: self.refresh_gallery())

        self.aspect_combo = QComboBox()
        self.aspect_combo.addItem("16:9 Ngang (YouTube)", "16:9")
        self.aspect_combo.addItem("9:16 Dọc (Bắt Khuôn Mặt)", "9:16_face")
        self.aspect_combo.addItem("9:16 Dọc (Nền Mờ)", "9:16_blur")
        a_idx = self.aspect_combo.findData(self.ctx.config.video.aspect_mode)
        if a_idx >= 0:
            self.aspect_combo.setCurrentIndex(a_idx)

        self.xfade_spin = QDoubleSpinBox()
        self.xfade_spin.setRange(0.0, 3.0)
        self.xfade_spin.setSingleStep(0.05)
        self.xfade_spin.setValue(self.ctx.config.video.crossfade_sec)

        self.transition_combo = QComboBox()
        for tr_key, tr_lbl in TRANSITION_CATALOG.items():
            self.transition_combo.addItem(tr_lbl, tr_key)

        self.color_grade_combo = QComboBox()
        for cg_key, cg_lbl in COLOR_GRADE_CATALOG.items():
            self.color_grade_combo.addItem(cg_lbl, cg_key)

        bgm_btn = icon_btn("Chọn Nhạc Nền", "folder", variant="secondary", icon_color="#CBD5E1")
        bgm_btn.clicked.connect(self._pick_bgm)
        self.bgm_lbl = QLabel("Chưa chọn nhạc")
        self.bgm_lbl.setObjectName("MutedText")

        self.subs_chk = ToggleSwitch("Phụ Đề Nổi Karaoke")
        self.subs_chk.setChecked(self.ctx.config.video.burn_karaoke_captions)
        self.duck_chk = ToggleSwitch("Tự Nhỏ Nhạc Nền")
        self.duck_chk.setChecked(self.ctx.config.video.auto_ducking_bgm)

        bar1.addWidget(QLabel("Dự án:"))
        bar1.addWidget(self.proj_combo)
        bar1.addWidget(self.aspect_combo)
        bar1.addWidget(self.transition_combo)
        bar1.addWidget(self.xfade_spin)
        bar1.addWidget(self.color_grade_combo)
        bar1.addWidget(bgm_btn)
        bar1.addWidget(self.bgm_lbl)
        bar1.addSpacing(4)
        bar1.addWidget(self.subs_chk)
        bar1.addWidget(self.duck_chk)
        bar1.addStretch()
        tl.addLayout(bar1)

        bar2 = QHBoxLayout()
        bar2.setSpacing(8)
        merge_btn = icon_btn("Ghép Video Master", "film", variant="primary")
        merge_btn.clicked.connect(self._merge_project)

        shorts_btn = icon_btn("Cắt 3 Shorts Dọc", "sparkles", variant="success", icon_color="#FFFFFF")
        shorts_btn.setToolTip("Tự động cắt tối đa 3 video Shorts dọc 1080x1920 kèm tiêu đề Hook & phụ đề nổi (chuẩn MoonReel)")
        shorts_btn.clicked.connect(self._export_three_shorts)

        capcut_btn = icon_btn("Xuất CapCut PC", "scissors", variant="teal", icon_color="#22D3EE")
        capcut_btn.clicked.connect(self._export_capcut)

        zip_btn = icon_btn("Đóng Gói ZIP", "download", variant="secondary", icon_color="#CBD5E1")
        zip_btn.setToolTip("Nén toàn bộ các cảnh hoàn tất, bản Master và Shorts của dự án thành 1 tệp .ZIP")
        zip_btn.clicked.connect(self._export_zip_pack)

        self.upscale_combo = QComboBox()
        self.upscale_combo.addItem("Độ nét 2K • 60 khung/giây", ("2k", 60))
        self.upscale_combo.addItem("Độ nét 4K • 60 khung/giây", ("4k", 60))
        self.upscale_combo.addItem("Độ nét 1080p • 60 khung/giây", ("1080p", 60))

        upscale_btn = icon_btn("Nâng Nét 2K/4K", "wand", variant="warning", icon_color="#FBBF24")
        upscale_btn.clicked.connect(self._upscale_merged_video)

        open_dir_btn = icon_btn("Mở Thư Mục", "folder", variant="teal", icon_color="#22D3EE")
        open_dir_btn.clicked.connect(self._open_outputs_folder)

        pick_dir_btn = icon_btn("Đổi Nơi Lưu", "sliders", variant="secondary", icon_color="#CBD5E1")
        pick_dir_btn.clicked.connect(self._change_output_folder)

        ref_btn = icon_btn("Làm mới", "refresh", variant="secondary", icon_color="#CBD5E1")
        ref_btn.clicked.connect(self.refresh_gallery)

        bar2.addWidget(merge_btn)
        bar2.addWidget(shorts_btn)
        bar2.addWidget(capcut_btn)
        bar2.addWidget(zip_btn)
        bar2.addWidget(self.upscale_combo)
        bar2.addWidget(upscale_btn)
        bar2.addStretch()
        bar2.addWidget(open_dir_btn)
        bar2.addWidget(pick_dir_btn)
        bar2.addWidget(ref_btn)
        tl.addLayout(bar2)

        # Visible Output Folder Path Row
        out_path_row = QFrame()
        out_path_row.setObjectName("SubCard")
        opl = QHBoxLayout(out_path_row)
        opl.setContentsMargins(12, 6, 12, 6)
        opl.setSpacing(8)
        f_ic = QLabel()
        f_ic.setPixmap(svg_pixmap("folder", "#34D399", 15))
        self.gallery_out_lbl = QLabel("")
        self.gallery_out_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.gallery_out_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        opl.addWidget(f_ic)
        opl.addWidget(self.gallery_out_lbl, 1)
        tl.addWidget(out_path_row)

        # Merged Master Banner
        self.merged_banner = QFrame()
        self.merged_banner.setStyleSheet(
            "background-color: rgba(16, 185, 129, 0.12); border: 1px solid rgba(16, 185, 129, 0.40); border-radius: 9px;"
        )
        mbl = QHBoxLayout(self.merged_banner)
        mbl.setContentsMargins(14, 8, 14, 8)
        self.merged_lbl = QLabel("")
        self.merged_lbl.setStyleSheet("font-weight: 700; color: #34D399;")
        self.merged_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        play_merged_btn = icon_btn("Phát Video Hoàn Chỉnh", "play", variant="success")
        play_merged_btn.clicked.connect(self._play_merged)
        reveal_merged_btn = icon_btn("Mở Vị Trí Tệp", "folder", variant="teal", icon_color="#22D3EE")
        reveal_merged_btn.clicked.connect(self._reveal_merged)
        mbl.addWidget(self.merged_lbl, 1)
        mbl.addWidget(play_merged_btn)
        mbl.addWidget(reveal_merged_btn)
        self.merged_banner.setVisible(False)
        tl.addWidget(self.merged_banner)

        root.addWidget(top_card)

        # ==============================================================
        # 2. Cinema Scene Cards Scroll Canvas (3-Column Responsive Grid)
        # ==============================================================
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.grid_host = QWidget()
        self.grid_host.setStyleSheet("background: transparent;")
        self.cards_grid = QGridLayout(self.grid_host)
        self.cards_grid.setContentsMargins(2, 2, 6, 12)
        self.cards_grid.setSpacing(14)
        self.scroll.setWidget(self.grid_host)
        root.addWidget(self.scroll, 1)

        self.refresh_gallery()

    def _pick_bgm(self) -> None:
        fpath, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn nhạc nền BGM",
            "",
            "Audio Files (*.mp3 *.wav *.m4a *.aac)",
        )
        if fpath:
            self._bgm_path = Path(fpath)
            self.bgm_lbl.setText(self._bgm_path.name)

    def select_project(self, project_name: str) -> None:
        self.refresh_gallery()
        if project_name and self.proj_combo.findText(project_name) >= 0:
            self.proj_combo.setCurrentText(project_name)

    def refresh_output_path_label(self) -> None:
        proj = self.proj_combo.currentText()
        target = self.ctx.config.project_output_dir(proj)
        self.gallery_out_lbl.setText(
            f"<span style='color:#94A3B8;'>Thư mục lưu video:</span> "
            f"<b style='color:#34D399;'>{target}</b>"
        )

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
        self.refresh_gallery()
        if self.on_output_dir_changed is not None:
            self.on_output_dir_changed()
        self.notify(f"Đã đổi thư mục xuất video sang: {self.ctx.config.outputs_dir}")

    def _open_outputs_folder(self) -> None:
        proj = self.proj_combo.currentText()
        target = self.ctx.config.project_output_dir(proj)
        if not target.exists():
            target = self.ctx.config.outputs_dir
        reveal_in_explorer(target)

    def _merge_project(self) -> None:
        proj = self.proj_combo.currentText()
        if not proj or proj == "(Chưa có Project)":
            QMessageBox.warning(self, "Chưa có Project", "Hãy chọn một Project đã có cảnh hoàn tất.")
            return
        aspect = str(self.aspect_combo.currentData() or "16:9")
        tr_style = str(self.transition_combo.currentData() or "fade")
        cg_style = str(self.color_grade_combo.currentData() or "bt709_clean")
        burn_subs = self.subs_chk.isChecked()
        auto_duck = self.duck_chk.isChecked()
        self.notify(f"Đang hậu kỳ & xuất bản Master ({aspect} • {tr_style} • {cg_style}) cho '{proj}'...")

        async def _coro() -> Path:
            out = await self.ctx.video_ops.merge_project_videos(
                proj,
                crossfade_sec=float(self.xfade_spin.value()),
                bgm_path=self._bgm_path,
                aspect_mode=aspect,
                burn_subtitles=burn_subs,
                auto_duck_bgm=auto_duck,
                transition_style=tr_style,
                color_grade=cg_style,
            )
            await self.ctx.notifier.notify_batch_completed(proj, total_scenes=0, merged_path=str(out))
            return out

        def _on_ok(merged_path: Path) -> None:
            self._last_merged_path = merged_path
            self.notify(f"Đã xuất phim Master: {merged_path}")
            self.refresh_gallery()
            QMessageBox.information(
                self,
                "Xuất Phim Master Hoàn Tất",
                f"Đã xuất video hoàn chỉnh tại:\n{merged_path}",
            )

        self.runner.submit(
            _coro(),
            on_success=_on_ok,
            on_error=lambda e: QMessageBox.critical(self, "FFmpeg Merge Lỗi", str(e)),
        )

    def _export_capcut(self) -> None:
        proj = self.proj_combo.currentText()
        if not proj or proj == "(Chưa có Project)":
            QMessageBox.warning(self, "Chưa có Project", "Hãy chọn Project đã hoàn tất để xuất sang CapCut PC.")
            return
        aspect = str(self.aspect_combo.currentData() or "16:9")
        self.notify(f"Đang đóng gói thư mục dự án CapCut PC cho '{proj}'...")
        self.runner.submit(
            self.ctx.video_ops.export_project_to_capcut(
                proj,
                bgm_path=self._bgm_path,
                aspect_mode=aspect,
                also_copy_to_local_capcut=True,
            ),
            on_success=lambda draft_dir: QMessageBox.information(
                self,
                "Đã Xuất Dự Án CapCut PC [13]",
                f"Đã xuất đầy đủ các lớp Video, Giọng đọc, BGM và Phụ đề tại:\n\n{draft_dir}",
            ),
            on_error=lambda e: QMessageBox.critical(self, "Lỗi Xuất CapCut", str(e)),
        )

    def _export_three_shorts(self) -> None:
        proj = self.proj_combo.currentText()
        if not proj or proj in ("(Chưa có Project)", "(Chưa có dự án)"):
            QMessageBox.warning(self, "Chưa có dự án", "Hãy chọn một dự án đã có cảnh hoàn tất để cắt Shorts dọc.")
            return
        self.notify(f"Đang cắt tối đa 3 video Shorts dọc 1080x1920 cho '{proj}'...")

        def _on_shorts_ok(paths: list[Path]) -> None:
            joined = "\n".join(str(p) for p in paths)
            self.notify(f"Đã xuất {len(paths)} video Shorts dọc cho '{proj}'!")
            if paths:
                reveal_in_explorer(paths[0])
            QMessageBox.information(
                self,
                "Đã Cắt Xong Bộ Shorts Dọc 1080x1920",
                f"Đã xuất {len(paths)} video Shorts dọc (9:16, 30fps, có tiêu đề Hook & phụ đề nổi):\n\n{joined}",
            )

        self.runner.submit(
            self.ctx.video_ops.export_three_vertical_shorts(proj, max_shorts=3, bgm_path=self._bgm_path),
            on_success=_on_shorts_ok,
            on_error=lambda e: QMessageBox.critical(self, "Lỗi Cắt Shorts Dọc", str(e)),
        )

    def _export_zip_pack(self) -> None:
        proj = self.proj_combo.currentText()
        if not proj or proj in ("(Chưa có Project)", "(Chưa có dự án)"):
            QMessageBox.warning(self, "Chưa có dự án", "Hãy chọn một dự án đã có video để đóng gói ZIP.")
            return
        self.notify(f"Đang đóng gói toàn bộ video của '{proj}' thành tệp ZIP...")
        self.runner.submit(
            self.ctx.video_ops.export_project_zip(proj),
            on_success=lambda zp: (
                self.notify(f"Đã đóng gói ZIP: {zp}"),
                reveal_in_explorer(zp),
                QMessageBox.information(self, "Đã Đóng Gói ZIP Hoàn Tất", f"Đã tạo tệp nén dự án tại:\n{zp}"),
            ),
            on_error=lambda e: QMessageBox.critical(self, "Lỗi Đóng Gói ZIP", str(e)),
        )

    def _upscale_merged_video(self) -> None:
        if not self._last_merged_path or not self._last_merged_path.exists():
            QMessageBox.warning(
                self,
                "Chưa có bản Master",
                "Hãy bấm 'Xuất Phim Master (FFmpeg)' trước khi nâng nét 2K/4K 60fps.",
            )
            return

        hw = self.ctx.refresh_hardware_report()
        up_feat = next((f for f in hw.features if f.code == "[14]"), None)
        if up_feat and up_feat.status == "LIMITED":
            ans = QMessageBox.question(
                self,
                "Cảnh Báo Phần Cứng Cho [14] Upscale",
                f"{up_feat.detail}\n\n"
                "Máy hiện tại không có GPU rời mạnh — quá trình xử lý bằng CPU sẽ lâu hơn. Tiếp tục?",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        res_preset, fps_val = self.upscale_combo.currentData() or ("2k", 60)
        is_vert = str(self.aspect_combo.currentData() or "16:9").startswith("9:16")
        self.notify(f"Đang nâng nét lên {res_preset.upper()} @ {fps_val}fps...")

        def _on_ok(res) -> None:
            self._last_merged_path = res.output_path
            self.merged_lbl.setText(f"Master {res_preset.upper()} {fps_val}fps ({res.engine_used}): {res.output_path}")
            self.merged_banner.setVisible(True)
            QMessageBox.information(
                self,
                "Nâng Nét Hoàn Tất [14]",
                f"Đã xuất file {res.width}x{res.height} @ {res.fps}fps:\n{res.output_path}",
            )

        self.runner.submit(
            self.ctx.enhancer.enhance_video(
                self._last_merged_path,
                resolution_preset=res_preset,
                target_fps=fps_val,
                vertical=is_vert,
            ),
            on_success=_on_ok,
            on_error=lambda e: QMessageBox.critical(self, "Upscale Lỗi", str(e)),
        )

    def _play_merged(self) -> None:
        if self._last_merged_path and self._last_merged_path.exists():
            CinemaPlayerDialog(
                self._last_merged_path,
                f"Video Hoàn Chỉnh — {self._last_merged_path.name}",
                self,
            ).exec()

    def _reveal_merged(self) -> None:
        if self._last_merged_path and self._last_merged_path.exists():
            reveal_in_explorer(self._last_merged_path)

    def _play_scene(self, path_str: str, label: str) -> None:
        p = Path(path_str)
        if not p.exists():
            QMessageBox.warning(self, "Không tìm thấy video", f"Tệp không tồn tại: {p}")
            return
        CinemaPlayerDialog(p, label, self).exec()

    def _open_regen(self, job_id: int) -> None:
        with self.ctx.db.session() as sess:
            job = sess.get(Job, job_id)
        if job is None:
            return
        if RegenDialog(self.ctx, job, self).exec() == QDialog.DialogCode.Accepted:
            self.notify(f"Đã đưa {job.project_name} Scene {job.scene_order} vào tạo lại!")
            self.refresh_gallery()

    def _clear_cards(self) -> None:
        while self.cards_grid.count():
            item = self.cards_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def refresh_gallery(self) -> None:
        with self.ctx.db.session() as sess:
            all_jobs = sess.exec(
                select(Job).order_by(Job.project_name.asc(), Job.scene_order.asc())  # type: ignore[union-attr]
            ).all()
            acc_map = {a.id: a.email for a in sess.exec(select(Account)).all() if a.id is not None}

        projects = sorted({j.project_name for j in all_jobs})
        cur = self.proj_combo.currentText()
        items = projects if projects else ["(Chưa có dự án)"]
        if [self.proj_combo.itemText(i) for i in range(self.proj_combo.count())] != items:
            self.proj_combo.blockSignals(True)
            self.proj_combo.clear()
            self.proj_combo.addItems(items)
            if cur in items:
                self.proj_combo.setCurrentText(cur)
            self.proj_combo.blockSignals(False)

        self._clear_cards()
        selected_proj = self.proj_combo.currentText()
        self.refresh_output_path_label()
        if not projects or selected_proj == "(Chưa có dự án)":
            self.merged_banner.setVisible(False)
            empty_card = QFrame()
            empty_card.setObjectName("Card")
            el = QVBoxLayout(empty_card)
            el.setContentsMargins(40, 60, 40, 60)
            el.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ic = QLabel()
            ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ic.setPixmap(svg_pixmap("film", "#6366F1", 42))
            et = QLabel("Chưa Có Phân Cảnh Nào Trong Phòng Dựng")
            et.setStyleSheet("color: #F1F5F9; font-size: 16px; font-weight: 700;")
            et.setAlignment(Qt.AlignmentFlag.AlignCenter)
            es = QLabel("Hãy sang mục 'Xưởng Tạo Video' ở thanh bên trái để tạo video từ Văn bản, Hình ảnh hoặc Kịch bản AI.")
            es.setObjectName("MutedText")
            es.setAlignment(Qt.AlignmentFlag.AlignCenter)
            el.addWidget(ic)
            el.addWidget(et)
            el.addWidget(es)
            self.cards_grid.addWidget(empty_card, 0, 0, 1, 3)
            return

        safe_p = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in selected_proj)
        default_merged = self.ctx.config.outputs_dir / safe_p / f"{safe_p}_merged.mp4"
        if default_merged.exists():
            self._last_merged_path = default_merged
            self.merged_lbl.setText(f"Bản Master Hoàn Chỉnh: {default_merged}")
            self.merged_banner.setVisible(True)
        else:
            self.merged_banner.setVisible(False)

        proj_jobs = [j for j in all_jobs if j.project_name == selected_proj]
        cols = 3
        for idx, j in enumerate(proj_jobs):
            assert j.id is not None
            card = self._build_scene_card(j, selected_proj, acc_map)
            r, c = divmod(idx, cols)
            self.cards_grid.addWidget(card, r, c)

        self.cards_grid.setRowStretch((len(proj_jobs) // cols) + 1, 1)

    def _build_scene_card(self, j: Job, project_name: str, acc_map: dict[int, str]) -> QFrame:
        assert j.id is not None
        card = QFrame()
        card.setObjectName("Card")
        card.setMaximumWidth(420)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 12, 12, 12)
        cl.setSpacing(8)

        # Header badges inside card
        top = QHBoxLayout()
        sc_lbl = QLabel(f"CẢNH {j.scene_order:02d}")
        sc_lbl.setStyleSheet("color: #F8FAFC; font-weight: 800; font-size: 13px;")
        top.addWidget(sc_lbl)
        if j.is_broll:
            top.addWidget(make_badge("CẢNH PHỤ", "teal"))
        else:
            top.addWidget(make_badge(MODE_LABELS_VI.get(j.mode, j.mode.upper()), "indigo"))
        top.addStretch()
        if j.qa_score is not None:
            top.addWidget(make_badge(f"Độ nét {j.qa_score:.0f}", "purple"))
        st_txt, st_col = STATUS_LABELS_VI.get(j.status, (j.status.upper(), "amber"))
        top.addWidget(make_badge(st_txt, st_col))
        cl.addLayout(top)

        # 16:9 Cinema Frame Preview
        thumb = QLabel("Đang chờ tạo video...")
        thumb.setFixedHeight(176)
        thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb.setStyleSheet(
            "background-color: #090C12; border: 1px solid #1E2638; border-radius: 8px; color: #64748B;"
        )
        if j.status == "done" and j.output_path and Path(j.output_path).exists():
            p = Path(j.output_path)
            ck = (str(p), int(p.stat().st_mtime))
            pix = self._thumb_cache.get(ck)
            if pix is None:
                pix = extract_video_thumbnail_pixmap(p, 330, 176)
                if pix is not None:
                    self._thumb_cache[ck] = pix
            if pix is not None:
                thumb.setPixmap(pix)  # type: ignore[arg-type]
        elif j.storyboard_path and Path(j.storyboard_path).exists():
            sb_pix = load_image_pixmap(j.storyboard_path, 330, 176)
            if sb_pix is not None:
                thumb.setPixmap(sb_pix)
        cl.addWidget(thumb)

        # Prompt & Voiceover snippet
        p_lbl = QLabel(j.prompt[:115] + ("..." if len(j.prompt) > 115 else ""))
        p_lbl.setWordWrap(True)
        p_lbl.setStyleSheet("color: #CBD5E1; font-size: 12px;")
        p_lbl.setToolTip(j.prompt)
        cl.addWidget(p_lbl)

        if j.narration_text:
            vo_lbl = QLabel(f"Thoại: “{j.narration_text[:95]}”")
            vo_lbl.setWordWrap(True)
            vo_lbl.setStyleSheet("color: #A5B4FC; font-size: 11.5px; font-style: italic;")
            cl.addWidget(vo_lbl)

        acc_email = acc_map.get(j.assigned_account_id, "Chưa gán tài khoản") if j.assigned_account_id else "Chưa gán tài khoản"
        file_line = f"\nTệp: {Path(j.output_path).name}" if (j.output_path and Path(j.output_path).exists()) else ""
        meta_lbl = QLabel(f"Tài khoản: {acc_email}{file_line}")
        meta_lbl.setObjectName("MutedText")
        if j.output_path:
            meta_lbl.setToolTip(str(j.output_path))
        cl.addWidget(meta_lbl)

        # Action Row
        act = QHBoxLayout()
        if j.status == "done" and j.output_path and Path(j.output_path).exists():
            btn_play = icon_btn("Xem Video", "play", variant="success")
            btn_play.clicked.connect(
                lambda _c=False, ps=j.output_path, sc=j.scene_order: self._play_scene(
                    ps, f"{project_name} — Cảnh {sc:02d}"
                )
            )
            btn_loc = icon_btn("Mở Tệp", "folder", variant="teal", icon_color="#22D3EE")
            btn_loc.clicked.connect(lambda _c=False, ps=j.output_path: reveal_in_explorer(ps))
            act.addWidget(btn_play, 1)
            act.addWidget(btn_loc)

        btn_regen = icon_btn("Sửa && Tạo Lại Cảnh", "wand", variant="warning", icon_color="#FBBF24")
        btn_regen.clicked.connect(lambda _c=False, jid=j.id: self._open_regen(jid))
        act.addWidget(btn_regen, 1)
        cl.addLayout(act)

        return card
