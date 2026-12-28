"""Reverse Video-to-Storyboard & Prompt Deconstructor (ported & expanded from `LunarXuan/video-prompt-reverse`).

Analyzes any reference `.mp4` / `.mov` / `.mkv` / `.webm` video locally using deterministic
computer vision (zero external paid API required):
  1. Rec.601 Luminance Zero-Mean Normalized Cross-Correlation (`frame_structural_similarity`) +
     `flat_rgb` fallback to detect genuine shot cuts.
  2. Flash / Strobe / Exposure-Pulse rejection (`exposure_direction`, `is_washout`, `MAX_FLASH_SECONDS = 0.28`)
     so camera flashes or neon strobes are never mistaken for hard scene cuts.
  3. 2D Shift-Correlation (`_zncc_overlap`) + Radial Center-vs-Edge Scale Probe to classify actual
     camera motion (`static_tripod`, `dolly_in`, `pull_back`, `tracking_follow`, `crane_up`, `whip_pan`, `handheld`).
  4. OpenCV Haar Face / Saliency Occupancy + HSV Luminance/Color Temperature classification for
     `shot_size`, `lighting`, and color mood.
  5. Sharpest non-flash First/Last Keyframe extraction per shot + Timestamped Contact Sheet PNG
     + Model-ready prompt synthesis for 1-click Viral Video Cloning inside Muse Studio.
"""
from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from engine.camera_presets import CameraPresetConfig
from muse.prompts_core import _imwrite_unicode

THUMB_W = 32
THUMB_H = 18
MAX_FLASH_SECONDS = 0.28


@dataclass
class ReverseShotSpec:
    shot_order: int
    start_sec: float
    end_sec: float
    duration_sec: float
    shot_size: str
    camera_motion: str
    lighting: str
    color_mood_en: str
    first_frame_path: Path
    last_frame_path: Path
    sharpness_score: float
    synthesized_prompt: str
    camera_preset: CameraPresetConfig


@dataclass
class VideoReverseResult:
    source_video: Path
    width: int
    height: int
    fps: float
    duration_sec: float
    aspect_ratio: str
    contact_sheet_path: Path
    shots: list[ReverseShotSpec] = field(default_factory=list)


def compute_thumb_luma_stats(rgb_flat: np.ndarray) -> dict[str, object]:
    """Compute Rec.601 luma array, std, and clipping ratios (ported from `LunarXuan/video-prompt-reverse`)."""
    r = rgb_flat[:, 0].astype(np.float32)
    g = rgb_flat[:, 1].astype(np.float32)
    b = rgb_flat[:, 2].astype(np.float32)
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    n = max(1, int(luma.size))
    mean_v = float(np.mean(luma))
    std_v = float(np.std(luma))
    high_clip = float(np.sum(luma >= 235.0)) / n
    low_clip = float(np.sum(luma <= 18.0)) / n
    return {
        "luma": luma.reshape((THUMB_H, THUMB_W)),
        "mean": mean_v,
        "std": std_v,
        "min": float(np.min(luma)),
        "max": float(np.max(luma)),
        "high_clip_ratio": high_clip,
        "low_clip_ratio": low_clip,
        "rgb": rgb_flat,
    }


def frame_structural_similarity(stats_a: dict[str, object], stats_b: dict[str, object]) -> tuple[float, str]:
    """
    Luminance-invariant ZNCC structural similarity for textured frames (`std >= 6.0`),
    with direct `flat_rgb` fallback so solid color cuts (e.g. red -> blue) are never merged.
    """
    la = stats_a["luma"]  # type: ignore[assignment]
    lb = stats_b["luma"]  # type: ignore[assignment]
    std_a = float(stats_a["std"])  # type: ignore[arg-type]
    std_b = float(stats_b["std"])  # type: ignore[arg-type]

    if std_a >= 6.0 and std_b >= 6.0:
        da = la - float(stats_a["mean"])  # type: ignore[operator, arg-type]
        db = lb - float(stats_b["mean"])  # type: ignore[operator, arg-type]
        denom = float(np.sqrt(np.sum(da * da) * np.sum(db * db))) or 1e-9
        zncc = float(np.sum(da * db)) / denom
        return max(-1.0, min(1.0, zncc)), "zncc_luma"

    ra = stats_a["rgb"].astype(np.float32)  # type: ignore[union-attr]
    rb = stats_b["rgb"].astype(np.float32)  # type: ignore[union-attr]
    abs_diff = float(np.mean(np.abs(ra - rb)))
    return max(0.0, min(1.0, 1.0 - abs_diff / 255.0)), "flat_rgb"


