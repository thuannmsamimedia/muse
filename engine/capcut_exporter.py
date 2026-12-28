from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engine.subtitle_ops import TimelineSubtitleSegment, write_srt_subtitles


@dataclass
class CapCutSceneInput:
    scene_order: int
    video_path: Path
    video_duration_sec: float
    voice_path: Path | None = None
    voice_duration_sec: float = 0.0
    caption_text: str = ""


def _us(seconds: float) -> int:
    """Convert seconds to CapCut timeline microseconds (1s = 1,000,000 µs)."""
    return max(0, int(round(seconds * 1_000_000)))


def export_capcut_desktop_draft(
    project_name: str,
    scenes: list[CapCutSceneInput],
    output_parent_dir: str | Path,
    *,
    bgm_path: str | Path | None = None,
    width: int = 1280,
    height: int = 720,
    fps: int = 24,
    also_copy_to_local_capcut: bool = False,
) -> Path:
    """
    Feature [13]: Export a multi-track CapCut PC (Desktop) project folder containing
    `draft_content.json`, `draft_meta_info.json`, and `subtitles.srt` with separate
    Video, Voiceover, BGM, and Editable Text tracks!
    """
    if not scenes:
        raise ValueError("Cannot export empty scene list to CapCut project")

    safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in project_name)
    draft_dir = Path(output_parent_dir) / f"{safe_name}_CapCut_Draft"
    draft_dir.mkdir(parents=True, exist_ok=True)

    videos_mat: list[dict[str, Any]] = []
    audios_mat: list[dict[str, Any]] = []
    texts_mat: list[dict[str, Any]] = []

    video_segments: list[dict[str, Any]] = []
    voice_segments: list[dict[str, Any]] = []
    text_segments: list[dict[str, Any]] = []
    srt_segments: list[TimelineSubtitleSegment] = []

    timeline_cursor_sec = 0.0

    for sc in scenes:
        clip_dur = max(0.2, sc.voice_duration_sec if sc.voice_duration_sec > sc.video_duration_sec else sc.video_duration_sec)
        vid_mat_id = str(uuid.uuid4()).upper()
        videos_mat.append(
            {
                "id": vid_mat_id,
                "type": "video",
                "path": str(sc.video_path.resolve()),
                "material_name": sc.video_path.name,
                "width": width,
                "height": height,
                "duration": _us(sc.video_duration_sec),
                "has_audio": True,
            }
        )
        video_segments.append(
            {
                "id": str(uuid.uuid4()).upper(),
                "material_id": vid_mat_id,
                "target_timerange": {"start": _us(timeline_cursor_sec), "duration": _us(clip_dur)},
                "source_timerange": {"start": 0, "duration": _us(min(sc.video_duration_sec, clip_dur))},
                "speed": round(sc.video_duration_sec / clip_dur, 4) if clip_dur > 0 else 1.0,
                "volume": 1.0,
            }
        )

        if sc.voice_path and sc.voice_path.exists():
            aud_mat_id = str(uuid.uuid4()).upper()
            vdur = sc.voice_duration_sec if sc.voice_duration_sec > 0 else clip_dur
            audios_mat.append(
                {
                    "id": aud_mat_id,
                    "type": "extract_music",
                    "path": str(sc.voice_path.resolve()),
                    "name": sc.voice_path.name,
                    "duration": _us(vdur),
                }
            )
            voice_segments.append(
                {
                    "id": str(uuid.uuid4()).upper(),
                    "material_id": aud_mat_id,
                    "target_timerange": {"start": _us(timeline_cursor_sec), "duration": _us(vdur)},
                    "source_timerange": {"start": 0, "duration": _us(vdur)},
                    "speed": 1.0,
                    "volume": 1.0,
                }
            )

        if sc.caption_text.strip():
            txt_mat_id = str(uuid.uuid4()).upper()
            content_payload = json.dumps(
                {"text": sc.caption_text.strip(), "styles": [{"fill": {"content": {"solid": {"color": [1.0, 0.84, 0.0]}}}, "size": 11.0}]},
                ensure_ascii=False,
            )
            texts_mat.append(
                {
                    "id": txt_mat_id,
                    "type": "subtitle",
                    "content": content_payload,
                    "recognize_text": sc.caption_text.strip(),
                }
            )
            text_segments.append(
                {
                    "id": str(uuid.uuid4()).upper(),
                    "material_id": txt_mat_id,
                    "target_timerange": {"start": _us(timeline_cursor_sec), "duration": _us(clip_dur)},
                }
            )
            srt_segments.append(
                TimelineSubtitleSegment(
                    scene_order=sc.scene_order,
                    start_sec=timeline_cursor_sec,
                    end_sec=timeline_cursor_sec + clip_dur,
                    text=sc.caption_text.strip(),
                )
            )

        timeline_cursor_sec += clip_dur

    tracks: list[dict[str, Any]] = [
        {"id": str(uuid.uuid4()).upper(), "type": "video", "segments": video_segments},
    ]
    if voice_segments:
        tracks.append({"id": str(uuid.uuid4()).upper(), "type": "audio", "segments": voice_segments})

    if bgm_path and Path(bgm_path).exists():
        bgm_p = Path(bgm_path).resolve()
        bgm_id = str(uuid.uuid4()).upper()
        audios_mat.append(
            {
                "id": bgm_id,
                "type": "music",
                "path": str(bgm_p),
                "name": bgm_p.name,
                "duration": _us(timeline_cursor_sec),
            }
        )
        tracks.append(
            {
                "id": str(uuid.uuid4()).upper(),
                "type": "audio",
                "segments": [
                    {
                        "id": str(uuid.uuid4()).upper(),
                        "material_id": bgm_id,
                        "target_timerange": {"start": 0, "duration": _us(timeline_cursor_sec)},
                        "source_timerange": {"start": 0, "duration": _us(timeline_cursor_sec)},
                        "volume": 0.28,
                    }
                ],
            }
        )

    if text_segments:
        tracks.append({"id": str(uuid.uuid4()).upper(), "type": "text", "segments": text_segments})

    draft_id = str(uuid.uuid4()).upper()
    now_us = int(time.time() * 1_000_000)

    draft_content = {
        "id": draft_id,
        "name": project_name,
        "duration": _us(timeline_cursor_sec),
        "fps": float(fps),
        "canvas_config": {"width": width, "height": height, "ratio": "9:16" if height > width else "16:9"},
        "materials": {
            "videos": videos_mat,
            "audios": audios_mat,
            "texts": texts_mat,
            "canvases": [],
            "effects": [],
            "transitions": [],
        },
        "tracks": tracks,
        "version": 360000,
    }

    draft_meta = {
        "draft_id": draft_id,
        "draft_name": project_name,
        "draft_fold_path": str(draft_dir.resolve()),
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_duration": _us(timeline_cursor_sec),
    }

    (draft_dir / "draft_content.json").write_text(
        json.dumps(draft_content, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    (draft_dir / "draft_meta_info.json").write_text(
        json.dumps(draft_meta, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    if srt_segments:
        write_srt_subtitles(srt_segments, draft_dir / f"{safe_name}.srt")

    # Optionally mirror straight into local CapCut Desktop drafts directory (Windows & macOS) if installed
    if also_copy_to_local_capcut:
        import shutil
        import sys

        cc_candidates: list[Path] = []
        if sys.platform == "darwin":
            cc_candidates.append(
                Path.home() / "Movies" / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft"
            )
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            cc_candidates.append(
                Path(local_app) / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft"
            )
        for cc_drafts in cc_candidates:
            if cc_drafts.exists():
                target_cc = cc_drafts / f"{safe_name}_MuseStudio"
                shutil.copytree(draft_dir, target_cc, dirs_exist_ok=True)
                break

    return draft_dir
