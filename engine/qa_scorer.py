from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np


@dataclass
class TakeQualityScore:
    video_path: Path
    total_score: float  # 0.0 .. 100.0
    sharpness_score: float
    motion_stability_score: float
    identity_similarity_score: float


def score_video_take(
    video_path: str | Path,
    reference_image_path: str | Path | None = None,
    sample_count: int = 8,
) -> TakeQualityScore:
    """
    Feature [10]: OpenCV Multi-Take Quality Assessor.
    Measures 3 orthogonal visual quality signals across `sample_count` evenly spaced frames:
      1. Sharpness (Laplacian variance mapped onto 0..100)
      2. Temporal Motion Stability (penalizes completely frozen clips AND chaotic glitch flicker)
      3. Reference Identity/Color Fidelity (HSV histogram correlation vs Vault reference image)
    """
    p = Path(video_path)
    if not p.exists():
        return TakeQualityScore(p, 0.0, 0.0, 0.0, 0.0)

    cap = cv2.VideoCapture(str(p))
    if not cap.isOpened():
        return TakeQualityScore(p, 0.0, 0.0, 0.0, 0.0)

    frames: list[np.ndarray] = []
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total > sample_count + 2:
            indices = np.linspace(1, total - 2, sample_count, dtype=int)
            for idx in indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, float(idx))
                ok, frm = cap.read()
                if ok and frm is not None:
                    frames.append(frm)
        else:
            while len(frames) < sample_count:
                ok, frm = cap.read()
                if not ok or frm is None:
                    break
                frames.append(frm)
    finally:
        cap.release()

    if not frames:
        return TakeQualityScore(p, 0.0, 0.0, 0.0, 0.0)

    # 1. Sharpness (Laplacian variance)
    lap_vars: list[float] = []
    grays: list[np.ndarray] = []
    for frm in frames:
        small = cv2.resize(frm, (320, 180))
        g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        grays.append(g)
        lap_vars.append(float(cv2.Laplacian(g, cv2.CV_64F).var()))

    median_lap = float(np.median(lap_vars))
    sharpness_score = min(100.0, (median_lap / 220.0) * 100.0)

    # 2. Temporal Motion Smoothness (healthy motion mean abs diff ~ 2.0..28.0)
    if len(grays) >= 2:
        diffs = [
            float(np.mean(cv2.absdiff(grays[i], grays[i - 1])))
            for i in range(1, len(grays))
        ]
        mean_diff = float(np.mean(diffs))
        max_jump = float(np.max(diffs))
        if mean_diff < 0.4:
            # Almost completely frozen static frame
            motion_score = 35.0
        elif max_jump > 65.0:
            # Sudden glitch/strobe artifact
            motion_score = max(20.0, 100.0 - (max_jump - 65.0) * 1.5)
        else:
            motion_score = 92.0
    else:
        motion_score = 50.0

    # 3. Reference HSV Histogram Similarity
    identity_score = 75.0
    if reference_image_path and Path(reference_image_path).exists():
        ref_bgr = cv2.imread(str(reference_image_path))
        if ref_bgr is not None:
            ref_hsv = cv2.cvtColor(cv2.resize(ref_bgr, (160, 160)), cv2.COLOR_BGR2HSV)
            ref_hist = cv2.calcHist([ref_hsv], [0, 1], None, [30, 32], [0, 180, 0, 256])
            cv2.normalize(ref_hist, ref_hist, 0, 1, cv2.NORM_MINMAX)

            corrs: list[float] = []
            for frm in frames[::2]:
                fhsv = cv2.cvtColor(cv2.resize(frm, (160, 160)), cv2.COLOR_BGR2HSV)
                fhist = cv2.calcHist([fhsv], [0, 1], None, [30, 32], [0, 180, 0, 256])
                cv2.normalize(fhist, fhist, 0, 1, cv2.NORM_MINMAX)
                c = float(cv2.compareHist(ref_hist, fhist, cv2.HISTCMP_CORREL))
                corrs.append(max(0.0, (c + 1.0) * 50.0))
            if corrs:
                identity_score = float(np.mean(corrs))

    total_score = round(
        0.45 * sharpness_score + 0.30 * motion_score + 0.25 * identity_score,
        2,
    )
    return TakeQualityScore(
        video_path=p,
        total_score=total_score,
        sharpness_score=round(sharpness_score, 2),
        motion_stability_score=round(motion_score, 2),
        identity_similarity_score=round(identity_score, 2),
    )