def frame_motion_compensated_similarity(stats_a: dict[str, object], stats_b: dict[str, object]) -> tuple[float, str]:
    """
    Ported from `LunarXuan/video-prompt-reverse` `compare_frames`:
    Evaluates zero-shift ZNCC first; if textured frames drop due to fast camera pan/tilt,
    probes 2D translation offsets (`dx in -4..4, dy in -2..2`) so fast tracking/whip shots stay intact!
    """
    score, metric = frame_structural_similarity(stats_a, stats_b)
    if metric != "zncc_luma" or score >= 0.78:
        return score, metric
    la = stats_a["luma"]  # type: ignore[assignment]
    lb = stats_b["luma"]  # type: ignore[assignment]
    best = score
    for dy in range(-2, 3):
        for dx in range(-4, 5):
            if dx == 0 and dy == 0:
                continue
            shifted = _zncc_2d_shift(la, lb, dx, dy)  # type: ignore[arg-type]
            if shifted > best:
                best = shifted
    if best > score:
        return best, "motion_aligned_zncc"
    return score, metric


def exposure_direction(stats_anchor: dict[str, object], stats_changed: dict[str, object]) -> int:
    """Detect global exposure flash (+1 whiteout flash, -1 blackout dip, 0 structural change)."""
    ra = stats_anchor["rgb"].astype(np.int16)  # type: ignore[union-attr]
    rc = stats_changed["rgb"].astype(np.int16)  # type: ignore[union-attr]
    deltas = np.sum(rc - ra, axis=1)
    n = max(1, int(deltas.size))
    for direction in (1, -1):
        moving = float(np.sum(direction * deltas >= 54))
        opposed = float(np.sum(direction * deltas <= -36))
        if moving >= 0.63 * n and opposed <= 0.13 * n:
            return direction
    return 0


def is_washout(stats: dict[str, object], direction: int) -> bool:
    if direction == 1:
        return (
            float(stats["high_clip_ratio"]) >= 0.65  # type: ignore[arg-type]
            and float(stats["std"]) <= 20.0  # type: ignore[arg-type]
            and float(stats["min"]) >= 160.0  # type: ignore[arg-type]
        )
    return (
        float(stats["low_clip_ratio"]) >= 0.65  # type: ignore[arg-type]
        and float(stats["std"]) <= 14.0  # type: ignore[arg-type]
        and float(stats["max"]) <= 85.0  # type: ignore[arg-type]
    )


def _zncc_2d_shift(la: np.ndarray, lb: np.ndarray, dx: int, dy: int) -> float:
    h, w = la.shape
    ow = w - abs(dx)
    oh = h - abs(dy)
    if ow < max(8, int(w * 0.58)) or oh < max(6, int(h * 0.60)):
        return -1.0
    ax0 = dx if dx > 0 else 0
    bx0 = -dx if dx < 0 else 0
    ay0 = dy if dy > 0 else 0
    by0 = -dy if dy < 0 else 0
    pa = la[ay0 : ay0 + oh, ax0 : ax0 + ow]
    pb = lb[by0 : by0 + oh, bx0 : bx0 + ow]
    sa = float(np.std(pa))
    sb = float(np.std(pb))
    if sa < 3.5 or sb < 3.5:
        return -1.0
    da = pa - float(np.mean(pa))
    db = pb - float(np.mean(pb))
    denom = float(np.sqrt(np.sum(da * da) * np.sum(db * db))) or 1e-9
    return float(np.sum(da * db)) / denom


