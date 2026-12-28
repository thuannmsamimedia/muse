from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import cv2
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ui_desktop.icons import svg_icon, svg_pixmap
from ui_desktop.theme import STUDIO_STYLESHEET
from ui_desktop.widgets import icon_btn


def reveal_in_explorer(target: str | Path) -> None:
    """Open macOS Finder / Windows Explorer selecting `target` if it is a file, or opening the directory."""
    p = Path(target).resolve()
    if sys.platform == "darwin":
        if p.is_file():
            subprocess.Popen(["open", "-R", str(p)])  # noqa: S603, S607
        else:
            p.mkdir(parents=True, exist_ok=True)
            subprocess.Popen(["open", str(p)])  # noqa: S603, S607
        return
    if sys.platform == "win32":
        if p.is_file():
            subprocess.Popen(["explorer.exe", f"/select,{p}"])  # noqa: S603, S607
        else:
            p.mkdir(parents=True, exist_ok=True)
            os.startfile(str(p))  # noqa: S606
        return
    folder = p.parent if p.is_file() else p
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(["xdg-open", str(folder)])  # noqa: S603, S607


def _fmt_mmss(ms: int) -> str:
    sec = max(0, int(round(ms / 1000.0)))
    m, s = divmod(sec, 60)
    return f"{m:02d}:{s:02d}"


