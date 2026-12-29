from __future__ import annotations

import asyncio
import logging
import math
import re
import shutil
import subprocess
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from sqlmodel import select

from core.config import StudioConfig
from core.database import Database, Job, utc_now
from core.hardware_probe import (
    evaluate_hardware_capabilities,
    macos_videotoolbox_encoder_args,
)
from engine.audio_ops import AudioOps, VoiceTrackResult
from engine.capcut_exporter import CapCutSceneInput, export_capcut_desktop_draft
from engine.subtitle_ops import (
    TimelineSubtitleSegment,
    write_karaoke_ass_subtitles,
    write_srt_subtitles,
)

logger = logging.getLogger("muse_studio.video_ops")

TRANSITION_CATALOG: dict[str, str] = {
    "fade": "Chuyển cảnh: Mờ dần cổ điển (Fade)",
    "fadeblack": "Chuyển cảnh: Chớp đen điện ảnh (Dip to Black)",
    "dissolve": "Chuyển cảnh: Tan biến phim nhựa (Dissolve)",
    "wipeleft": "Chuyển cảnh: Quét ngang trái (Wipe Left)",
    "wiperight": "Chuyển cảnh: Quét ngang phải (Wipe Right)",
    "slideup": "Chuyển cảnh: Trượt cuốn dọc TikTok (Slide Up)",
    "slidedown": "Chuyển cảnh: Trượt xuống (Slide Down)",
    "smoothleft": "Chuyển cảnh: Lướt mượt ngang (Smooth Pan)",
    "circleopen": "Chuyển cảnh: Mở tâm vòng tròn (Circle Open)",
    "radial": "Chuyển cảnh: Quét tia đồng hồ (Radial)",
    "pixelize": "Chuyển cảnh: Hạt kỹ thuật số (Pixelize)",
    "random_dynamic": "Chuyển cảnh: Đảo tự động theo nhịp phim (Montage)",
}

_DYNAMIC_TRANSITION_CYCLE: tuple[str, ...] = (
    "fade",
    "smoothleft",
    "fadeblack",
    "slideup",
    "dissolve",
    "wipeleft",
    "circleopen",
)

COLOR_GRADE_CATALOG: dict[str, str] = {
    "bt709_clean": "Màu phim: Chuẩn phát sóng BT.709 gốc",
    "kodak_35mm_grain": "Màu phim: Phim nhựa Kodak 35mm + Hạt mịn (Che nhựa AI)",
    "hollywood_teal_orange": "Màu phim: Điện ảnh Hollywood (Teal & Orange)",
    "wong_kar_wai_neon": "Màu phim: Đêm Neon Hồng Kông (Wong Kar-wai)",
    "bleach_bypass_gritty": "Màu phim: Tương phản hành động (Bleach Bypass)",
    "commercial_vibrant_hdr": "Màu phim: Thương mại sắc nét rực rỡ (Commercial HDR)",
}

COLOR_GRADE_FILTERS: dict[str, str] = {
    "bt709_clean": "",
    "kodak_35mm_grain": "eq=contrast=1.05:saturation=1.06:gamma_r=1.03:gamma_b=0.97,noise=alls=5:allf=t+u",
    "hollywood_teal_orange": "colorbalance=rs=0.05:gs=-0.02:bs=0.08:rh=0.08:gh=0.02:bh=-0.06,eq=contrast=1.08:saturation=1.12",
    "wong_kar_wai_neon": "colorbalance=rs=0.04:gs=0.06:bs=0.02:rh=0.10:gh=0.04:bh=-0.05,eq=contrast=1.12:saturation=1.22,noise=alls=4:allf=t+u",
    "bleach_bypass_gritty": "eq=contrast=1.22:saturation=0.68:brightness=-0.02,noise=alls=6:allf=t+u",
    "commercial_vibrant_hdr": "eq=contrast=1.07:saturation=1.18:brightness=0.015,unsharp=5:5:0.45:5:5:0.0",
}

BT709_COLOR_ARGS: tuple[str, ...] = (
    "-colorspace",
    "bt709",
    "-color_primaries",
    "bt709",
    "-color_trc",
    "bt709",
)


@dataclass
class SharpFrameResult:
    image_path: Path
    frame_index: int
    laplacian_variance: float
    scanned_frames: int


@dataclass
class ClipProbeInfo:
    path: Path
    duration_sec: float
    has_audio: bool


