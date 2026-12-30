"""SRT and ASS subtitle generator with word-level timestamps, safe margins, and active-word highlight.

Produces:
- Clean .srt captions for sidecar download
- Styled .ass script (1080x1920 PlayRes) with large bold white outlined captions strictly
  inside the Shorts/Reels safe area (MarginL=100, MarginR=140, MarginV=380), active-word
  highlight when faster-whisper word timestamps are available, and optional opening hook overlay.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any


# Shorts / Reels safe zone constants (1080x1920 canvas)
SAFE_MARGIN_LEFT = 100
SAFE_MARGIN_RIGHT = 140
SAFE_MARGIN_BOTTOM = 380
CAPTION_FONT_SIZE = 78

# Opening hook safe zone (top band, strictly separated from bottom captions & center face)
HOOK_MARGIN_LEFT = 90
HOOK_MARGIN_RIGHT = 110
HOOK_MARGIN_TOP = 240
HOOK_FONT_SIZE = 68
HOOK_DURATION_SECONDS = 2.0

_SRT_TIME_RE = re.compile(
    r"^(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})$"
)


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


def normalize_word_timestamps(
    raw_words: list[dict[str, Any]] | None,
    duration_seconds: float,
) -> list[dict[str, Any]]:
    """Sanitize and clamp clip-relative word timestamps."""
    if not raw_words or duration_seconds <= 0.1:
        return []
    cleaned: list[dict[str, Any]] = []
    for item in raw_words:
        if not isinstance(item, dict):
            continue
        token = _escape_ass_text(str(item.get("word") or ""))
        if not token:
            continue
        try:
            start = max(0.0, float(item["start"]))
            end = min(duration_seconds, float(item["end"]))
        except (KeyError, TypeError, ValueError):
            continue
        if end <= start:
            continue
        cleaned.append({"word": token, "start": round(start, 3), "end": round(end, 3)})
    cleaned.sort(key=lambda w: (w["start"], w["end"]))
    return cleaned[:600]


def _group_words_into_cues(
    words: list[dict[str, Any]],
    max_words_per_cue: int = 4,
    max_gap_seconds: float = 0.65,
) -> list[dict[str, Any]]:
    """Group timed words into punchy 3-4 word vertical caption cues, breaking on pauses/punctuation."""
    cues: list[dict[str, Any]] = []
    bucket: list[dict[str, Any]] = []

    def flush() -> None:
        if not bucket:
            return
        cues.append(
            {
                "index": len(cues) + 1,
                "start": round(bucket[0]["start"], 3),
                "end": round(bucket[-1]["end"], 3),
                "text": " ".join(w["word"] for w in bucket),
                "words": list(bucket),
            }
        )
        bucket.clear()

    for word in words:
        if bucket:
            gap = word["start"] - bucket[-1]["end"]
            if gap >= max_gap_seconds or len(bucket) >= max_words_per_cue:
                flush()
        bucket.append(word)
        if bucket[-1]["word"].endswith((".", "?", "!")):
            flush()
    flush()
    return cues


def split_text_into_caption_cues(
    text: str,
    duration_seconds: float,
    max_words_per_cue: int = 4,
    span_start: float = 0.0,
    span_end: float | None = None,
) -> list[dict[str, Any]]:
    """Distribute transcript text evenly into punchy short-form caption cues."""
    cleaned = _escape_ass_text(text)
    if not cleaned or duration_seconds <= 0.4:
        return []

    words = cleaned.split()
    if not words:
        return []

    start_bound = max(0.0, min(span_start, duration_seconds - 0.1))
    end_bound = duration_seconds if span_end is None else max(start_bound + 0.3, min(duration_seconds, span_end))

    # Group into short 3-4 word chunks ideal for vertical 9:16 viewing
    chunks: list[str] = []
    for i in range(0, len(words), max_words_per_cue):
        chunks.append(" ".join(words[i : i + max_words_per_cue]))

    total_chars = max(1, sum(len(c) for c in chunks))
    cues: list[dict[str, Any]] = []
    cursor = start_bound
    usable_dur = max(0.3, end_bound - start_bound)

    for idx, chunk in enumerate(chunks):
        weight = len(chunk) / total_chars
        cue_dur = max(0.35, usable_dur * weight)
        end = min(end_bound, cursor + cue_dur)
        if idx == len(chunks) - 1:
            end = end_bound
        if end <= cursor:
            continue
        cues.append(
            {
                "index": idx + 1,
                "start": round(cursor, 3),
                "end": round(end, 3),
                "text": chunk,
                "words": [],
            }
        )
        cursor = end

    return cues


def build_caption_cues(
    transcript_excerpt: str,
    duration_seconds: float,
    *,
    word_timestamps: list[dict[str, Any]] | None = None,
    max_words_per_cue: int = 4,
) -> tuple[list[dict[str, Any]], str]:
    """Build caption cues using real word timestamps when available, reconciling user edits cleanly.

    Returns (cues, timing_mode) where timing_mode is 'word_timestamps' | 'estimated' | 'none'.
    """
    cleaned_text = _escape_ass_text(transcript_excerpt)
    edited_words = cleaned_text.split() if cleaned_text else []
    timed_words = normalize_word_timestamps(word_timestamps, duration_seconds)

    if timed_words:
        if not edited_words:
            # User cleared subtitle text -> disable captions
            return [], "none"
        if len(edited_words) == len(timed_words):
            # User fixed spelling/casing/punctuation while keeping word count -> keep exact Whisper timestamps!
            aligned = [
                {"word": edited_words[i], "start": timed_words[i]["start"], "end": timed_words[i]["end"]}
                for i in range(len(timed_words))
            ]
            return _group_words_into_cues(aligned, max_words_per_cue=max_words_per_cue), "word_timestamps"
        # User added/removed words -> preserve the spoken [first.start .. last.end] window from Whisper
        return (
            split_text_into_caption_cues(
                cleaned_text,
                duration_seconds,
                max_words_per_cue=max_words_per_cue,
                span_start=timed_words[0]["start"],
                span_end=timed_words[-1]["end"],
            ),
            "estimated",
        )

    if not edited_words:
        return [], "none"
    return (
        split_text_into_caption_cues(cleaned_text, duration_seconds, max_words_per_cue=max_words_per_cue),
        "estimated",
    )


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
    """Build 1080x1920 ASS script with large safe-area captions, active-word highlight & optional hook."""
    # Colors in ASS use &HAABBGGRR& format
    # Caption: crisp bold white (&H00FFFFFF), active word yellow (&H0000E5FF), black outline (&H00000000)
    header = f"""[Script Info]