class DualEngineVideoCore(QWidget):
    """
    In-app video player surface that plays MP4 clips directly inside Muse Studio:
      - Primary engine: Hardware-accelerated `QMediaPlayer` + `QAudioOutput` + `QVideoWidget`
        (full audio + smooth video).
      - Automatic fallback engine: `cv2.VideoCapture` + `QTimer` RGB frame renderer
        (guarantees smooth visual playback even on Windows N / headless / missing Media Foundation codecs).
    """

    def __init__(self, min_height: int = 210, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._video_path: Path | None = None
        self._using_cv_fallback: bool = False
        self._is_playing: bool = False
        self._slider_dragging: bool = False

        # OpenCV fallback state
        self._cap: cv2.VideoCapture | None = None
        self._cv_fps: float = 24.0
        self._cv_total_frames: int = 0
        self._cv_cur_frame: int = 0
        self._cv_timer = QTimer(self)
        self._cv_timer.timeout.connect(self._on_cv_tick)

        # QtMultimedia state
        self._qt_player = None
        self._qt_audio = None
        self._qt_video_widget = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self.surface_stack = QStackedWidget()
        self.surface_stack.setMinimumHeight(min_height)
        self.surface_stack.setStyleSheet(
            "background-color: #06080D; border: 1px solid #1E293B; border-radius: 9px;"
        )

        # Page 0: OpenCV / Poster QLabel surface
        self.cv_label = QLabel("Chọn một cảnh đã hoàn tất để xem trực tiếp tại đây")
        self.cv_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cv_label.setStyleSheet("color: #64748B; font-size: 12px; background: #06080D; border-radius: 9px;")
        self.surface_stack.addWidget(self.cv_label)

        # Page 1: QtMultimedia QVideoWidget (if available and not offscreen)
        is_offscreen = os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen"
        if not is_offscreen:
            try:
                from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
                from PySide6.QtMultimediaWidgets import QVideoWidget

                vw = QVideoWidget()
                pl = QMediaPlayer(self)
                au = QAudioOutput(self)
                au.setVolume(0.9)
                pl.setAudioOutput(au)
                pl.setVideoOutput(vw)
                pl.positionChanged.connect(self._on_qt_pos_changed)
                pl.durationChanged.connect(self._on_qt_dur_changed)
                pl.playbackStateChanged.connect(self._on_qt_state_changed)
                pl.errorOccurred.connect(self._on_qt_error)

                self._qt_video_widget = vw
                self._qt_player = pl
                self._qt_audio = au
                self.surface_stack.addWidget(vw)
            except Exception:
                self._qt_player = None

        root.addWidget(self.surface_stack, 1)

        # Transport Controls Bar
        ctrl = QHBoxLayout()
        ctrl.setSpacing(8)

        self.play_btn = QPushButton()
        self.play_btn.setObjectName("BtnSuccess")
        self.play_btn.setIcon(svg_icon("play", "#FFFFFF", 14))
        self.play_btn.setFixedWidth(36)
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.clicked.connect(self.toggle_play)

        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.setValue(0)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_slider_dragging", True))
        self.seek_slider.sliderReleased.connect(self._on_slider_released)

        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setStyleSheet(
            "color: #94A3B8; font-family: Consolas, monospace; font-size: 11.5px; min-width: 88px;"
        )

        self.meta_lbl = QLabel("")
        self.meta_lbl.setStyleSheet("color: #38BDF8; font-size: 11px; font-weight: 700;")

        ctrl.addWidget(self.play_btn)
        ctrl.addWidget(self.seek_slider, 1)
        ctrl.addWidget(self.time_lbl)
        ctrl.addWidget(self.meta_lbl)
        root.addLayout(ctrl)

    @property
    def current_path(self) -> Path | None:
        return self._video_path

    def set_volume(self, pct: int) -> None:
        if self._qt_audio is not None:
            self._qt_audio.setVolume(max(0.0, min(1.0, pct / 100.0)))

    def load_video(self, video_path: str | Path, *, auto_play: bool = True) -> bool:
        self.stop()
        p = Path(video_path)
        if not p.is_file():
            self._video_path = None
            self.cv_label.clear()
            self.cv_label.setText(f"Không tìm thấy tệp video:\n{p}")
            self.surface_stack.setCurrentIndex(0)
            return False

        self._video_path = p
        self._probe_cv_metadata(p)

        if self._qt_player is not None and self._qt_video_widget is not None:
            self._using_cv_fallback = False
            self.surface_stack.setCurrentWidget(self._qt_video_widget)
            self._qt_player.setSource(QUrl.fromLocalFile(str(p)))
            if auto_play:
                self.play()
            return True

        # OpenCV Direct Embedded Playback
        self._activate_cv_fallback(auto_play=auto_play)
        return True

    def _probe_cv_metadata(self, p: Path) -> None:
        cap = cv2.VideoCapture(str(p))
        if cap.isOpened():
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            self._cv_fps = fps if fps > 1.0 else 24.0
            self._cv_total_frames = max(1, total)
            dur_ms = int((self._cv_total_frames / self._cv_fps) * 1000)
            self.meta_lbl.setText(f"{w}x{h} • {int(round(self._cv_fps))}fps")
            self.time_lbl.setText(f"00:00 / {_fmt_mmss(dur_ms)}")
            ok, frame = cap.read()
            if ok and frame is not None:
                self._render_cv_frame(frame)
            cap.release()

    def _activate_cv_fallback(self, *, auto_play: bool) -> None:
        if self._video_path is None:
            return
        self._using_cv_fallback = True
        self.surface_stack.setCurrentIndex(0)
        if self._cap is not None:
            self._cap.release()
        self._cap = cv2.VideoCapture(str(self._video_path))
        self._cv_cur_frame = 0
        self.seek_slider.setRange(0, max(1, self._cv_total_frames - 1))
        self.seek_slider.setValue(0)
        if auto_play:
            self.play()

    def _on_qt_error(self, *_args) -> None:
        # Automatically switch to OpenCV embedded frame player so playback never fails!
        if self._video_path is not None and not self._using_cv_fallback:
            self._activate_cv_fallback(auto_play=self._is_playing)

    def play(self) -> None:
        if self._video_path is None:
            return
        self._is_playing = True
        self._sync_play_icon()
        if not self._using_cv_fallback and self._qt_player is not None:
            if self._qt_player.duration() > 0 and self._qt_player.position() >= self._qt_player.duration() - 80:
                self._qt_player.setPosition(0)
            self._qt_player.play()
        else:
            if self._cap is None or not self._cap.isOpened():
                self._cap = cv2.VideoCapture(str(self._video_path))
            if self._cv_cur_frame >= self._cv_total_frames - 1:
                self._cv_cur_frame = 0
                self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            interval_ms = max(15, int(round(1000.0 / max(12.0, self._cv_fps))))
            self._cv_timer.start(interval_ms)

    def pause(self) -> None:
        self._is_playing = False
        self._sync_play_icon()
        self._cv_timer.stop()
        if self._qt_player is not None and not self._using_cv_fallback:
            self._qt_player.pause()

    def stop(self) -> None:
        self._is_playing = False
        self._sync_play_icon()
        self._cv_timer.stop()
        if self._qt_player is not None:
            try:
                self._qt_player.stop()
            except Exception:
                pass
        if self._cap is not None:
            self._cap.release()
            self._cap = None

    def toggle_play(self) -> None:
        if self._is_playing:
            self.pause()
        else:
            self.play()

    def _sync_play_icon(self) -> None:
        self.play_btn.setIcon(svg_icon("pause" if self._is_playing else "play", "#FFFFFF", 14))
        self.play_btn.setObjectName("BtnWarning" if self._is_playing else "BtnSuccess")
        self.play_btn.style().unpolish(self.play_btn)
        self.play_btn.style().polish(self.play_btn)

    def _on_qt_pos_changed(self, pos_ms: int) -> None:
        if self._using_cv_fallback or self._qt_player is None:
            return
        dur_ms = max(1, int(self._qt_player.duration() or 1))
        if not self._slider_dragging:
            self.seek_slider.setRange(0, dur_ms)
            self.seek_slider.setValue(pos_ms)
        self.time_lbl.setText(f"{_fmt_mmss(pos_ms)} / {_fmt_mmss(dur_ms)}")

    def _on_qt_dur_changed(self, dur_ms: int) -> None:
        if not self._using_cv_fallback and dur_ms > 0:
            self.seek_slider.setRange(0, int(dur_ms))

    def _on_qt_state_changed(self, state) -> None:
        if self._using_cv_fallback or self._qt_player is None:
            return
        # QMediaPlayer.PlaybackState.PlayingState == 1
        playing = int(getattr(state, "value", state)) == 1
        if self._is_playing != playing:
            self._is_playing = playing
            self._sync_play_icon()

    def _on_slider_released(self) -> None:
        self._slider_dragging = False
        val = self.seek_slider.value()
        if not self._using_cv_fallback and self._qt_player is not None:
            self._qt_player.setPosition(val)
        elif self._cap is not None and self._cap.isOpened():
            self._cv_cur_frame = val
            self._cap.set(cv2.CAP_PROP_POS_FRAMES, float(val))
            ok, frame = self._cap.read()
            if ok and frame is not None:
                self._render_cv_frame(frame)

    def _on_cv_tick(self) -> None:
        if self._cap is None or not self._cap.isOpened():
            self.pause()
            return
        ok, frame = self._cap.read()
        if not ok or frame is None:
            self.pause()
            return
        self._cv_cur_frame += 1
        self._render_cv_frame(frame)
        if not self._slider_dragging:
            self.seek_slider.setValue(min(self._cv_cur_frame, self.seek_slider.maximum()))
        cur_ms = int((self._cv_cur_frame / self._cv_fps) * 1000)
        tot_ms = int((self._cv_total_frames / self._cv_fps) * 1000)
        self.time_lbl.setText(f"{_fmt_mmss(cur_ms)} / {_fmt_mmss(tot_ms)}")

    def _render_cv_frame(self, bgr_frame) -> None:
        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()
        pix = QPixmap.fromImage(qimg)
        target_w = max(320, self.cv_label.width() - 4)
        target_h = max(180, self.cv_label.height() - 4)
        self.cv_label.setPixmap(
            pix.scaled(
                target_w,
                target_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )


class CinemaPlayerDialog(QDialog):
    """Full-size Obsidian Dark Cinema Player modal inside Muse Studio."""

    def __init__(self, video_path: str | Path, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.video_path = Path(video_path).resolve()
        self.setWindowTitle(f"Xem Trực Tiếp • {title}")
        self.resize(980, 640)
        self.setStyleSheet(STUDIO_STYLESHEET)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # File location banner at top of player
        path_bar = QFrame()
        path_bar.setObjectName("SubCard")
        pbl = QHBoxLayout(path_bar)
        pbl.setContentsMargins(12, 8, 12, 8)
        pbl.setSpacing(8)
        ic = QLabel()
        ic.setPixmap(svg_pixmap("film", "#34D399", 16))
        path_lbl = QLabel(f"Tệp đang phát: <b style='color:#F8FAFC;'>{self.video_path}</b>")
        path_lbl.setTextFormat(Qt.TextFormat.RichText)
        path_lbl.setWordWrap(True)
        path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        reveal_btn = icon_btn("Mở Vị Trí Tệp Trên Máy", "folder", variant="teal", icon_color="#22D3EE")
        reveal_btn.clicked.connect(lambda: reveal_in_explorer(self.video_path))

        pbl.addWidget(ic)
        pbl.addWidget(path_lbl, 1)
        pbl.addWidget(reveal_btn)
        root.addWidget(path_bar)

        self.player_core = DualEngineVideoCore(min_height=460, parent=self)
        root.addWidget(self.player_core, 1)

        btm = QHBoxLayout()
        vol_lbl = QLabel("Âm lượng:")
        vol_lbl.setObjectName("MutedText")
        vol_slider = QSlider(Qt.Orientation.Horizontal)
        vol_slider.setRange(0, 100)
        vol_slider.setValue(90)
        vol_slider.setFixedWidth(120)
        vol_slider.valueChanged.connect(self.player_core.set_volume)

        close_btn = icon_btn("Đóng Cửa Sổ Xem", "check", variant="secondary", icon_color="#CBD5E1")
        close_btn.clicked.connect(self.accept)

        btm.addWidget(vol_lbl)
        btm.addWidget(vol_slider)
        btm.addStretch()
        btm.addWidget(close_btn)
        root.addLayout(btm)

        self.player_core.load_video(self.video_path, auto_play=True)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.player_core.stop()
        super().closeEvent(event)
        super().accept()


class EmbeddedVideoDock(QFrame):
    """
    Collapsible in-panel video preview dock embedded directly inside `Xưởng Tạo Video`
    so users watch completed scenes immediately on the same screen without switching tabs.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SubCard")
        self._current_title: str = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        ic = QLabel()
        ic.setPixmap(svg_pixmap("play", "#34D399", 15))
        self.title_lbl = QLabel("Trình Xem Nhanh Trực Tiếp Trong Phần Mềm")
        self.title_lbl.setStyleSheet("color: #F8FAFC; font-size: 12.5px; font-weight: 700;")

        self.path_lbl = QLabel("")
        self.path_lbl.setStyleSheet("color: #38BDF8; font-size: 11px;")
        self.path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.reveal_btn = icon_btn("Mở Vị Trí Tệp", "folder", variant="teal", icon_color="#22D3EE")
        self.reveal_btn.clicked.connect(self._reveal_current)

        self.expand_btn = icon_btn("Phóng To", "external", variant="primary")
        self.expand_btn.clicked.connect(self._open_fullscreen_modal)

        self.hide_btn = QPushButton("Ẩn Khung Xem")
        self.hide_btn.setObjectName("BtnSecondary")
        self.hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide_btn.clicked.connect(self.hide_dock)

        hdr.addWidget(ic)
        hdr.addWidget(self.title_lbl)
        hdr.addWidget(self.path_lbl, 1)
        hdr.addWidget(self.reveal_btn)
        hdr.addWidget(self.expand_btn)
        hdr.addWidget(self.hide_btn)
        lay.addLayout(hdr)

        self.player_core = DualEngineVideoCore(min_height=205, parent=self)
        lay.addWidget(self.player_core)

        self.setVisible(False)

    def play_file(self, video_path: str | Path, title: str, *, auto_play: bool = True) -> None:
        p = Path(video_path).resolve()
        self._current_title = title
        self.title_lbl.setText(f"Đang xem: {title}")
        self.path_lbl.setText(f"({p})")
        self.path_lbl.setToolTip(str(p))
        self.setVisible(True)
        self.player_core.load_video(p, auto_play=auto_play)

    def hide_dock(self) -> None:
        self.player_core.stop()
        self.setVisible(False)

    def _reveal_current(self) -> None:
        if self.player_core.current_path is not None:
            reveal_in_explorer(self.player_core.current_path)

    def _open_fullscreen_modal(self) -> None:
        if self.player_core.current_path is not None:
            self.player_core.pause()
            CinemaPlayerDialog(
                self.player_core.current_path,
                self._current_title or self.player_core.current_path.name,
                self,
            ).exec()
