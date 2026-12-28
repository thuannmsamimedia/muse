"""Unified Multi-Ref & Director Prompt Compiler for Meta Muse (`muse.ai`).

Synthesizes battle-tested prompt & reference architectures from:
  1. `muse2api` (`czg86389-hub` & `bitgacon`): Multi-ref `@Image1..@Image10` explicit role mapping
     (`first_frame`, `last_frame`, `character`, `prop`, `environment`, `reference`) + anti-collage &
     anti-history contamination guards.
  2. `MoonReel` (`muse-prompt-intelligence.ts` GRM-01..GRM-09 & `asset-consistency.ts`):
     - `STRICT ASPECT RATIO LOCK` (`16:9` 1280x720 or `9:16` 720x1280, zero letterbox bars)
     - `MASTER IDENTITY LOCK` verbatim character/prop/environment continuity blocks
     - `I2V SUBTRACTION PRINCIPLE` (preserve anchor frame geometry when animating `first_frame`)
     - `UPFRONT AUDIO/LIP DISCIPLINE` (prevent phantom lip-flapping under post-production voiceover)
     - `6-CATEGORY NEGATIVE SUPPRESSION` (`Avoid:` clause)
     - Aspect-ratio-matched reference image normalizer (`normalize_image_to_aspect`).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

import cv2
import numpy as np

ROLE_LABELS_EN = {
    "first_frame": "exact starting keyframe (frame 0 anchor)",
    "last_frame": "target ending keyframe pose/composition",
    "character": "locked character face & outfit identity",
    "prop": "locked product / hero prop appearance & scale",
    "environment": "locked spatial background & lighting anchor",
    "reference": "visual style & subject reference",
}


@dataclass(frozen=True)
class ReferenceAttachmentSpec:
    path: str
    role: str = "reference"  # first_frame | last_frame | character | prop | environment | reference
    tag: str = ""


def detect_vietnamese(text: str) -> bool:
    return bool(re.search(r"[ăâđêôơưĂÂĐÊÔƠƯ\u1ea0-\u1ef9]", text or ""))


def resolve_aspect_spec(aspect_mode: str | None) -> tuple[str, int, int, bool]:
    raw = (aspect_mode or "16:9").strip().lower()
    if any(k in raw for k in ("9:16", "720x1280", "1080x1920", "portrait", "vertical")):
        return "9:16", 720, 1280, True
    if any(k in raw for k in ("1:1", "1024x1024", "square")):
        return "1:1", 1024, 1024, False
    return "16:9", 1280, 720, False


def _imwrite_unicode(dest: Path, img: np.ndarray) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    ext = dest.suffix.lower() if dest.suffix else ".png"
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        ext = ".png"
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        raise ValueError(f"Không mã hóa được tệp ảnh đầu ra: {dest}")
    dest.write_bytes(buf.tobytes())


def normalize_image_to_aspect(
    src_path: str | Path,
    dest_path: str | Path,
    *,
    aspect_mode: str = "16:9",
    fit_mode: str = "cover",  # "cover" (smart center crop, zero borders) | "contain" (blurred cinema fill)
) -> Path:
    """
    Ported from MoonReel `normalizeReferenceImageToLockedAspectRatio` + AutoMuse image cropper:
    normalizes any 1:1 / 4:3 portrait or product photo to exact `1280x720` (`16:9`) or `720x1280` (`9:16`)
    so Muse never generates letterboxed black bars around a mismatched reference image.
    """
    src = Path(src_path)
    dst = Path(dest_path)
    dst.parent.mkdir(parents=True, exist_ok=True)

    raw_bytes = src.read_bytes()
    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"Không đọc được tệp ảnh tham chiếu: {src}")

    _, target_w, target_h, _ = resolve_aspect_spec(aspect_mode)
    h, w = img.shape[:2]
    if w == target_w and h == target_h:
        _imwrite_unicode(dst, img)
        return dst

    if fit_mode == "cover":
        scale = max(target_w / float(w), target_h / float(h))
        nw, nh = max(target_w, int(round(w * scale))), max(target_h, int(round(h * scale)))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LANCZOS4)
        x0 = max(0, (nw - target_w) // 2)
        y0 = max(0, (nh - target_h) // 3)  # Keep upper-third headroom for faces!
        if y0 + target_h > nh:
            y0 = max(0, nh - target_h)
        cropped = resized[y0 : y0 + target_h, x0 : x0 + target_w]
        _imwrite_unicode(dst, cropped)
        return dst

    # "contain" over darkened Gaussian-blurred backdrop (zero solid letterbox bars)
    bg_scale = max(target_w / float(w), target_h / float(h))
    bw, bh = max(target_w, int(round(w * bg_scale))), max(target_h, int(round(h * bg_scale)))
    bg = cv2.resize(img, (bw, bh), interpolation=cv2.INTER_AREA)
    bx0, by0 = (bw - target_w) // 2, (bh - target_h) // 2
    bg = bg[by0 : by0 + target_h, bx0 : bx0 + target_w]
    bg = cv2.GaussianBlur(bg, (45, 45), 18)
    bg = (bg.astype(np.float32) * 0.45).astype(np.uint8)

    fg_scale = min(target_w / float(w), target_h / float(h))
    fw, fh = max(1, int(round(w * fg_scale))), max(1, int(round(h * fg_scale)))
    fg = cv2.resize(img, (fw, fh), interpolation=cv2.INTER_LANCZOS4)
    fx0, fy0 = (target_w - fw) // 2, (target_h - fh) // 2
    bg[fy0 : fy0 + fh, fx0 : fx0 + fw] = fg
    _imwrite_unicode(dst, bg)
    return dst


def compile_muse_video_prompt(
    user_prompt: str,
    *,
    mode: str = "t2v",
    attachments: list[ReferenceAttachmentSpec] | None = None,
    aspect_mode: str = "16:9",
    duration_sec: int = 6,
    has_post_voiceover: bool = False,
    enable_lipsync: bool = False,
    coherent_chain: bool = False,
) -> str:
    """
    Build the exact high-reliability video generation prompt for `https://muse.ai` (works identically
    across both Pure Noise Protocol `/chat/stream` and Patchright Chrome fallback).
    """
    refs = list(attachments or [])
    ratio_str, w, h, is_vertical = resolve_aspect_spec(aspect_mode)
    dur = max(4, min(10, int(duration_sec or 6)))
    clean_body = " ".join(line.strip() for line in (user_prompt or "").splitlines() if line.strip())

    orient_desc = (
        f"strict 9:16 vertical full-screen portrait ({w}x{h})"
        if is_vertical
        else f"16:9 widescreen cinema landscape ({w}x{h})"
    )

    sections: list[str] = [
        f"Create one {dur}-second animated MP4 video clip in {orient_desc} aspect ratio "
        f"(STRICT ASPECT RATIO LOCK: {ratio_str}, zero black letterbox bars, output a real video file, NOT a static image)."
    ]

    if refs:
        legend_items = [
            f"Image {idx} (@Image{idx}): {ROLE_LABELS_EN.get(spec.role, 'visual reference')}"
            + (f" [{spec.tag}]" if spec.tag else "")
            for idx, spec in enumerate(refs, start=1)
        ]
        has_first = any(r.role == "first_frame" for r in refs)
        has_last = any(r.role == "last_frame" for r in refs)

        sections.append(
            "Use ONLY the reference image(s) attached to THIS message ("
            + "; ".join(legend_items)
            + "). Do NOT make a static slideshow or collage, and do NOT reuse images from older turns."
        )
        if has_first and has_last:
            sections.append(
                "ANCHOR TRANSITION: Begin seamlessly from @Image1 as frame 0 and animate smoothly toward "
                "the target pose and composition of @Image2, preserving identical subject facial geometry, "
                "outfit colors, and physical environment throughout."
            )
        elif has_first or mode in ("i2v", "chain"):
            # MoonReel GRM-06 I2V Subtraction Principle
            sections.append(
                "I2V ANCHOR MOTION: Treat @Image1 strictly as the exact starting frame (frame 0). "
                "Animate smooth natural motion from this anchor while preserving identical facial features, "
                "hairstyle, wardrobe geometry, and background layout without re-synthesizing them."
            )
        else:
            sections.append(
                "MASTER IDENTITY LOCK: Preserve exact facial proportions, signature hairstyle, outfit colors, "
                "and prop/environment geometry shown in the attached reference image(s) across every frame."
            )
    else:
        if not coherent_chain:
            sections.append(
                "Brand-new independent text-to-video creation from scratch (do not reference prior chat images or ask clarifying questions; generate the MP4 video directly)."
            )

    sections.append(f"SCENE & MOTION BRIEF: {clean_body}")

    # MoonReel GRM-07 Upfront Audio & Lip-Movement Discipline
    if has_post_voiceover and not enable_lipsync:
        sections.append(
            "AUDIO/LIP POLICY: Keep character lips closed or in natural non-speaking expression "
            "(narrator voiceover will be mixed in post-production; avoid unsynced phantom mouth flapping)."
        )

    # MoonReel GRM-09 Six-Category Concrete Negative Constraints
    is_2d_stylized = any(
        kw in clean_body.lower()
        for kw in ("anime", "2d", "cartoon", "stickman", "illustration", "hand-drawn", "hoạt hình", "vẽ tay")
    )
    look_neg = "" if is_2d_stylized else "waxy plastic skin, "
    sections.append(
        f"Avoid: extra fingers or limbs, face morphing, sudden outfit color swap, {look_neg}"
        "on-screen text, subtitles, watermarks, logos, split-screen collage, erratic camera shake."
    )

    compiled = " ".join(sections)
    # Enforce Muse 4,000-char safe API prompt budget (GRM-08)
    return compiled[:3950]


def compile_muse_image_prompt(
    user_prompt: str,
    *,
    attachments: list[ReferenceAttachmentSpec] | None = None,
    aspect_mode: str = "16:9",
) -> str:
    refs = list(attachments or [])
    ratio_str, w, h, is_vertical = resolve_aspect_spec(aspect_mode)
    clean_body = " ".join(line.strip() for line in (user_prompt or "").splitlines() if line.strip())
    orient = f"9:16 vertical ({w}x{h})" if is_vertical else f"16:9 widescreen ({w}x{h})"

    if refs:
        legend = "; ".join(
            f"Image {idx} (@Image{idx}): {ROLE_LABELS_EN.get(r.role, 'visual reference')}"
            for idx, r in enumerate(refs, start=1)
        )
        return (
            f"Using ONLY the attached reference image(s) ({legend}), generate one high-detail static keyframe image "
            f"in strict {orient} ({ratio_str}) aspect ratio with zero black bars or text overlays: {clean_body}"
        )[:3950]
    return (
        f"Generate one brand-new high-detail static keyframe image from scratch in strict {orient} ({ratio_str}) "
        f"aspect ratio (zero text, zero watermarks, zero black letterbox bars): {clean_body}"
    )[:3950]