class VideoOps:
    """
    Commercial Media & Post-Production Pipeline for Muse Automation Studio:
      - [04] Per-scene AI Voiceover duration matching & audio muxing
      - [05] Dynamic Karaoke `.ass` subtitle burn-in + `.srt` sidecar export
      - [06] Smart 16:9 ↔ 9:16 Face-Tracking Reframe + Brand Watermark Logo + Intro/Outro
      - [07] Procedural/Custom Ambient SFX + FFmpeg Sidechain Auto-Ducking BGM
      - [08] OpenCV Smart Anti-Glitch Tail Trim + Timeline Scene Reordering
      - [12] Contextual B-Roll cutaway interleaving over continuous narration
      - [13] 1-Click CapCut Desktop (`draft_content.json`) project export
      - Auto-Chain OpenCV Variance-of-Laplacian sharpest tail frame selection
    """

    def __init__(
        self,
        config: StudioConfig,
        db: Database | None = None,
        audio_ops: AudioOps | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.audio_ops = audio_ops or AudioOps(config)

    def resolve_ffmpeg_bin(self) -> str:
        if hasattr(self.config, "resolve_executable"):
            hit = self.config.resolve_executable(self.config.video.ffmpeg_bin, "ffmpeg")
            if hit is not None:
                return str(hit)
        configured = self.config.resolve_path(self.config.video.ffmpeg_bin)
        if configured.exists():
            return str(configured)
        found = shutil.which("ffmpeg")
        if found:
            return found
        raise FileNotFoundError(
            f"FFmpeg executable not found at {configured} or in system PATH"
        )

    def _video_encoder_args(self) -> list[str]:
        if self.config.video.prefer_nvenc:
            hw = evaluate_hardware_capabilities(self.config)
            if hw.has_nvenc:
                if sys.platform == "darwin":
                    return macos_videotoolbox_encoder_args(quality=68, bitrate="8M")
                return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "21"]
        return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "21"]

    @staticmethod
    def _replace_hw_encoder_with_libx264(cmd: list[str]) -> list[str] | None:
        if "h264_videotoolbox" not in cmd and "h264_nvenc" not in cmd:
            return None
        out: list[str] = []
        i = 0
        replaced = False
        hw_opts = {"-q:v", "-b:v", "-allow_sw", "-preset", "-cq"}
        while i < len(cmd):
            if cmd[i] == "-c:v" and i + 1 < len(cmd) and cmd[i + 1] in ("h264_videotoolbox", "h264_nvenc"):
                out.extend(["-c:v", "libx264", "-preset", "ultrafast", "-crf", "21"])
                replaced = True
                i += 2
                while i + 1 < len(cmd) and cmd[i] in hw_opts:
                    i += 2
                continue
            out.append(cmd[i])
            i += 1
        return out if replaced else None

    async def _run_ffmpeg_encode(self, cmd: list[str], output_file: Path) -> tuple[int, bytes]:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            creationflags=creationflags,
        )
        _, stderr_b = await proc.communicate()
        if proc.returncode == 0 and output_file.exists() and output_file.stat().st_size > 0:
            return 0, stderr_b

        sw_cmd = self._replace_hw_encoder_with_libx264(cmd)
        if sw_cmd is not None:
            logger.warning(
                "Hardware video encoder failed (exit %s); retrying with CPU libx264 fallback for %s",
                proc.returncode,
                output_file.name,
            )
            output_file.unlink(missing_ok=True)
            proc2 = await asyncio.create_subprocess_exec(
                *sw_cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                creationflags=creationflags,
            )
            _, stderr_b2 = await proc2.communicate()
            return int(proc2.returncode or 0), stderr_b2

        return int(proc.returncode or 1), stderr_b

    # ------------------------------------------------------------------
    # [08] Timeline Reordering & Smart Anti-Glitch Tail Trimming
    # ------------------------------------------------------------------
    def reorder_project_scene(self, job_id: int, delta: int) -> bool:
        """Swap `job_id`'s `scene_order` up (`delta=-1`) or down (`delta=+1`) within its project."""
        if self.db is None or delta == 0:
            return False
        with self.db.session() as sess:
            target = sess.get(Job, job_id)
            if target is None:
                return False
            siblings = sess.exec(
                select(Job)
                .where(Job.project_name == target.project_name)
                .order_by(Job.scene_order, Job.id)
            ).all()
            ids = [s.id for s in siblings]
            if job_id not in ids:
                return False
            pos = ids.index(job_id)
            swap_pos = pos + (-1 if delta < 0 else 1)
            if swap_pos < 0 or swap_pos >= len(siblings):
                return False

            neighbor = siblings[swap_pos]
            target.scene_order, neighbor.scene_order = neighbor.scene_order, target.scene_order
            if target.scene_order == neighbor.scene_order:
                for idx, item in enumerate(siblings, start=1):
                    item.scene_order = idx
                target.scene_order, neighbor.scene_order = neighbor.scene_order, target.scene_order

            target.updated_at = utc_now()
            neighbor.updated_at = utc_now()
            sess.add(target)
            sess.add(neighbor)
            sess.commit()
            return True

    async def smart_trim_tail_glitch(self, video_path: str | Path) -> Path:
        """
        Feature [08]: Inspect the tail of a generated AI clip for sudden blur collapse
        (< 38% of clip median sharpness) or violent pixel glitch spikes (`absdiff > 68`).
        Trims off corrupted tail frames cleanly via FFmpeg when detected.
        """
        src = Path(video_path)
        if not src.exists():
            return src

        def _detect_trim_sec() -> float | None:
            cap = cv2.VideoCapture(str(src))
            if not cap.isOpened():
                return None
            try:
                fps = float(cap.get(cv2.CAP_PROP_FPS) or self.config.video.default_fps or 24.0)
                grays: list[np.ndarray] = []
                laps: list[float] = []
                while True:
                    ok, frm = cap.read()
                    if not ok or frm is None:
                        break
                    small = cv2.resize(frm, (320, 180))
                    g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                    grays.append(g)
                    laps.append(float(cv2.Laplacian(g, cv2.CV_64F).var()))
            finally:
                cap.release()

            total = len(grays)
            if total < 16 or fps <= 0:
                return None

            body_median_lap = float(np.median(laps[: max(8, total - 8)]))
            if body_median_lap < 5.0:
                return None

            cut_idx = total
            # Scan backward across last 10 frames for collapsed sharpness or glitch flash
            min_keep = max(10, int(total * 0.65))
            for idx in range(total - 1, min_keep, -1):
                jump = float(np.mean(cv2.absdiff(grays[idx], grays[idx - 1])))
                blur_drop = laps[idx] < (body_median_lap * 0.35)
                if jump > 68.0 or blur_drop:
                    cut_idx = idx
                else:
                    break

            if cut_idx >= total - 1:
                return None
            return round(cut_idx / fps, 3)

        trim_to_sec = await asyncio.to_thread(_detect_trim_sec)
        if trim_to_sec is None or trim_to_sec < 0.4:
            return src

        ffmpeg_exe = self.resolve_ffmpeg_bin()
        trimmed = src.with_name(f"{src.stem}_clean.mp4")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        proc = await asyncio.create_subprocess_exec(
            ffmpeg_exe,
            "-y",
            "-hide_banner",
            "-i",
            str(src),
            "-t",
            f"{trim_to_sec:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            str(trimmed),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=creationflags,
        )
        await proc.communicate()
        if proc.returncode == 0 and trimmed.exists() and trimmed.stat().st_size > 1024:
            trimmed.replace(src)
            logger.info("Smart Anti-Glitch Trim cleaned tail of %s to %.2fs", src.name, trim_to_sec)
        else:
            trimmed.unlink(missing_ok=True)
        return src

    # ------------------------------------------------------------------
    # [06] OpenCV Face-Tracking Center Detection for 16:9 -> 9:16 Reframe
    # ------------------------------------------------------------------
    def detect_subject_center_x_ratio(self, video_path: str | Path) -> float:
        """
        Return normalized horizontal subject center `0.0 .. 1.0` (default `0.5`) using
        OpenCV Haar Face Detection across sampled frames, falling back to edge-saliency centroid.
        """
        p = Path(video_path)
        if not p.exists():
            return 0.5
        cap = cv2.VideoCapture(str(p))
        if not cap.isOpened():
            return 0.5

        cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        detector = cv2.CascadeClassifier(str(cascade_path)) if cascade_path.exists() else None
        centers: list[float] = []
        saliency_centers: list[float] = []

        try:
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            step = max(1, total // 6) if total > 6 else 1
            idx = 0
            while len(saliency_centers) < 6:
                if total > 6:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, float(min(total - 1, idx * step)))
                ok, frm = cap.read()
                if not ok or frm is None:
                    break
                idx += 1
                h, w = frm.shape[:2]
                if w <= 0:
                    continue
                gray = cv2.cvtColor(frm, cv2.COLOR_BGR2GRAY)
                if detector is not None and not detector.empty():
                    faces = detector.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4, minSize=(32, 32))
                    if len(faces) > 0:
                        # Pick largest detected face
                        fx, _fy, fw, fh = max(faces, key=lambda r: r[2] * r[3])
                        centers.append(float(fx + fw * 0.5) / float(w))

                # Edge saliency fallback
                edges = np.abs(cv2.Laplacian(gray, cv2.CV_32F))
                col_energy = edges.sum(axis=0)
                total_e = float(col_energy.sum())
                if total_e > 1e-3:
                    xs = np.arange(w, dtype=np.float32)
                    cx = float((col_energy * xs).sum() / total_e) / float(w)
                    saliency_centers.append(cx)
        finally:
            cap.release()

        if centers:
            return float(np.clip(np.median(centers), 0.15, 0.85))
        if saliency_centers:
            return float(np.clip(np.median(saliency_centers), 0.2, 0.8))
        return 0.5

    # ------------------------------------------------------------------
    # 1. OpenCV Anti-Blur Sharpest Frame Selection (Last N Frames)
    # ------------------------------------------------------------------
    def analyze_sharpest_tail_frame(
        self,
        video_path: str | Path,
        output_image_path: str | Path,
        tail_frames: int | None = None,
    ) -> SharpFrameResult:
        src = Path(video_path)
        if not src.exists():
            raise FileNotFoundError(f"Source video not found: {src}")

        window = max(1, int(tail_frames or self.config.video.chain_tail_frames))
        cap = cv2.VideoCapture(str(src))
        if not cap.isOpened():
            raise RuntimeError(f"OpenCV failed to open video: {src}")

        try:
            reported_total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            start_idx = 0
            if reported_total > 300:
                seek_target = max(0, reported_total - window - 10)
                if cap.set(cv2.CAP_PROP_POS_FRAMES, float(seek_target)):
                    start_idx = seek_target

            ring: deque[tuple[int, np.ndarray]] = deque(maxlen=window)
            idx = start_idx
            while True:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                ring.append((idx, frame))
                idx += 1
        finally:
            cap.release()

        if not ring:
            raise RuntimeError(f"No decodable video frames found in {src}")

        best_idx = -1
        best_score = -1.0
        best_frame: np.ndarray | None = None

        for frame_idx, bgr in ring:
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            score = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            if score > best_score:
                best_score = score
                best_idx = frame_idx
                best_frame = bgr

        assert best_frame is not None
        dest = Path(output_image_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        ext = dest.suffix.lower() if dest.suffix else ".png"
        if ext not in (".png", ".jpg", ".jpeg", ".webp"):
            ext = ".png"
        ok_enc, enc_buf = cv2.imencode(ext, best_frame)
        if not ok_enc:
            raise RuntimeError(f"Failed to write extracted sharp frame to {dest}")
        dest.write_bytes(enc_buf.tobytes())

        logger.info(
            "Extracted sharpest frame #%d (Laplacian var=%.2f across %d tail frames) -> %s",
            best_idx,
            best_score,
            len(ring),
            dest,
        )
        return SharpFrameResult(
            image_path=dest,
            frame_index=best_idx,
            laplacian_variance=best_score,
            scanned_frames=len(ring),
        )

    def extract_sharpest_tail_frame(
        self,
        video_path: str | Path,
        output_image_path: str | Path,
        tail_frames: int | None = None,
    ) -> Path:
        return self.analyze_sharpest_tail_frame(video_path, output_image_path, tail_frames).image_path

    # ------------------------------------------------------------------
    # 2. Probe Media & Full Post-Production Master Export
    # ------------------------------------------------------------------
    def probe_clip(self, clip_path: str | Path) -> ClipProbeInfo:
        p = Path(clip_path)
        if not p.exists():
            raise FileNotFoundError(f"Media file not found: {p}")

        ffmpeg_exe = self.resolve_ffmpeg_bin()
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        proc = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-i", str(p)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
            check=False,
        )
        stderr_text = proc.stderr.decode("utf-8", errors="replace")
        has_audio = bool(re.search(r"Stream #\d+:\d+.*Audio:", stderr_text))

        duration = 0.0
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr_text)
        if m:
            hrs, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3))
            duration = hrs * 3600.0 + mins * 60.0 + secs

        if duration <= 0.0:
            cap = cv2.VideoCapture(str(p))
            try:
                fps = float(cap.get(cv2.CAP_PROP_FPS) or self.config.video.default_fps or 24.0)
                cnt = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
                if fps > 0 and cnt > 0:
                    duration = cnt / fps
            finally:
                cap.release()

        return ClipProbeInfo(
            path=p,
            duration_sec=max(0.1, duration),
            has_audio=has_audio,
        )

    async def prepare_scene_packaged_clip(
        self,
        job: Job,
        work_dir: Path,
        *,
        target_w: int,
        target_h: int,
        target_fps: int,
        aspect_mode: str,
    ) -> tuple[Path, float, VoiceTrackResult | None]:
        """
        Package an individual completed scene with:
          - [04] Synthesized AI Voiceover + automatic video time-stretch/pacing match
          - [07] Ambient SFX mixed under voiceover
          - [06] Aspect Ratio framing (`16:9`, `9:16_face` face-tracked crop, or `9:16_blur` blurred backdrop)
        """
        assert job.output_path is not None
        raw_clip = Path(job.output_path)
        probe_v = await asyncio.to_thread(self.probe_clip, raw_clip)

        voice_res: VoiceTrackResult | None = None
        if job.narration_text and job.narration_text.strip():
            if job.voice_audio_path and Path(job.voice_audio_path).exists():
                existing_vo = Path(job.voice_audio_path)
                vo_dur = (await asyncio.to_thread(self.probe_clip, existing_vo)).duration_sec
                from engine.audio_ops import _heuristic_word_timings

                voice_res = VoiceTrackResult(
                    audio_path=existing_vo,
                    duration_sec=vo_dur,
                    word_timings=_heuristic_word_timings(job.narration_text, vo_dur),
                    provider_used="cached",
                )
            else:
                voice_dest = work_dir / f"scene_{job.scene_order:03d}_voice"
                voice_res = await self.audio_ops.synthesize_voiceover(
                    job.narration_text,
                    voice_dest,
                    voice_id=job.voice_id or self.config.ai.default_voice,
                    probe_duration_fn=lambda ap: self.probe_clip(ap).duration_sec,
                )
                if self.db is not None and job.id is not None:
                    with self.db.session() as sess:
                        db_j = sess.get(Job, job.id)
                        if db_j is not None:
                            db_j.voice_audio_path = str(voice_res.audio_path)
                            sess.add(db_j)
                            sess.commit()

        sfx_file = self.audio_ops.ensure_sfx_file(job.sfx_tag)

        # Target scene duration matches voiceover length (if longer) so narration never gets cut off!
        target_dur = probe_v.duration_sec
        if voice_res is not None and voice_res.duration_sec > 0.2:
            target_dur = max(probe_v.duration_sec, voice_res.duration_sec + 0.15)

        # Fast-path: no voiceover, no SFX, standard 16:9 -> return original clip directly for merge_clips
        if voice_res is None and sfx_file is None and aspect_mode == "16:9":
            return raw_clip, probe_v.duration_sec, None

        ffmpeg_exe = self.resolve_ffmpeg_bin()
        packaged = work_dir / f"scene_{job.scene_order:03d}_packaged.mp4"

        # Compute framing filter
        if aspect_mode == "9:16_face" and target_h > target_w:
            cx = await asyncio.to_thread(self.detect_subject_center_x_ratio, raw_clip)
            v_filter = (
                f"[0:v]scale=-2:{target_h}:flags=lanczos,"
                f"crop={target_w}:{target_h}:'clip((iw-{target_w})*{cx:.3f},0,iw-{target_w})':0,"
                f"setsar=1,fps={target_fps},format=yuv420p"
            )
        elif aspect_mode == "9:16_blur" and target_h > target_w:
            v_filter = (
                f"[0:v]split=2[bg][fg];"
                f"[bg]scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
                f"crop={target_w}:{target_h},boxblur=20:5[bgb];"
                f"[fg]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease[fgs];"
                f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1,fps={target_fps},format=yuv420p"
            )
        else:
            v_filter = (
                f"[0:v]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
                f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={target_fps},format=yuv420p"
            )

        # Stretch video smoothly with setpts if voiceover is longer than raw video clip
        stretch = target_dur / max(0.1, probe_v.duration_sec)
        if stretch > 1.03:
            v_filter += f",setpts={stretch:.4f}*PTS"
        v_filter += "[vout]"

        cmd = [ffmpeg_exe, "-y", "-hide_banner", "-i", str(raw_clip)]
        filter_parts = [v_filter]
        audio_inputs_labels: list[str] = []
        next_idx = 1

        if probe_v.has_audio and voice_res is None:
            filter_parts.append(f"[0:a]aresample=48000,aformat=channel_layouts=stereo[a_orig]")
            audio_inputs_labels.append("[a_orig]")

        if voice_res is not None:
            cmd.extend(["-i", str(voice_res.audio_path)])
            filter_parts.append(
                f"[{next_idx}:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={target_dur:.3f}[a_vo]"
            )
            audio_inputs_labels.append("[a_vo]")
            next_idx += 1

        if sfx_file is not None:
            cmd.extend(["-stream_loop", "-1", "-i", str(sfx_file)])
            sfx_vol = 0.22 if voice_res is not None else 0.45
            filter_parts.append(
                f"[{next_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"atrim=0:{target_dur:.3f},volume={sfx_vol:.2f}[a_sfx]"
            )
            audio_inputs_labels.append("[a_sfx]")
            next_idx += 1

        if not audio_inputs_labels:
            # Generate silent stereo track so all packaged clips have uniform audio streams for acrossfade
            filter_parts.append(
                f"anullsrc=channel_layout=stereo:sample_rate=48000,atrim=0:{target_dur:.3f}[aout]"
            )
        elif len(audio_inputs_labels) == 1:
            filter_parts.append(f"{audio_inputs_labels[0]}atrim=0:{target_dur:.3f}[aout]")
        else:
            joined = "".join(audio_inputs_labels)
            filter_parts.append(
                f"{joined}amix=inputs={len(audio_inputs_labels)}:duration=first:dropout_transition=0,"
                f"atrim=0:{target_dur:.3f}[aout]"
            )

        cmd.extend(
            [
                "-filter_complex",
                ";".join(filter_parts),
                "-map",
                "[vout]",
                "-map",
                "[aout]",
                "-t",
                f"{target_dur:.3f}",
                *self._video_encoder_args(),
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                str(packaged),
            ]
        )

        rc, stderr_b = await self._run_ffmpeg_encode(cmd, packaged)
        if rc != 0 or not packaged.exists():
            err = stderr_b.decode("utf-8", errors="replace")[-600:]
            raise RuntimeError(f"Scene packaging failed for Scene {job.scene_order}: {err}")

        actual_dur = (await asyncio.to_thread(self.probe_clip, packaged)).duration_sec
        return packaged, actual_dur, voice_res

    def _collect_ordered_project_jobs(self, project_name: str) -> list[Job]:
        if self.db is None:
            raise RuntimeError("Database instance required")
        with self.db.session() as sess:
            jobs = sess.exec(
                select(Job)
                .where(Job.project_name == project_name, Job.status == "done")
                .order_by(Job.scene_order, Job.id)
            ).all()
        by_scene: dict[int, Job] = {}
        for j in jobs:
            if j.output_path and Path(j.output_path).exists():
                prev = by_scene.get(j.scene_order)
                if prev is None or j.updated_at >= prev.updated_at:
                    by_scene[j.scene_order] = j
        return [by_scene[s] for s in sorted(by_scene)]

    async def export_project_to_capcut(
        self,
        project_name: str,
        *,
        bgm_path: str | Path | None = None,
        aspect_mode: str | None = None,
        also_copy_to_local_capcut: bool = False,
    ) -> Path:
        """Feature [13]: Export completed project scenes + voiceovers + captions into CapCut PC draft."""
        ordered_jobs = self._collect_ordered_project_jobs(project_name)
        if not ordered_jobs:
            raise ValueError(f"Project '{project_name}' chưa có scene nào hoàn tất để xuất sang CapCut")

        mode = aspect_mode or self.config.video.aspect_mode or "16:9"
        is_vert = mode.startswith("9:16")
        w = 720 if is_vert else self.config.video.default_width
        h = 1280 if is_vert else self.config.video.default_height

        safe_proj = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in project_name)
        proj_dir = self.config.outputs_dir / safe_proj
        work_dir = proj_dir / "_postprod"
        work_dir.mkdir(parents=True, exist_ok=True)

        cc_scenes: list[CapCutSceneInput] = []
        for j in ordered_jobs:
            assert j.output_path is not None
            vp = Path(j.output_path)
            v_dur = (await asyncio.to_thread(self.probe_clip, vp)).duration_sec
            voice_p: Path | None = Path(j.voice_audio_path) if (j.voice_audio_path and Path(j.voice_audio_path).exists()) else None
            vo_dur = 0.0
            if voice_p is None and j.narration_text and j.narration_text.strip():
                vres = await self.audio_ops.synthesize_voiceover(
                    j.narration_text,
                    work_dir / f"scene_{j.scene_order:03d}_voice",
                    voice_id=j.voice_id or self.config.ai.default_voice,
                    probe_duration_fn=lambda ap: self.probe_clip(ap).duration_sec,
                )
                voice_p = vres.audio_path
                vo_dur = vres.duration_sec
            elif voice_p is not None:
                vo_dur = (await asyncio.to_thread(self.probe_clip, voice_p)).duration_sec

            cc_scenes.append(
                CapCutSceneInput(
                    scene_order=j.scene_order,
                    video_path=vp,
                    video_duration_sec=v_dur,
                    voice_path=voice_p,
                    voice_duration_sec=vo_dur,
                    caption_text=j.narration_text or "",
                )
            )

        return export_capcut_desktop_draft(
            project_name=project_name,
            scenes=cc_scenes,
            output_parent_dir=proj_dir,
            bgm_path=bgm_path,
            width=w,
            height=h,
            fps=self.config.video.default_fps,
            also_copy_to_local_capcut=also_copy_to_local_capcut,
        )

    async def merge_project_videos(
        self,
        project_name: str,
        *,
        output_path: str | Path | None = None,
        crossfade_sec: float | None = None,
        bgm_path: str | Path | None = None,
        width: int | None = None,
        height: int | None = None,
        fps: int | None = None,
        aspect_mode: str | None = None,
        burn_subtitles: bool | None = None,
        auto_duck_bgm: bool | None = None,
        watermark_logo_path: str | Path | None = None,
        transition_style: str = "fade",
        color_grade: str = "bt709_clean",
    ) -> Path:
        """
        Full Commercial Post-Production Master Export for `project_name`:
          - Packages per-scene AI Voiceover (`[04]`), SFX (`[07]`), and 16:9 / 9:16 Face-Track (`[06]`)
          - Merges clips with smooth xfade + Auto-Ducked BGM (`[07]`)
          - Generates & optionally burns Dynamic Karaoke `.ass` captions + saves `.srt` (`[05]`)
          - Applies Brand Kit Logo Watermark + Intro/Outro (`[06]`)
        """
        ordered_jobs = self._collect_ordered_project_jobs(project_name)
        if not ordered_jobs:
            raise ValueError(f"No completed scene video files found for project '{project_name}'")

        eff_aspect = aspect_mode or self.config.video.aspect_mode or "16:9"
        is_vert = eff_aspect.startswith("9:16")
        if width and height:
            target_w, target_h = int(width), int(height)
        elif is_vert:
            target_w = min(self.config.video.default_width, self.config.video.default_height)
            target_h = max(self.config.video.default_width, self.config.video.default_height)
        else:
            target_w = int(self.config.video.default_width)
            target_h = int(self.config.video.default_height)
        target_fps = int(fps or self.config.video.default_fps)

        safe_proj = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in project_name)
        proj_dir = self.config.outputs_dir / safe_proj
        work_dir = proj_dir / "_postprod"
        work_dir.mkdir(parents=True, exist_ok=True)

        target = (
            Path(output_path)
            if output_path is not None
            else (proj_dir / f"{safe_proj}_merged.mp4")
        )

        xfade = (
            float(self.config.video.crossfade_sec)
            if crossfade_sec is None
            else max(0.0, float(crossfade_sec))
        )

        # Package scenes with Voiceover, SFX, and 9:16 Face-Tracking when needed
        clip_paths: list[Path] = []
        subtitle_segments: list[TimelineSubtitleSegment] = []
        has_any_voiceover = False
        timeline_t = 0.0

        for idx, job in enumerate(ordered_jobs):
            pkg_clip, dur, vres = await self.prepare_scene_packaged_clip(
                job,
                work_dir,
                target_w=target_w,
                target_h=target_h,
                target_fps=target_fps,
                aspect_mode=eff_aspect,
            )
            clip_paths.append(pkg_clip)
            if vres is not None:
                has_any_voiceover = True
            caption_txt = (job.narration_text or "").strip()
            if caption_txt:
                subtitle_segments.append(
                    TimelineSubtitleSegment(
                        scene_order=job.scene_order,
                        start_sec=max(0.0, timeline_t),
                        end_sec=max(0.2, timeline_t + dur),
                        text=caption_txt,
                        words=vres.word_timings if vres else [],
                    )
                )
            overlap = xfade if (len(ordered_jobs) > 1 and idx < len(ordered_jobs) - 1 and dur > xfade * 2.2) else 0.0
            timeline_t += max(0.1, dur - overlap)

        # Prepend / Append Brand Intro & Outro if configured and existing
        intro_p = Path(self.config.video.intro_video_path) if self.config.video.intro_video_path else None
        outro_p = Path(self.config.video.outro_video_path) if self.config.video.outro_video_path else None
        if intro_p and intro_p.exists():
            intro_dur = (await asyncio.to_thread(self.probe_clip, intro_p)).duration_sec
            for seg in subtitle_segments:
                seg.start_sec += max(0.0, intro_dur - xfade)
                seg.end_sec += max(0.0, intro_dur - xfade)
            clip_paths.insert(0, intro_p)
        if outro_p and outro_p.exists():
            clip_paths.append(outro_p)

        ass_file: Path | None = None
        do_burn_subs = self.config.video.burn_karaoke_captions if burn_subtitles is None else burn_subtitles
        if subtitle_segments:
            write_srt_subtitles(subtitle_segments, target.with_suffix(".srt"))
            ass_candidate = write_karaoke_ass_subtitles(
                subtitle_segments,
                work_dir / f"{safe_proj}_karaoke.ass",
                width=target_w,
                height=target_h,
            )
            if do_burn_subs:
                ass_file = ass_candidate

        logo_raw = watermark_logo_path if watermark_logo_path is not None else self.config.video.watermark_logo_path
        logo_file = Path(logo_raw) if (logo_raw and Path(logo_raw).exists()) else None
        do_duck = (self.config.video.auto_ducking_bgm if auto_duck_bgm is None else auto_duck_bgm) and has_any_voiceover

        return await self.merge_clips(
            clip_paths=clip_paths,
            output_path=target,
            crossfade_sec=xfade,
            bgm_path=bgm_path,
            width=target_w,
            height=target_h,
            fps=target_fps,
            ass_subtitle_path=ass_file,
            watermark_logo_path=logo_file,
            auto_duck_bgm=do_duck,
            transition_style=transition_style,
            color_grade=color_grade,
        )

    async def merge_clips(
        self,
        clip_paths: list[str | Path],
        output_path: str | Path,
        *,
        crossfade_sec: float | None = None,
        bgm_path: str | Path | None = None,
        width: int | None = None,
        height: int | None = None,
        fps: int | None = None,
        ass_subtitle_path: str | Path | None = None,
        watermark_logo_path: str | Path | None = None,
        auto_duck_bgm: bool = False,
        transition_style: str = "fade",
        color_grade: str = "bt709_clean",
        clip_durations_sec: list[int] | None = None,
    ) -> Path:
        if not clip_paths:
            raise ValueError("clip_paths cannot be empty")

        ffmpeg_exe = self.resolve_ffmpeg_bin()
        probes = await asyncio.to_thread(lambda: [self.probe_clip(p) for p in clip_paths])
        if clip_durations_sec is not None and (
            len(clip_durations_sec) != len(probes) or any(seconds <= 0 for seconds in clip_durations_sec)
        ):
            raise ValueError("Mỗi clip cần một thời lượng lớn hơn 0 giây.")
        durations = clip_durations_sec or [p.duration_sec for p in probes]

        target_w = int(width or self.config.video.default_width)
        target_h = int(height or self.config.video.default_height)
        target_fps = int(fps or self.config.video.default_fps)
        xfade = (
            float(self.config.video.crossfade_sec)
            if crossfade_sec is None
            else max(0.0, float(crossfade_sec))
        )

        min_dur = min(durations)
        if len(probes) < 2:
            xfade = 0.0
        elif xfade > 0 and xfade >= (min_dur * 0.45):
            xfade = round(max(0.0, min_dur * 0.3), 3)

        bgm_file = Path(bgm_path) if bgm_path else None
        if bgm_file is not None and not bgm_file.exists():
            raise FileNotFoundError(f"Background music file not found: {bgm_file}")

        logo_file = Path(watermark_logo_path) if (watermark_logo_path and Path(watermark_logo_path).exists()) else None
        ass_file = Path(ass_subtitle_path) if (ass_subtitle_path and Path(ass_subtitle_path).exists()) else None

        use_input_audio = (
            any(p.has_audio for p in probes) if clip_durations_sec else all(p.has_audio for p in probes)
        )
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)

        cmd: list[str] = [ffmpeg_exe, "-y", "-hide_banner"]
        for p in probes:
            cmd.extend(["-i", str(p.path)])

        next_input_idx = len(probes)
        bgm_input_idx: int | None = None
        if bgm_file is not None:
            bgm_input_idx = next_input_idx
            cmd.extend(["-stream_loop", "-1", "-i", str(bgm_file)])
            next_input_idx += 1

        logo_input_idx: int | None = None
        if logo_file is not None:
            logo_input_idx = next_input_idx
            cmd.extend(["-i", str(logo_file)])
            next_input_idx += 1

        filters: list[str] = []
        for i, p in enumerate(probes):
            seconds = durations[i]
            timing = f"setpts=(PTS-STARTPTS)*{seconds / p.duration_sec:.8f}," if clip_durations_sec else ""
            limit = f"tpad=stop_mode=clone:stop_duration={seconds},trim=duration={seconds}," if clip_durations_sec else ""
            filters.append(
                f"[{i}:v]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
                f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                f"{timing}fps={target_fps},{limit}format=yuv420p,settb=AVTB[v{i}]"
            )

        n = len(probes)
        if n == 1:
            v_out_label = "[v0]"
        elif xfade <= 0.001:
            v_inputs = "".join(f"[v{i}]" for i in range(n))
            filters.append(f"{v_inputs}concat=n={n}:v=1:a=0[vcat]")
            v_out_label = "[vcat]"
        else:
            cum_duration = durations[0]
            prev_label = "[v0]"
            clean_tr = transition_style if transition_style in TRANSITION_CATALOG else "fade"
            for i in range(1, n):
                offset = max(0.01, round(cum_duration - xfade, 3))
                out_lbl = f"[vx{i}]"
                tr_name = (
                    _DYNAMIC_TRANSITION_CYCLE[(i - 1) % len(_DYNAMIC_TRANSITION_CYCLE)]
                    if clean_tr == "random_dynamic"
                    else clean_tr
                )
                filters.append(
                    f"{prev_label}[v{i}]xfade=transition={tr_name}:duration={xfade:.3f}:offset={offset:.3f}{out_lbl}"
                )
                cum_duration = offset + durations[i]
                prev_label = out_lbl
            v_out_label = prev_label

        # Optional Cinema Color Grade LUT & 35mm Analog Film Grain (Reddit r/aifilmmaking anti-plastic AI look)
        grade_expr = COLOR_GRADE_FILTERS.get(color_grade, "")
        if grade_expr:
            filters.append(f"{v_out_label}{grade_expr},format=yuv420p[vgrade]")
            v_out_label = "[vgrade]"

        # [06] Optional Brand Watermark Logo Overlay
        if logo_input_idx is not None:
            pos_map = {
                "top_left": "24:24",
                "top_right": "W-w-24:24",
                "bottom_left": "24:H-h-24",
                "bottom_right": "W-w-24:H-h-24",
            }
            coords = pos_map.get(self.config.video.watermark_position, "W-w-24:24")
            logo_w = max(80, int(target_w * 0.11))
            filters.append(f"[{logo_input_idx}:v]scale={logo_w}:-1,format=rgba[wm]")
            filters.append(f"{v_out_label}[wm]overlay={coords}:format=auto[vwm]")
            v_out_label = "[vwm]"

        # [05] Optional Dynamic Karaoke .ass Subtitle Burn-In
        if ass_file is not None:
            # Escape Windows drive colon `G:/...` -> `G\:/...` for FFmpeg libass filter syntax
            escaped_ass = ass_file.resolve().as_posix().replace(":", "\\:").replace("'", "\\'")
            filters.append(f"{v_out_label}ass='{escaped_ass}'[vsub]")
            v_out_label = "[vsub]"

        # [07] Audio Pipeline with Sidechain Auto-Ducking BGM
        a_out_label: str | None = None
        if use_input_audio:
            audio_inputs = [f"[{i}:a]" for i in range(n)]
            if clip_durations_sec:
                audio_inputs = [f"[a{i}]" for i in range(n)]
                for i, p in enumerate(probes):
                    seconds = durations[i]
                    if not p.has_audio:
                        filters.append(f"anullsrc=r=48000:cl=stereo:d={seconds}[a{i}]")
                        continue
                    speed = p.duration_sec / seconds
                    count = max(1, math.ceil(abs(math.log2(speed))))
                    tempo = ",".join([f"atempo={speed ** (1 / count):.8f}"] * count)
                    filters.append(
                        f"[{i}:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,"
                        f"{tempo},apad,atrim=duration={seconds}[a{i}]"
                    )
            if n == 1:
                clip_audio_lbl = audio_inputs[0]
            elif xfade <= 0.001:
                a_inputs = "".join(audio_inputs)
                filters.append(f"{a_inputs}concat=n={n}:v=0:a=1[acat]")
                clip_audio_lbl = "[acat]"
            else:
                prev_a = audio_inputs[0]
                for i in range(1, n):
                    out_a = f"[ax{i}]"
                    filters.append(f"{prev_a}{audio_inputs[i]}acrossfade=d={xfade:.3f}{out_a}")
                    prev_a = out_a
                clip_audio_lbl = prev_a

            if bgm_input_idx is not None:
                if auto_duck_bgm:
                    # True sidechain auto-ducking: voice track ducks BGM automatically when speaking!
                    filters.append(f"{clip_audio_lbl}asplit=2[vo_main][vo_sc]")
                    filters.append(
                        f"[{bgm_input_idx}:a]volume=0.40,aresample=48000,aformat=channel_layouts=stereo[bgm_pre]"
                    )
                    filters.append(
                        "[bgm_pre][vo_sc]sidechaincompress=threshold=0.03:ratio=7:attack=18:release=320[bgm_ducked]"
                    )
                    filters.append(
                        "[vo_main][bgm_ducked]amix=inputs=2:duration=first:weights='1 1':normalize=0[amixed]"
                    )
                else:
                    filters.append(
                        f"{clip_audio_lbl}[{bgm_input_idx}:a]amix=inputs=2:duration=first:weights='1 0.32'[amixed]"
                    )
                a_out_label = "[amixed]"
            else:
                a_out_label = clip_audio_lbl
        elif bgm_input_idx is not None:
            a_out_label = f"{bgm_input_idx}:a:0"

        filter_complex = ";".join(filters)
        cmd.extend(["-filter_complex", filter_complex, "-map", v_out_label])

        if a_out_label is not None:
            cmd.extend(["-map", a_out_label, "-c:a", "aac", "-b:a", "192k"])
            if bgm_input_idx is not None and not use_input_audio:
                cmd.append("-shortest")
        else:
            cmd.append("-an")

        cmd.extend(
            [
                *self._video_encoder_args(),
                "-pix_fmt",
                "yuv420p",
                *BT709_COLOR_ARGS,
                "-movflags",
                "+faststart",
                str(dest),
            ]
        )

        rc, stderr_bytes = await self._run_ffmpeg_encode(cmd, dest)
        if rc != 0 or not dest.exists():
            err_tail = stderr_bytes.decode("utf-8", errors="replace")[-800:]
            raise RuntimeError(f"FFmpeg merge failed (exit {rc}): {err_tail}")

        logger.info(
            "Merged %d clip(s) (xfade=%.2fs, subs=%s, logo=%s, ducking=%s) -> %s",
            n,
            xfade,
            bool(ass_file),
            bool(logo_file),
            auto_duck_bgm,
            dest,
        )
        return dest

    async def export_three_vertical_shorts(
        self,
        project_name: str,
        *,
        max_shorts: int = 3,
        bgm_path: str | Path | None = None,
    ) -> list[Path]:
        """
        Ported from MoonReel (`src/lib/pipeline/shorts.ts`):
        Automatically cuts completed project scenes into up to 3 vertical 1080x1920 (9:16, 30fps,
        yuv420p, +faststart) TikTok / Reels / YouTube Shorts videos with:
          - Darkened Gaussian-blurred 1080x1920 cinema backdrop (`boxblur=24:6,eq=brightness=-0.16:saturation=0.88`)
          - Centered 1080-wide foreground scene video
          - Burned-in `.ass` Top Hook Headline (`y=220`) + Lower Safe-Zone Vietnamese Captions (`y=1420`)
          - Smooth audio fade-out (`afade`).
        """
        ordered_jobs = self._collect_ordered_project_jobs(project_name)
        if not ordered_jobs:
            raise ValueError(f"Dự án '{project_name}' chưa có cảnh hoàn tất nào để cắt Shorts dọc")

        ffmpeg_exe = self.resolve_ffmpeg_bin()
        safe_proj = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in project_name) or "Project"
        proj_dir = self.config.outputs_dir / safe_proj
        shorts_dir = proj_dir / "shorts"
        work_dir = proj_dir / "_shorts_work"
        shorts_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        # Partition scenes evenly into up to `max_shorts` (1..3) vertical highlight reels
        n_jobs = len(ordered_jobs)
        group_cnt = min(max(1, max_shorts), n_jobs)
        groups: list[list[Job]] = []
        base_sz, rem = divmod(n_jobs, group_cnt)
        cursor = 0
        for g_idx in range(group_cnt):
            sz = base_sz + (1 if g_idx < rem else 0)
            groups.append(ordered_jobs[cursor : cursor + sz])
            cursor += sz

        exported_shorts: list[Path] = []
        for s_idx, grp in enumerate(groups, start=1):
            # Package each scene in this Short (with voiceover/SFX if present)
            seg_clips: list[Path] = []
            seg_durs: list[float] = []
            seg_has_audio: list[bool] = []
            seg_captions: list[tuple[float, float, str]] = []
            t_offset = 0.0
            sub_work = work_dir / f"s{s_idx:02d}"
            sub_work.mkdir(parents=True, exist_ok=True)

            for j in grp:
                pkg_clip, dur, _ = await self.prepare_scene_packaged_clip(
                    j,
                    sub_work,
                    target_w=1280,
                    target_h=720,
                    target_fps=30,
                    aspect_mode="16:9",
                )
                p_info = await asyncio.to_thread(self.probe_clip, pkg_clip)
                seg_clips.append(pkg_clip)
                seg_durs.append(dur)
                seg_has_audio.append(p_info.has_audio)
                cap_txt = (j.narration_text or j.prompt or "").strip()
                if cap_txt:
                    seg_captions.append((t_offset + 0.15, max(t_offset + 0.4, t_offset + dur - 0.15), cap_txt[:110]))
                t_offset += dur

            total_dur = max(0.5, sum(seg_durs))
            hook_headline = (grp[0].narration_text or grp[0].prompt or project_name).strip()[:54].upper()
            ass_path = work_dir / f"short_{s_idx:02d}.ass"
            self._write_moonreel_short_ass(
                ass_path,
                hook_text=hook_headline,
                brand_text=f"{project_name.upper()} • SHORT #{s_idx}",
                captions=seg_captions,
                total_dur=total_dur,
            )

            out_short = shorts_dir / f"{safe_proj}_Short_{s_idx:02d}_9x16.mp4"
            cmd = [ffmpeg_exe, "-y", "-hide_banner"]
            for cp in seg_clips:
                cmd.extend(["-i", str(cp)])

            bgm_idx: int | None = None
            if bgm_path and Path(bgm_path).is_file():
                cmd.extend(["-stream_loop", "-1", "-i", str(bgm_path)])
                bgm_idx = len(seg_clips)

            n_seg = len(seg_clips)
            f_parts: list[str] = []
            for i in range(n_seg):
                f_parts.append(f"[{i}:v]scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p[sv{i}]")
                if seg_has_audio[i]:
                    f_parts.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo[sa{i}]")
                else:
                    f_parts.append(f"anullsrc=channel_layout=stereo:sample_rate=48000,atrim=0:{seg_durs[i]:.3f}[sa{i}]")

            if n_seg == 1:
                cat_v, cat_a = "[sv0]", "[sa0]"
            else:
                v_in = "".join(f"[sv{i}]" for i in range(n_seg))
                a_in = "".join(f"[sa{i}]" for i in range(n_seg))
                f_parts.append(f"{v_in}concat=n={n_seg}:v=1:a=0[catv]")
                f_parts.append(f"{a_in}concat=n={n_seg}:v=0:a=1[cata]")
                cat_v, cat_a = "[catv]", "[cata]"

            # MoonReel 1080x1920 vertical cinema layout: darkened blurred backdrop + centered 16:9 band + ASS Hook & Captions
            escaped_ass = ass_path.resolve().as_posix().replace(":", "\\:").replace("'", "\\'")
            f_parts.append(f"{cat_v}split=2[bg0][fg0]")
            f_parts.append(
                "[bg0]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
                "boxblur=24:6,eq=brightness=-0.16:saturation=0.88[bg]"
            )
            f_parts.append("[fg0]scale=1080:-2[fg]")
            f_parts.append(f"[bg][fg]overlay=0:(H-h)/2,ass='{escaped_ass}',format=yuv420p[vfinal]")

            fade_st = max(0.0, total_dur - 0.4)
            if bgm_idx is not None:
                f_parts.append(f"[{bgm_idx}:a]volume=0.25,aresample=48000,aformat=channel_layouts=stereo,atrim=0:{total_dur:.3f}[abgm]")
                f_parts.append(f"{cat_a}[abgm]amix=inputs=2:duration=first,afade=t=out:st={fade_st:.3f}:d=0.4[afinal]")
            else:
                f_parts.append(f"{cat_a}afade=t=out:st={fade_st:.3f}:d=0.4[afinal]")

            cmd.extend(
                [
                    "-filter_complex",
                    ";".join(f_parts),
                    "-map",
                    "[vfinal]",
                    "-map",
                    "[afinal]",
                    "-t",
                    f"{total_dur:.3f}",
                    *self._video_encoder_args(),
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-movflags",
                    "+faststart",
                    str(out_short),
                ]
            )
            rc, stderr_b = await self._run_ffmpeg_encode(cmd, out_short)
            if rc != 0 or not out_short.exists():
                err = stderr_b.decode("utf-8", errors="replace")[-600:]
                raise RuntimeError(f"Cắt Short #{s_idx} thất bại: {err}")
            exported_shorts.append(out_short)

        logger.info("MoonReel 3-Shorts Cutter exported %d vertical 1080x1920 shorts for '%s'", len(exported_shorts), project_name)
        return exported_shorts

    @staticmethod
    def _write_moonreel_short_ass(
        ass_path: Path,
        *,
        hook_text: str,
        brand_text: str,
        captions: list[tuple[float, float, str]],
        total_dur: float,
    ) -> None:
        def _ass_ts(sec: float) -> str:
            s = max(0.0, sec)
            h = int(s // 3600)
            m = int((s % 3600) // 60)
            rem = s % 60
            return f"{h}:{m:02d}:{rem:05.2f}"

        def _esc(txt: str) -> str:
            return txt.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")

        lines = [
            "[Script Info]",
            "ScriptType: v4.00+",
            "PlayResX: 1080",
            "PlayResY: 1920",
            "WrapStyle: 0",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            "Style: BrandPill,Segoe UI,28,&H000F172A,&H000000FF,&H0038BDF8,&H8038BDF8,-1,0,0,0,100,100,2,0,3,10,0,8,60,60,185,1",
            "Style: HookTop,Segoe UI,58,&H00FFFFFF,&H0000FFFF,&H00000000,&H99000000,-1,0,0,0,100,100,0,0,1,5,3,8,65,65,255,1",
            "Style: LowerCap,Segoe UI,46,&H0000E5FF,&H00FFFFFF,&H00000000,&HAA000000,-1,0,0,0,100,100,0,0,1,4,2,2,70,70,340,1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            f"Dialogue: 1,0:00:00.00,{_ass_ts(total_dur)},BrandPill,,0,0,0,,{_esc(brand_text)}",
            f"Dialogue: 1,0:00:00.00,{_ass_ts(total_dur)},HookTop,,0,0,0,,{_esc(hook_text)}",
        ]
        for st, et, c_txt in captions:
            lines.append(f"Dialogue: 2,{_ass_ts(st)},{_ass_ts(et)},LowerCap,,0,0,0,,{_esc(c_txt)}")
        ass_path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")

    async def export_project_zip(self, project_name: str) -> Path:
        """
        Ported from AutoMuse (`Download ZIP`):
        Packages all completed scene `.mp4` files, Master video, vertical Shorts (`shorts/*.mp4`),
        and subtitle files of `project_name` into `<project_dir>/<safe_proj>_FullPack.zip`.
        """
        import zipfile

        safe_proj = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in project_name) or "Project"
        proj_dir = self.config.outputs_dir / safe_proj
        ordered_jobs = self._collect_ordered_project_jobs(project_name)
        if not ordered_jobs and not proj_dir.exists():
            raise ValueError(f"Dự án '{project_name}' chưa có tệp video nào để đóng gói ZIP")

        proj_dir.mkdir(parents=True, exist_ok=True)
        zip_dest = proj_dir / f"{safe_proj}_FullPack.zip"

        def _build_zip() -> Path:
            seen_files: set[Path] = set()
            with zipfile.ZipFile(zip_dest, "w", compression=zipfile.ZIP_STORED) as zf:
                for j in ordered_jobs:
                    if j.output_path and Path(j.output_path).is_file():
                        fp = Path(j.output_path).resolve()
                        if fp not in seen_files:
                            seen_files.add(fp)
                            zf.write(fp, arcname=f"scenes/{fp.name}")
                if proj_dir.is_dir():
                    for extra in sorted(proj_dir.glob("*.mp4")):
                        rp = extra.resolve()
                        if rp not in seen_files:
                            seen_files.add(rp)
                            zf.write(rp, arcname=extra.name)
                    shorts_sub = proj_dir / "shorts"
                    if shorts_sub.is_dir():
                        for sp in sorted(shorts_sub.glob("*.mp4")):
                            rp = sp.resolve()
                            if rp not in seen_files:
                                seen_files.add(rp)
                                zf.write(rp, arcname=f"shorts/{sp.name}")
            return zip_dest

        out = await asyncio.to_thread(_build_zip)
        logger.info("Exported project ZIP package (%d bytes) -> %s", out.stat().st_size, out)
        return out