Title: ClipAgent AI Subtitles
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{font_name},{CAPTION_FONT_SIZE},&H00FFFFFF,&H0000E5FF,&H00000000,&H90000000,-1,0,0,0,100,100,0.5,0,1,6,3,2,{SAFE_MARGIN_LEFT},{SAFE_MARGIN_RIGHT},{SAFE_MARGIN_BOTTOM},1
Style: Hook,{font_name},{HOOK_FONT_SIZE},&H00FFFFFF,&H0000FFFF,&H00121212,&HB0000000,-1,0,0,0,100,100,0.5,0,3,18,0,8,{HOOK_MARGIN_LEFT},{HOOK_MARGIN_RIGHT},{HOOK_MARGIN_TOP},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines: list[str] = [header]

    if hook_text and _escape_ass_text(hook_text):
        safe_hook = _escape_ass_text(hook_text)
        hook_end = min(max(0.5, duration_seconds), HOOK_DURATION_SECONDS)
        lines.append(
            f"Dialogue: 2,{_ass_timestamp(0.0)},{_ass_timestamp(hook_end)},Hook,,0,0,0,,{safe_hook}\n"
        )

    for cue in cues:
        cue_words = cue.get("words") or []
        if cue_words:
            # Emit per-word active highlight events inside the cue's exact spoken window
            for active_idx, active_w in enumerate(cue_words):
                ev_start = active_w["start"]
                ev_end = (
                    cue_words[active_idx + 1]["start"]
                    if active_idx + 1 < len(cue_words) and cue_words[active_idx + 1]["start"] > ev_start
                    else active_w["end"]
                )
                if ev_end <= ev_start:
                    continue
                rendered_tokens: list[str] = []
                for j, w in enumerate(cue_words):
                    safe_tok = _escape_ass_text(w["word"])
                    if not safe_tok:
                        continue
                    if j == active_idx:
                        rendered_tokens.append(r"{\c&H0000E5FF&}" + safe_tok + r"{\c&H00FFFFFF&}")
                    else:
                        rendered_tokens.append(safe_tok)
                if rendered_tokens:
                    lines.append(
                        f"Dialogue: 1,{_ass_timestamp(ev_start)},{_ass_timestamp(ev_end)},Caption,,0,0,0,,{' '.join(rendered_tokens)}\n"
                    )
        else:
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
    word_timestamps: list[dict[str, Any]] | None = None,
    hook_text: str | None = None,
    burn_subtitles: bool = True,
    include_hook: bool = True,
) -> dict[str, Any]:
    """Generate .srt and .ass files on disk for a clip."""
    output_dir.mkdir(parents=True, exist_ok=True)
    if burn_subtitles:
        cues, timing_mode = build_caption_cues(
            transcript_excerpt,
            duration_seconds,
            word_timestamps=word_timestamps,
        )
    else:
        cues, timing_mode = [], "none"

    srt_path: Path | None = None
    if cues:
        srt_file = output_dir / f"{clip_id}.srt"
        srt_file.write_text(build_srt_content(cues), encoding="utf-8")
        srt_path = srt_file

    ass_path: Path | None = None
    has_hook = bool(include_hook and hook_text and _escape_ass_text(hook_text))
    hook_end_seconds = min(max(0.5, duration_seconds), HOOK_DURATION_SECONDS) if has_hook else 0.0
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
        "cues": cues,
        "cue_count": len(cues),
        "timing_mode": timing_mode,
        "has_hook": has_hook,
        "hook_end_seconds": round(hook_end_seconds, 3),
    }


