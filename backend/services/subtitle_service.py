"""SRT and ASS subtitle generator with Shorts/Reels safe margins and opening hooks.

Produces:
- Clean .srt captions for sidecar download
- Styled .ass script (1080x1920 PlayRes) with bold white outlined captions at the
  bottom safe zone and optional punchy opening hook overlay for the first 3 seconds.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any


def _srt_timestamp(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hrs = ms_total // 3_600_000
    mins = (ms_total % 3_600_000) // 60_000
    secs = (ms_total % 60_000) // 1000
    ms = ms_total % 1000
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def _ass_timestamp(seconds: float) -> str:
    cs_total = max(0, int(round(seconds * 100)))
    hrs = cs_total // 360_000
    mins = (cs_total % 360_000) // 6000
    secs = (cs_total % 6000) // 100
    cs = cs_total % 100
    return f"{hrs}:{mins:02d}:{secs:02d}.{cs:02d}"


def _escape_ass_text(raw: str) -> str:
    """Strip ASS override braces and normalize whitespace so user text cannot break formatting."""
    cleaned = re.sub(r"[{}]", "", raw or "")
    cleaned = cleaned.replace("\\", " ").replace("\r\n", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def split_text_into_caption_cues(
    text: str,
    duration_seconds: float,
    max_words_per_cue: int = 5,
) -> list[dict[str, Any]]:
    """Distribute transcript text evenly into punchy short-form caption cues."""
    cleaned = _escape_ass_text(text)
    if not cleaned or duration_seconds <= 0.4:
        return []

    words = cleaned.split()
    if not words:
        return []

    # Group into short 3-5 word chunks ideal for vertical 9:16 viewing
    chunks: list[str] = []
    for i in range(0, len(words), max_words_per_cue):
        chunks.append(" ".join(words[i : i + max_words_per_cue]))

    total_chars = max(1, sum(len(c) for c in chunks))
    cues: list[dict[str, Any]] = []
    cursor = 0.0
    usable_dur = max(0.5, duration_seconds - 0.1)

    for idx, chunk in enumerate(chunks):
        weight = len(chunk) / total_chars
        cue_dur = max(0.55, usable_dur * weight)
        end = min(duration_seconds, cursor + cue_dur)
        if idx == len(chunks) - 1:
            end = duration_seconds
        if end <= cursor:
            continue
        cues.append(
            {
                "index": idx + 1,
                "start": round(cursor, 3),
                "end": round(end, 3),
                "text": chunk,
            }
        )
        cursor = end

    return cues


def build_srt_content(cues: list[dict[str, Any]]) -> str:
    if not cues:
        return ""
    blocks: list[str] = []
    for idx, cue in enumerate(cues, start=1):
        blocks.append(
            f"{idx}\n"
            f"{_srt_timestamp(cue['start'])} --> {_srt_timestamp(cue['end'])}\n"
            f"{cue['text']}\n"
        )
    return "\n".join(blocks)


def build_ass_content(
    cues: list[dict[str, Any]],
    *,
    hook_text: str | None = None,
    duration_seconds: float = 30.0,
    font_name: str = "DejaVu Sans",
) -> str:
    """Build 1080x1920 ASS script with bold white captions & optional top opening hook."""
    # Colors in ASS use &HAABBGGRR& format
    # White primary, black outline, translucent dark shadow
    header = f"""[Script Info]
Title: ClipAgent AI Subtitles
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{font_name},64,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0.5,0,1,5,2,2,80,80,280,1
Style: Hook,{font_name},68,&H00FFFFFF,&H0000FFFF,&H00121212,&HB0000000,-1,0,0,0,100,100,0.5,0,3,18,0,8,90,90,230,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines: list[str] = [header]

    if hook_text and _escape_ass_text(hook_text):
        safe_hook = _escape_ass_text(hook_text)
        hook_end = min(max(1.8, duration_seconds), 3.0)
        lines.append(
            f"Dialogue: 2,{_ass_timestamp(0.0)},{_ass_timestamp(hook_end)},Hook,,0,0,0,,{safe_hook}\n"
        )

    for cue in cues:
        safe_text = _escape_ass_text(cue["text"])
        if not safe_text:
            continue
        lines.append(
            f"Dialogue: 1,{_ass_timestamp(cue['start'])},{_ass_timestamp(cue['end'])},Caption,,0,0,0,,{safe_text}\n"
        )

    return "".join(lines)


def write_clip_subtitles(
    *,
    output_dir: Path,
    clip_id: str,
    transcript_excerpt: str,
    duration_seconds: float,
    hook_text: str | None = None,
    burn_subtitles: bool = True,
    include_hook: bool = True,
) -> dict[str, Any]:
    """Generate .srt and .ass files on disk for a clip."""
    output_dir.mkdir(parents=True, exist_ok=True)
    cues = split_text_into_caption_cues(transcript_excerpt, duration_seconds) if burn_subtitles else []

    srt_path: Path | None = None
    if cues:
        srt_file = output_dir / f"{clip_id}.srt"
        srt_file.write_text(build_srt_content(cues), encoding="utf-8")
        srt_path = srt_file

    ass_path: Path | None = None
    has_hook = bool(include_hook and hook_text and _escape_ass_text(hook_text))
    if cues or has_hook:
        ass_file = output_dir / f"{clip_id}.ass"
        ass_text = build_ass_content(
            cues,
            hook_text=hook_text if has_hook else None,
            duration_seconds=duration_seconds,
        )
        ass_file.write_text(ass_text, encoding="utf-8")
        ass_path = ass_file

    return {
        "srt_path": srt_path,
        "ass_path": ass_path,
        "cue_count": len(cues),
        "has_hook": has_hook,
    }


def escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape a filesystem path for FFmpeg's libass/subtitles filter on Windows & POSIX."""
    posix = path.resolve().as_posix()
    # Escape Windows drive colon (C:/ -> C\:/) and special filter chars
    posix = posix.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    posix = posix.replace(",", "\\,").replace("[", "\\[").replace("]", "\\]")
    return posix
