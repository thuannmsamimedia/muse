from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPlainTextEdit, QScrollArea, QSizePolicy, QSpinBox, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from core.context import StudioContext
from engine.muse_film import FilmDraft, MuseFilm
from ui_desktop.async_runner import AsyncioEngineRunner
from ui_desktop.theme import load_image_pixmap
from ui_desktop.video_player import reveal_in_explorer
from ui_desktop.widgets import icon_btn


_STATUSES = {
    "queued": "Chờ tài khoản", "uploading": "Muse đang tạo", "submitted": "Đã gửi",
    "downloading": "Đang tải", "done": "Đã có clip", "failed": "Lỗi",
    "paused": "Tạm dừng", "policy_rejected": "Muse từ chối",
}
_IMAGE_FILTER = "Hình ảnh (*.png *.jpg *.jpeg *.webp)"


class FilmTab(QWidget):
    def __init__(self, ctx: StudioContext, runner: AsyncioEngineRunner, notify) -> None:
        super().__init__()
        self.ctx = ctx
        self.runner = runner
        self.notify = notify
        self.films = MuseFilm(ctx)
        self.lock_paths: list[Path] = []
        self.opening_path: Path | None = None
        self.drafts: dict[str, FilmDraft] = {}
        self._preparing: str | None = None
        self._merging: str | None = None
        self._checked_masters: set[str] = set()
        self._merge_failed: set[str] = set()
        self._errors: dict[str, str] = {}
        self._table_state: tuple = ()
        self._build()
        self.reload_projects()
        self.refresh()

    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        form_scroll = QScrollArea()
        form_scroll.setWidgetResizable(True)
        form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        form_scroll.setMinimumWidth(330)
        form_scroll.setMaximumWidth(390)
        form = QFrame()
        form.setObjectName("Card")
        inputs = QVBoxLayout(form)
        inputs.setContentsMargins(16, 15, 16, 15)
        inputs.setSpacing(9)
        form_scroll.setWidget(form)
        root.addWidget(form_scroll)

        heading = QLabel("Tạo phim bằng Muse")
        heading.setObjectName("SectionTitle")
        inputs.addWidget(heading)

        self.lock_button = icon_btn("Thêm ảnh khóa · tùy chọn", "folder", variant="secondary")
        self.lock_button.clicked.connect(self._pick_locks)
        self.lock_info = self._plain_label("Nếu bỏ trống, app dùng ảnh đầu tiên để khóa nhân vật")
        self.lock_reset = icon_btn("Bỏ ảnh khóa", "trash", variant="secondary")
        self.lock_reset.clicked.connect(self._clear_locks)
        self.lock_reset.setVisible(False)
        self.opening_button = icon_btn("Chọn ảnh đầu tiên", "folder", variant="secondary")
        self.opening_button.clicked.connect(self._pick_opening)
        self.opening_info = self._plain_label("Một ảnh là đủ để bắt đầu")
        self.opening_button.setMinimumHeight(36)
        inputs.addWidget(self.opening_button)
        inputs.addWidget(self.opening_info)
        reference_options = QHBoxLayout()
        reference_options.addWidget(self.lock_button, 1)
        reference_options.addWidget(self.lock_reset)
        inputs.addLayout(reference_options)
        inputs.addWidget(self.lock_info)

        self.title = QLineEdit()
        self.title.setPlaceholderText("Tên phim")
        self.brief = QPlainTextEdit()
        self.brief.setPlaceholderText(
            "Ví dụ: 0–10 giây hổ rình trong cỏ, 10–20 giây hươu bỏ chạy, 20–30 giây hổ lao tới."
        )
        self.brief.setMaximumHeight(115)
        self.brief.setMinimumHeight(86)
        inputs.addWidget(self.title)
        inputs.addWidget(QLabel("Hành động và mốc thời gian · tùy chọn"))
        inputs.addWidget(self.brief)

        self.count = QSpinBox()
        self.count.setRange(1, 30)
        self.count.setValue(10)
        self._previous_count = 10
        self.aspect = QComboBox()
        self.aspect.addItem("16:9 Ngang", "16:9")
        self.aspect.addItem("9:16 Dọc", "9:16")
        options = QHBoxLayout()
        options.addWidget(QLabel("Số cảnh"))
        options.addWidget(self.count)
        options.addStretch(1)
        options.addWidget(self.aspect)
        inputs.addLayout(options)
        self.seconds = QSpinBox()
        self.seconds.setRange(40, 100)
        self.seconds.setValue(60)
        self.seconds.setSuffix(" giây")
        time_row = QHBoxLayout()
        time_row.addWidget(QLabel("Tổng thời lượng"))
        time_row.addStretch(1)
        time_row.addWidget(self.seconds)
        inputs.addLayout(time_row)
        self.duration = self._plain_label("")
        self.count.valueChanged.connect(self._update_scene_count)
        self.seconds.valueChanged.connect(self._update_duration)
        self._update_duration()
        inputs.addWidget(self.duration)

        self.create_button = icon_btn("Tạo ảnh, video và ghép phim", "play", variant="success")
        self.create_button.setMinimumHeight(40)
        self.create_button.clicked.connect(self._create)
        inputs.addWidget(self.create_button)
        inputs.addWidget(self._plain_label("Codex đọc ảnh và viết prompt cho từng cảnh. Muse tạo ảnh phân cảnh và clip."))
        inputs.addStretch()

        panel = QFrame()
        panel.setObjectName("Card")
        work = QVBoxLayout(panel)
        work.setContentsMargins(16, 15, 16, 15)
        work.setSpacing(10)
        root.addWidget(panel, 1)
        project_row = QHBoxLayout()
        self.projects = QComboBox()
        self.projects.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.projects.currentIndexChanged.connect(self._project_changed)
        self.resume_button = icon_btn("Chạy tiếp", "play", variant="secondary")
        self.resume_button.clicked.connect(self.resume)
        project_row.addWidget(self.projects, 1)
        project_row.addWidget(self.resume_button)
        work.addLayout(project_row)

        self.status = self._plain_label("")
        work.addWidget(self.status)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "Ảnh", "Cảnh", "Trạng thái"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(53)
        self.table.setIconSize(QSize(72, 44))
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.currentCellChanged.connect(self._show_prompt)
        work.addWidget(self.table, 1)
        self.prompt = QPlainTextEdit()
        self.prompt.setReadOnly(True)
        self.prompt.setMaximumHeight(105)
        self.prompt.setPlaceholderText("Chọn một cảnh để xem prompt Codex viết")
        work.addWidget(self.prompt)

        actions = QHBoxLayout()
        self.folder_button = icon_btn("Mở thư mục", "folder", variant="secondary")
        self.folder_button.clicked.connect(self._open_folder)
        self.play_button = icon_btn("Xem phim đã ghép", "play", variant="primary")
        self.play_button.clicked.connect(self._open_film)
        actions.addWidget(self.folder_button)
        actions.addStretch(1)
        actions.addWidget(self.play_button)
        work.addLayout(actions)

    @staticmethod
    def _plain_label(value: str) -> QLabel:
        label = QLabel(value)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setStyleSheet("color: #A9B8CD;")
        return label

    def _update_duration(self) -> None:
        average = self.seconds.value() / self.count.value()
        self.duration.setText(f"Trung bình {average:g} giây/cảnh · Muse hỗ trợ 4–10 giây/cảnh")

    def _update_scene_count(self, count: int) -> None:
        average = self.seconds.value() / self._previous_count
        self._previous_count = count
        self.seconds.blockSignals(True)
        self.seconds.setRange(4 * count, 10 * count)
        self.seconds.setValue(round(average * count))
        self.seconds.blockSignals(False)
        self._update_duration()

    def _pick_locks(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Chọn ảnh khóa nhân vật", "", _IMAGE_FILTER)
        if not files:
            return
        if len(files) > 4:
            self.notify("Chọn tối đa 4 ảnh khóa nhân vật.")
            return
        self.lock_paths = [Path(path) for path in files]
        self.lock_info.setText(" · ".join(path.name for path in self.lock_paths))
        self.lock_reset.setVisible(True)
        self.refresh()

    def _clear_locks(self) -> None:
        self.lock_paths.clear()
        self.lock_info.setText("Nếu bỏ trống, app dùng ảnh đầu tiên để khóa nhân vật")
        self.lock_reset.setVisible(False)
        self.refresh()

    def _pick_opening(self) -> None:
        file, _ = QFileDialog.getOpenFileName(self, "Chọn ảnh mở đầu", "", _IMAGE_FILTER)
        if file:
            self.opening_path = Path(file)
            self.opening_info.setText(self.opening_path.name)
            self.refresh()

    def reload_projects(self, select_key: str | None = None) -> None:
        key = select_key or self.projects.currentData()
        self.drafts = {draft.key: draft for draft in self.films.drafts()}
        self.projects.blockSignals(True)
        self.projects.clear()
        for draft in self.drafts.values():
            self.projects.addItem(draft.title, draft.key)
        if not self.drafts:
            self.projects.addItem("Chưa có dự án")
        elif key in self.drafts:
            self.projects.setCurrentIndex(self.projects.findData(key))
        self.projects.blockSignals(False)
        self._project_changed()

    def _project_changed(self) -> None:
        self._table_state = ()
        self.refresh()

    def _selected(self) -> FilmDraft | None:
        return self.drafts.get(self.projects.currentData())

    def _create(self) -> None:
        if self._preparing or self.opening_path is None:
            return
        try:
            draft = self.films.create(
                self.title.text(), self.brief.toPlainText(), self.count.value(),
                str(self.aspect.currentData()), self.lock_paths, self.opening_path,
                total_seconds=self.seconds.value(),
            )
        except (ValueError, OSError) as exc:
            self.notify(str(exc))
            self.status.setText(str(exc))
            return
        self.reload_projects(draft.key)
        self._start(self.drafts[draft.key])
        self.refresh()

    def resume(self) -> None:
        draft = self._selected()
        if draft is None:
            self.notify("Chọn hoặc tạo một dự án Muse trước.")
            return
        if not self._preparing:
            self._merge_failed.discard(draft.key)
            self._start(draft, retry=True)
            self.refresh()

    def _start(self, draft: FilmDraft, *, retry: bool = False) -> None:
        self._preparing = draft.key
        self._errors.pop(draft.key, None)
        self.runner.submit(
            self.films.run(draft, retry=retry),
            on_success=lambda _: self._run_finished(draft),
            on_error=lambda exc: self._run_finished(draft, exc),
        )

    def _run_finished(self, draft: FilmDraft, error: BaseException | None = None) -> None:
        self._preparing = None
        if error is not None:
            self._errors[draft.key] = str(error)
            self.notify(str(error))
        self.refresh()

    def _merge_finished(
        self, draft: FilmDraft, error: BaseException | None = None, *, existing: bool = False,
    ) -> None:
        self._merging = None
        if error is not None:
            self._merge_failed.add(draft.key)
            self._errors[draft.key] = str(error) if existing else f"Lỗi ghép phim. {error}"
        else:
            self._checked_masters.add(draft.key)
            if not existing:
                self.notify(f"Đã ghép xong {draft.title}.")
        self.refresh()

    def refresh(self) -> None:
        draft = self._selected()
        self.create_button.setEnabled(not self._preparing and self.opening_path is not None)
        self.folder_button.setEnabled(draft is not None)
        if draft is None:
            self.play_button.setEnabled(False)
            self.status.setText("Chọn ảnh đầu tiên, nhập hành động nếu cần và đặt thời lượng.")
            self.resume_button.setEnabled(False)
            return

        self._maybe_merge()
        has_master = self.films.output(draft).is_file()
        can_play = has_master and draft.key in self._checked_masters and draft.key not in self._merge_failed
        self.play_button.setEnabled(can_play)
        jobs = self.films.jobs(draft)
        by_scene = {job.scene_order: job for job in jobs}
        completed = sum(
            1 for job in jobs if job.status == "done" and job.output_path and Path(job.output_path).is_file()
        )
        total_images = draft.scene_count + 1
        ready_images = sum(self.films.image_path(draft, i).is_file() for i in range(1, total_images + 1))
        errors = [job for job in jobs if job.status in {"failed", "paused", "policy_rejected"}]
        if message := self._errors.get(draft.key):
            state = message
        elif can_play:
            state = f"Đã ghép phim {sum(draft.durations())} giây từ {draft.scene_count} clip Muse."
        elif has_master:
            state = "Đang kiểm tra bản phim đã ghép."
        elif self._merging == draft.key:
            state = f"Đủ {draft.scene_count} clip. Đang ghép phim…"
        elif errors:
            state = f"{completed}/{draft.scene_count} clip xong. Cảnh {errors[0].scene_order:02d}: {_STATUSES[errors[0].status]}."
            if errors[0].error_log:
                state += f" {errors[0].error_log[:220]}"
        elif jobs:
            state = f"{completed}/{draft.scene_count} clip xong · Tất cả cảnh có ảnh đầu và prompt riêng."
            if self.ctx.scheduler.state == "paused_waiting_quota":
                state += " Muse đang chờ hạn mức."
            elif self.ctx.scheduler.state in {"paused", "stopped"}:
                state += " Hàng đợi đang dừng."
        elif self._preparing == draft.key and not draft.plan:
            state = "Codex đang lập cảnh từ ảnh và các mốc thời gian…"
        elif self._preparing == draft.key:
            state = f"Muse đang tạo ảnh phân cảnh. Đã có {ready_images}/{total_images} ảnh."
        else:
            state = f"Đã có {ready_images}/{total_images} ảnh. Bấm Chạy tiếp để xử lý tiếp."
        self.status.setText(state)
        self.resume_button.setEnabled(
            not self._preparing and self._merging != draft.key and not can_play
            and (
                draft.key in self._merge_failed
                or (not has_master and (
                    not jobs or self.ctx.scheduler.state in {"stopped", "paused"}
                    or any(job.status in {"failed", "paused"} for job in errors)
                ))
            )
        )
        plan = draft.plan["scenes"] if draft.plan else []
        rows = []
        for i in range(1, draft.scene_count + 1):
            job = by_scene.get(i)
            frame = self.films.image_path(draft, i)
            status = _STATUSES.get(job.status, job.status) if job else ("Có ảnh" if frame.is_file() else "Chờ ảnh")
            title = plan[i - 1]["title"] if i <= len(plan) else f"Cảnh {i:02d}"
            rows.append((title, status, frame if frame.is_file() else None))
        fingerprint = (draft.key, tuple(rows))
        if self._table_state != fingerprint:
            selected = self.table.currentRow()
            self.table.blockSignals(True)
            self.table.setRowCount(len(rows))
            start = 0
            for row, ((title, status, frame), duration) in enumerate(zip(rows, draft.durations())):
                photo_item = QTableWidgetItem()
                if frame and (pixmap := load_image_pixmap(frame, 72, 44)) is not None:
                    photo_item.setIcon(QIcon(pixmap))
                for column, item in enumerate((
                    QTableWidgetItem(f"{row + 1:02d} · {start}–{start + duration}s"), photo_item,
                    QTableWidgetItem(title), QTableWidgetItem(status),
                )):
                    self.table.setItem(row, column, item)
                start += duration
            if selected >= 0:
                self.table.selectRow(min(selected, len(rows) - 1))
            self.table.blockSignals(False)
            self._table_state = fingerprint
            self._show_prompt(self.table.currentRow())

    def _maybe_merge(self) -> None:
        if self._merging is not None:
            return
        for draft in self.drafts.values():
            if not draft.plan or draft.key in self._merge_failed or self._preparing == draft.key:
                continue
            existing = self.films.output(draft).is_file()
            if existing:
                if draft.key in self._checked_masters:
                    continue
            else:
                jobs = self.films.jobs(draft)
                if len(jobs) != draft.scene_count or not all(
                    j.status == "done" and j.output_path and Path(j.output_path).is_file() for j in jobs
                ):
                    continue
            self._merging = draft.key
            self.runner.submit(
                self.films.merge(draft),
                on_success=lambda _, item=draft, old=existing: self._merge_finished(item, existing=old),
                on_error=lambda exc, item=draft, old=existing: self._merge_finished(item, exc, existing=old),
            )
            break

    def _show_prompt(self, row: int, *_: int) -> None:
        draft = self._selected()
        if draft and draft.plan and 0 <= row < len(draft.plan["scenes"]):
            scene = draft.plan["scenes"][row]
            self.prompt.setPlainText(
                f"Ảnh mở đầu\n{scene['image_prompt']}\n\nChuyển động\n{scene['motion_prompt']}"
            )
        else:
            self.prompt.clear()

    def _open_folder(self) -> None:
        if draft := self._selected():
            reveal_in_explorer(self.films.directory(draft))

    def _open_film(self) -> None:
        if self.play_button.isEnabled() and (draft := self._selected()):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.films.output(draft))))