def estimate_camera_motion_from_lumas(lumas: list[np.ndarray], duration_sec: float) -> str:
    """Estimate primary camera motion across a shot using 2D shift correlation & radial scale check."""
    if len(lumas) < 3 or duration_sec <= 0.05:
        return "static_tripod"

    dxs: list[int] = []
    dys: list[int] = []
    step = max(1, len(lumas) // 8)
    for idx in range(0, len(lumas) - step, step):
        la = lumas[idx]
        lb = lumas[idx + step]
        best_score = _zncc_2d_shift(la, lb, 0, 0)
        bx, by = 0, 0
        for dy in range(-2, 3):
            for dx in range(-4, 5):
                if dx == 0 and dy == 0:
                    continue
                sc = _zncc_2d_shift(la, lb, dx, dy)
                if sc > best_score + 0.015:
                    best_score, bx, by = sc, dx, dy
        if best_score >= 0.72:
            dxs.append(bx)
            dys.append(by)

    # Check radial zoom (dolly_in vs pull_back) by comparing cropped center of first frame to full last frame
    first_l = lumas[0]
    last_l = lumas[-1]
    h, w = first_l.shape
    pad_y, pad_x = max(1, h // 7), max(2, w // 7)
    center_zoom_in = cv2.resize(first_l[pad_y : h - pad_y, pad_x : w - pad_x], (w, h), interpolation=cv2.INTER_LINEAR)
    center_zoom_out = cv2.resize(last_l[pad_y : h - pad_y, pad_x : w - pad_x], (w, h), interpolation=cv2.INTER_LINEAR)
    base_corr = _zncc_2d_shift(first_l, last_l, 0, 0)
    in_corr = _zncc_2d_shift(center_zoom_in, last_l, 0, 0)
    out_corr = _zncc_2d_shift(first_l, center_zoom_out, 0, 0)

    if in_corr > max(base_corr + 0.06, out_corr + 0.04) and in_corr > 0.65:
        return "dolly_in"
    if out_corr > max(base_corr + 0.06, in_corr + 0.04) and out_corr > 0.65:
        return "pull_back"

    if not dxs:
        return "static_tripod"

    sum_dx = sum(dxs)
    sum_dy = sum(dys)
    jitter = sum(abs(x) + abs(y) for x, y in zip(dxs, dys))

    if abs(sum_dx) >= 6:
        return "whip_pan" if abs(sum_dx) / max(0.3, duration_sec) >= 7.5 else "tracking_follow"
    if sum_dy <= -3:
        return "crane_up"
    if abs(sum_dx) >= 2:
        return "tracking_follow"
    if jitter >= 4 and abs(sum_dx) <= 1 and abs(sum_dy) <= 1:
        return "handheld"
    return "static_tripod"


def classify_lighting_and_palette(bgr_frame: np.ndarray) -> tuple[str, str]:
    """Classify cinema lighting preset & descriptive color mood from a representative BGR frame."""
    hsv = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2HSV)
    h_ch, s_ch, v_ch = cv2.split(hsv)
    mean_v = float(np.mean(v_ch))
    mean_s = float(np.mean(s_ch))
    b_mean = float(np.mean(bgr_frame[:, :, 0]))
    r_mean = float(np.mean(bgr_frame[:, :, 2]))

    if mean_v < 78.0:
        if mean_s > 95.0:
            return "cyberpunk_neon", "high-contrast neon night reflections with deep shadows"
        return "moody_noir", "dramatic low-key chiaroscuro lighting with rich shadow falloff"
    if mean_s > 110.0 and b_mean > r_mean * 1.08:
        return "cyberpunk_neon", "vibrant teal-and-magenta electric palette"
    if r_mean > b_mean * 1.18 and mean_s >= 55.0:
        return "golden_hour", "warm golden-hour amber sunlight with soft rim highlights"
    if mean_v > 172.0 and mean_s < 75.0:
        return "studio_commercial", "clean bright high-key commercial studio lighting"
    return "daylight_airy", "natural balanced daylight with clean editorial tones"


def classify_shot_size(bgr_frame: np.ndarray, face_detector: cv2.CascadeClassifier | None) -> str:
    """Estimate shot scale (`extreme_closeup`, `closeup`, `medium`, `wide`) via face & edge occupancy."""
    h, w = bgr_frame.shape[:2]
    frame_area = float(max(1, h * w))
    gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY)

    if face_detector is not None:
        faces = face_detector.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4)
        if len(faces) > 0:
            max_face_area = max(float(fw * fh) for (_x, _y, fw, fh) in faces)
            ratio = max_face_area / frame_area
            if ratio >= 0.20:
                return "extreme_closeup"
            if ratio >= 0.08:
                return "closeup"
            if ratio >= 0.025:
                return "medium"
            return "three_quarter"

    # Fallback: compare central sharpness/edge density vs outer border edge density
    edges = cv2.Canny(gray, 60, 150)
    cy0, cy1 = h // 4, (3 * h) // 4
    cx0, cx1 = w // 4, (3 * w) // 4
    center_density = float(np.mean(edges[cy0:cy1, cx0:cx1]))
    border_mask = np.ones_like(edges, dtype=bool)
    border_mask[cy0:cy1, cx0:cx1] = False
    border_density = float(np.mean(edges[border_mask])) + 1e-5

    focus_ratio = center_density / border_density
    if focus_ratio >= 2.3:
        return "closeup"
    if focus_ratio >= 1.45:
        return "medium"
    return "wide"