def _parse_srt_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 3600) + (int(m) * 60) + int(s)) * 1000 + int(ms)


def validate_srt_file(
    srt_path: Path | None,
    duration_seconds: float,
    *,
    tolerance_seconds: float = 0.6,
) -> dict[str, Any]:
    """Strictly verify an SRT subtitle file exists, parses cleanly, and has valid monotonic cues."""
    if not srt_path or not srt_path.is_file():
        return {"valid": False, "cue_count": 0, "issues": ["SRT subtitle file is missing."], "cues": []}

    raw = srt_path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return {"valid": False, "cue_count": 0, "issues": ["SRT subtitle file is empty."], "cues": []}

    blocks = [b.strip() for b in re.split(r"\r?\n\s*\r?\n", raw) if b.strip()]
    issues: list[str] = []
    parsed_cues: list[dict[str, Any]] = []
    prev_start_ms = -1
    max_allowed_ms = int(round(max(0.5, duration_seconds + tolerance_seconds) * 1000))

    for block_idx, block in enumerate(blocks, start=1):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) < 3:
            issues.append(f"Block {block_idx} is malformed (fewer than 3 lines).")
            continue
        match = _SRT_TIME_RE.match(lines[1])
        if not match:
            issues.append(f"Block {block_idx} has invalid timestamp line: '{lines[1]}'.")
            continue
        g = match.groups()
        start_ms = _parse_srt_ms(g[0], g[1], g[2], g[3])
        end_ms = _parse_srt_ms(g[4], g[5], g[6], g[7])
        text = " ".join(lines[2:]).strip()
        if not text:
            issues.append(f"Block {block_idx} has empty subtitle text.")
            continue
        if end_ms <= start_ms:
            issues.append(f"Block {block_idx} end timestamp ({end_ms}ms) <= start ({start_ms}ms).")
            continue
        if start_ms < prev_start_ms:
            issues.append(f"Block {block_idx} timestamps are not monotonic.")
            continue
        if duration_seconds > 0.4 and end_ms > max_allowed_ms:
            issues.append(
                f"Block {block_idx} ends at {end_ms / 1000.0:.2f}s beyond clip duration {duration_seconds:.2f}s."
            )
            continue
        prev_start_ms = start_ms
        parsed_cues.append(
            {
                "index": block_idx,
                "start": round(start_ms / 1000.0, 3),
                "end": round(end_ms / 1000.0, 3),
                "text": text,
            }
        )

    if not parsed_cues and not issues:
        issues.append("No valid subtitle cues parsed from SRT file.")

    return {
        "valid": len(parsed_cues) > 0 and len(issues) == 0,
        "cue_count": len(parsed_cues),
        "issues": issues,
        "cues": parsed_cues,
    }


def check_hook_subtitle_separation(canvas_height: int = 1920) -> dict[str, Any]:
    """Verify the rendered ASS Hook band (top) and Caption band (bottom) never overlap."""
    # Conservative 3-line height estimate including outline box padding
    hook_top_px = HOOK_MARGIN_TOP
    hook_bottom_px = HOOK_MARGIN_TOP + int(HOOK_FONT_SIZE * 3.1) + 40
    caption_bottom_px = canvas_height - SAFE_MARGIN_BOTTOM
    caption_top_px = caption_bottom_px - int(CAPTION_FONT_SIZE * 3.1) - 30
    gap_px = caption_top_px - hook_bottom_px
    return {
        "overlaps": gap_px <= 40,
        "gap_px": int(gap_px),
        "hook_band_y": [int(hook_top_px), int(hook_bottom_px)],
        "caption_band_y": [int(caption_top_px), int(caption_bottom_px)],
    }


def escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape a filesystem path for FFmpeg's libass/subtitles filter on Windows & POSIX."""
    posix = path.resolve().as_posix()
    # Escape Windows drive colon (C:/ -> C\:/) and special filter chars
    posix = posix.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    posix = posix.replace(",", "\\,").replace("[", "\\[").replace("]", "\\]")
    return posix
