from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from engine.audio_ops import WordTiming


@dataclass
class TimelineSubtitleSegment:
    scene_order: int
    start_sec: float
    end_sec: float
    text: str
    words: list[WordTiming] = field(default_factory=list)


def _fmt_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hrs, rem = divmod(ms_total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def _fmt_ass_time(seconds: float) -> str:
    cs_total = max(0, int(round(seconds * 100)))
    hrs, rem = divmod(cs_total, 360_000)
    mins, rem = divmod(rem, 6_000)
    secs, cs = divmod(rem, 100)
    return f"{hrs:d}:{mins:02d}:{secs:02d}.{cs:02d}"


def _escape_ass_text(raw: str) -> str:
    return raw.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", "\\N")


def write_srt_subtitles(
    segments: list[TimelineSubtitleSegment],
    output_srt_path: str | Path,
) -> Path:
    dest = Path(output_srt_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    blocks: list[str] = []
    for idx, seg in enumerate(segments, start=1):
        if not seg.text.strip():
            continue
        blocks.append(
            f"{idx}\n{_fmt_srt_time(seg.start_sec)} --> {_fmt_srt_time(seg.end_sec)}\n{seg.text.strip()}\n"
        )
    dest.write_text("\n".join(blocks), encoding="utf-8")
    return dest


def write_karaoke_ass_subtitles(
    segments: list[TimelineSubtitleSegment],
    output_ass_path: str | Path,
    *,
    width: int = 1280,
    height: int = 720,
) -> Path:
    """
    Feature [05]: Dynamic Karaoke SubStation Alpha (.ass) generator for TikTok/Reels/Shorts.
    Highlights spoken words in bright gold (&H0000D7FF) over crisp white (&H00FFFFFF) with bold black stroke.
    Automatically scales font size and bottom margin for both 16:9 horizontal and 9:16 vertical videos.
    """
    dest = Path(output_ass_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    is_vertical = height > width
    font_size = max(36, int(height * (0.042 if is_vertical else 0.062)))
    margin_v = int(height * (0.14 if is_vertical else 0.07))
    margin_lr = int(width * 0.08)

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: KaraokeViral,Segoe UI,{font_size},&H0000D7FF,&H00FFFFFF,&H00000000,&H64000000,"
        f"-1,0,0,0,100,100,0,0,1,3.2,1.2,2,{margin_lr},{margin_lr},{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    events: list[str] = []
    # Split long lines into readable chunks of at most 8 words so captions pop dynamically like Reels/TikTok
    max_words_per_chunk = 6 if is_vertical else 9

    for seg in segments:
        if not seg.text.strip():
            continue
        if seg.words:
            chunks = [
                seg.words[i : i + max_words_per_chunk]
                for i in range(0, len(seg.words), max_words_per_chunk)
            ]
            for chunk in chunks:
                c_start = seg.start_sec + chunk[0].start_sec
                c_end = min(seg.end_sec, seg.start_sec + chunk[-1].end_sec + 0.08)
                if c_end <= c_start:
                    c_end = c_start + 0.4
                karaoke_tokens: list[str] = []
                prev_end = chunk[0].start_sec
                for w in chunk:
                    gap_cs = max(0, int(round((w.start_sec - prev_end) * 100)))
                    if gap_cs > 0:
                        karaoke_tokens.append(f"{{\\k{gap_cs}}}")
                    dur_cs = max(6, int(round((w.end_sec - w.start_sec) * 100)))
                    karaoke_tokens.append(f"{{\\kf{dur_cs}}}{_escape_ass_text(w.word)}")
                    prev_end = w.end_sec
                line_text = " ".join(karaoke_tokens)
                events.append(
                    f"Dialogue: 0,{_fmt_ass_time(c_start)},{_fmt_ass_time(c_end)},KaraokeViral,,0,0,0,,{line_text}"
                )
        else:
            dur_cs = max(20, int(round((seg.end_sec - seg.start_sec) * 100)))
            safe_txt = _escape_ass_text(seg.text.strip())
            events.append(
                f"Dialogue: 0,{_fmt_ass_time(seg.start_sec)},{_fmt_ass_time(seg.end_sec)},"
                f"KaraokeViral,,0,0,0,,{{\\kf{dur_cs}}}{safe_txt}"
            )

    dest.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return dest