class VideoReverseEngine:
    """Deconstructs any sample video into verified shots, clean keyframes, contact sheet, and Muse prompts."""

    async def analyze_video(
        self,
        video_path: str | Path,
        output_dir: str | Path,
        *,
        subject_override: str = "",
        scene_cut_similarity_threshold: float = 0.56,
        min_shot_duration_sec: float = 0.75,
        max_shots: int = 16,
    ) -> VideoReverseResult:
        return await asyncio.to_thread(
            self._analyze_video_sync,
            Path(video_path),
            Path(output_dir),
            subject_override.strip(),
            scene_cut_similarity_threshold,
            min_shot_duration_sec,
            max_shots,
        )

    def _analyze_video_sync(
        self,
        src: Path,
        out_dir: Path,
        subject_override: str,
        sim_threshold: float,
        min_shot_dur: float,
        max_shots: int,
    ) -> VideoReverseResult:
        if not src.is_file():
            raise FileNotFoundError(f"Không tìm thấy tệp video mẫu: {src}")

        out_dir.mkdir(parents=True, exist_ok=True)
        cap = cv2.VideoCapture(str(src))
        if not cap.isOpened():
            raise RuntimeError(f"Không mở được luồng video từ tệp: {src}")

        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
            if fps <= 1.0 or fps > 240.0:
                fps = 24.0
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1280)
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 720)

            # Sample at ~12 fps max for fast deterministic ZNCC cut & motion analysis
            sample_stride = max(1, int(round(fps / 12.0)))
            timestamps: list[float] = []
            stats_list: list[dict[str, object]] = []
            frame_indices: list[int] = []

            raw_idx = 0
            while True:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                if raw_idx % sample_stride == 0:
                    small_bgr = cv2.resize(frame, (THUMB_W, THUMB_H), interpolation=cv2.INTER_AREA)
                    small_rgb = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2RGB).reshape((-1, 3))
                    timestamps.append(raw_idx / fps)
                    stats_list.append(compute_thumb_luma_stats(small_rgb))
                    frame_indices.append(raw_idx)
                raw_idx += 1
        finally:
            cap.release()

        if not stats_list:
            raise RuntimeError("Video mẫu không có khung hình hợp lệ để phân tích.")

        total_dur = max(0.2, (raw_idx / fps) if raw_idx > 0 else timestamps[-1] + 0.1)
        g = math.gcd(max(1, width), max(1, height))
        aspect_str = "9:16" if height > width else ("1:1" if width == height else f"{width // g}:{height // g}")

        # 1. Candidate Cut Detection + Motion-Compensated ZNCC + Flash/Exposure-Pulse Filtering (`LunarXuan` logic)
        raw_cut_indices: list[int] = []
        for i in range(1, len(stats_list)):
            sim, _metric = frame_motion_compensated_similarity(stats_list[i - 1], stats_list[i])
            if sim < sim_threshold:
                raw_cut_indices.append(i)

        flash_spans: list[tuple[int, int]] = []
        discarded: set[int] = set()
        for pos in range(len(raw_cut_indices) - 1):
            c_in = raw_cut_indices[pos]
            c_out = raw_cut_indices[pos + 1]
            if c_in in discarded or (timestamps[c_out] - timestamps[c_in]) > MAX_FLASH_SECONDS:
                continue
            before = stats_list[c_in - 1]
            after = stats_list[c_out]
            during = stats_list[c_in:c_out]
            if not during:
                continue
            direction = exposure_direction(before, during[0])
            if direction != 0 and all(
                exposure_direction(before, st) == direction or is_washout(st, direction) for st in during
            ):
                rejoin_sim, _ = frame_motion_compensated_similarity(before, after)
                if rejoin_sim >= sim_threshold:
                    discarded.add(c_in)
                    discarded.add(c_out)
                    flash_spans.append((c_in, c_out))

        # Enforce minimum shot duration
        verified_cuts: list[int] = []
        last_cut_t = 0.0
        for ci in raw_cut_indices:
            if ci in discarded:
                continue
            ct = timestamps[ci]
            if (ct - last_cut_t) >= min_shot_dur and (total_dur - ct) >= min_shot_dur:
                verified_cuts.append(ci)
                last_cut_t = ct
                if len(verified_cuts) >= max_shots - 1:
                    break

        shot_bounds: list[tuple[int, int]] = []
        starts = [0, *verified_cuts]
        ends = [*verified_cuts, len(stats_list)]
        for s_i, e_i in zip(starts, ends):
            if e_i > s_i:
                shot_bounds.append((s_i, e_i))

        cascade_p = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        face_det = cv2.CascadeClassifier(str(cascade_p)) if cascade_p.exists() else None

        # 2. Extract Clean Sharpest Opening/Ending Keyframes & Build Per-Shot Specs
        cap2 = cv2.VideoCapture(str(src))
        shots: list[ReverseShotSpec] = []
        sheet_thumbs: list[tuple[np.ndarray, str]] = []

        motion_en_map = {
            "static_tripod": "locked-off static tripod composition",
            "dolly_in": "smooth slow motorized dolly-in push toward subject",
            "pull_back": "cinematic dolly pull-back revealing wider environment",
            "tracking_follow": "smooth lateral tracking camera following subject motion",
            "crane_up": "vertical crane rise upward",
            "whip_pan": "fast kinetic whip-pan camera sweep",
            "handheld": "organic subtle handheld camera float",
        }
        shot_en_map = {
            "extreme_closeup": "Extreme close-up macro framing",
            "closeup": "Intimate portrait close-up shot",
            "medium": "Medium waist-up cinematic framing",
            "three_quarter": "Three-quarter cowboy shot",
            "wide": "Wide establishing cinema shot",
        }

        try:
            for order, (s_idx, e_idx) in enumerate(shot_bounds, start=1):
                t_start = 0.0 if order == 1 else round(timestamps[s_idx], 2)
                t_end = round(total_dur if order == len(shot_bounds) else timestamps[e_idx], 2)
                dur_s = round(max(0.4, t_end - t_start), 2)

                shot_lumas = [stats_list[k]["luma"] for k in range(s_idx, e_idx)]  # type: ignore[misc]
                cam_motion = estimate_camera_motion_from_lumas(shot_lumas, dur_s)  # type: ignore[arg-type]

                # Pick clean opening & ending sampled indices (avoiding flash frames and transition edge blur)
                flash_idx_set = {fi for a, b in flash_spans for fi in range(a, b)}
                clean_candidates = [k for k in range(s_idx, e_idx) if k not in flash_idx_set] or list(range(s_idx, e_idx))
                open_sample = clean_candidates[min(1, len(clean_candidates) - 1)]
                end_sample = clean_candidates[max(0, len(clean_candidates) - 2)]
                mid_sample = clean_candidates[len(clean_candidates) // 2]

                first_bgr = self._read_exact_or_best_frame(cap2, frame_indices[open_sample])
                last_bgr = self._read_exact_or_best_frame(cap2, frame_indices[end_sample])
                mid_bgr = self._read_exact_or_best_frame(cap2, frame_indices[mid_sample])

                lap_score = float(cv2.Laplacian(cv2.cvtColor(mid_bgr, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())
                shot_sz = classify_shot_size(mid_bgr, face_det)
                lighting_key, palette_desc = classify_lighting_and_palette(mid_bgr)
                lens_key = "portrait_85mm" if shot_sz in ("closeup", "extreme_closeup") else "anamorphic_35mm"

                f_first = out_dir / f"shot_{order:02d}_first.png"
                f_last = out_dir / f"shot_{order:02d}_last.png"
                _imwrite_unicode(f_first, first_bgr)
                _imwrite_unicode(f_last, last_bgr)

                subj_clause = (
                    f"{subject_override} performing smooth natural motion matching the scene rhythm"
                    if subject_override
                    else "main subject in fluid natural motion maintaining consistent appearance and spatial anchoring"
                )
                prompt_en = (
                    f"{shot_en_map.get(shot_sz, 'Medium cinematic shot')}, {subj_clause}. "
                    f"Camera: {motion_en_map.get(cam_motion, 'smooth cinematic camera')}. "
                    f"Lighting & Color: {palette_desc}. "
                    f"Pacing: {dur_s:.1f}s shot rhythm, crisp focus, 35mm cinema optics, zero text or watermarks."
                )

                shots.append(
                    ReverseShotSpec(
                        shot_order=order,
                        start_sec=t_start,
                        end_sec=t_end,
                        duration_sec=dur_s,
                        shot_size=shot_sz,
                        camera_motion=cam_motion,
                        lighting=lighting_key,
                        color_mood_en=palette_desc,
                        first_frame_path=f_first,
                        last_frame_path=f_last,
                        sharpness_score=round(lap_score, 1),
                        synthesized_prompt=prompt_en,
                        camera_preset=CameraPresetConfig(
                            shot_size=shot_sz,
                            camera_motion=cam_motion,
                            lens=lens_key,
                            lighting=lighting_key,
                        ),
                    )
                )
                sheet_thumbs.append(
                    (
                        mid_bgr,
                        f"#{order:02d}  {t_start:04.1f}s-{t_end:04.1f}s  [{shot_sz} | {cam_motion}]",
                    )
                )
        finally:
            cap2.release()

        sheet_path = out_dir / "storyboard_contact_sheet.png"
        self._render_contact_sheet(sheet_thumbs, sheet_path)

        return VideoReverseResult(
            source_video=src,
            width=width,
            height=height,
            fps=round(fps, 2),
            duration_sec=round(total_dur, 2),
            aspect_ratio=aspect_str,
            contact_sheet_path=sheet_path,
            shots=shots,
        )

    @staticmethod
    def _read_exact_or_best_frame(cap: cv2.VideoCapture, center_frame_idx: int) -> np.ndarray:
        """Read 3 neighboring frames around `center_frame_idx` and return the sharpest one."""
        start_f = max(0, center_frame_idx - 1)
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_f)
        best_img: np.ndarray | None = None
        best_lap = -1.0
        for _ in range(3):
            ok, frm = cap.read()
            if not ok or frm is None:
                break
            g = cv2.cvtColor(frm, cv2.COLOR_BGR2GRAY)
            lv = float(cv2.Laplacian(g, cv2.CV_64F).var())
            if lv > best_lap:
                best_lap = lv
                best_img = frm
        if best_img is None:
            return np.zeros((360, 640, 3), dtype=np.uint8)
        return best_img

    @staticmethod
    def _render_contact_sheet(items: list[tuple[np.ndarray, str]], dest: Path) -> Path:
        cols = min(3, max(1, len(items)))
        rows = math.ceil(len(items) / float(cols))
        cell_w, cell_h, hdr_h = 380, 214, 30
        pad = 12
        canvas_w = pad + cols * (cell_w + pad)
        canvas_h = pad + rows * (cell_h + hdr_h + pad)
        canvas = np.full((canvas_h, canvas_w, 3), (18, 22, 33), dtype=np.uint8)

        for idx, (bgr, caption) in enumerate(items):
            r, c = divmod(idx, cols)
            x0 = pad + c * (cell_w + pad)
            y0 = pad + r * (cell_h + hdr_h + pad)

            # Fit frame cleanly inside cell_w x cell_h preserving aspect ratio
            ih, iw = bgr.shape[:2]
            scale = min(cell_w / float(max(1, iw)), cell_h / float(max(1, ih)))
            nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
            resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA)

            box = np.full((cell_h, cell_w, 3), (9, 12, 18), dtype=np.uint8)
            ox, oy = (cell_w - nw) // 2, (cell_h - nh) // 2
            box[oy : oy + nh, ox : ox + nw] = resized
            canvas[y0 : y0 + cell_h, x0 : x0 + cell_w] = box
            cv2.rectangle(canvas, (x0, y0), (x0 + cell_w, y0 + cell_h + hdr_h), (58, 72, 104), 1)
            cv2.putText(
                canvas,
                caption[:46],
                (x0 + 8, y0 + cell_h + 20),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.44,
                (226, 232, 240),
                1,
                cv2.LINE_AA,
            )

        _imwrite_unicode(dest, canvas)
        return dest
