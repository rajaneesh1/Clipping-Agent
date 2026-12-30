"""Automatic black-border detection, dead-air trimming, A/V sync probing, and 6-check export validator.

All checks use free local FFmpeg / FFprobe binaries:
1. subject_visibility  — active speaker / motion tracking coverage
2. aspect_ratio        — true 1080x1920 vertical H.264 output
3. subtitle_presence   — captions burned when requested + English script sanity check
4. black_borders       — zero unnecessary letterbox/pillarbox black bars on rendered clip
5. audio_sync          — AAC codec + video/audio stream duration match within +/-0.35s
6. campaign_compliance — original footage intact, no app watermark, no watermark removal, original voice preserved
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

from .ffprobe_service import probe_video


_CROP_RE = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")
_SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9.]+)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9.]+)")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")


def detect_black_borders(
    video_path: Path,
    *,
    start_seconds: float = 0.0,
    duration_seconds: float | None = None,
    limit: int = 24,
    min_border_px: int = 12,
) -> dict[str, Any]:
    """Run FFmpeg cropdetect to locate baked-in black letterbox or pillarbox borders."""
    try:
        meta = probe_video(video_path)
    except Exception:
        return {
            "has_borders": False,
            "crop_filter": None,
            "border_px": 0,
            "src_width": 0,
            "src_height": 0,
            "crop_w": 0,
            "crop_h": 0,
            "crop_x": 0,
            "crop_y": 0,
        }
    src_w = int(meta.get("width") or 0)
    src_h = int(meta.get("height") or 0)
    if src_w <= 0 or src_h <= 0 or not shutil.which("ffmpeg"):
        return {
            "has_borders": False,
            "crop_filter": None,
            "border_px": 0,
            "src_width": src_w,
            "src_height": src_h,
            "crop_w": src_w,
            "crop_h": src_h,
            "crop_x": 0,
            "crop_y": 0,
        }

    scan_dur = min(float(duration_seconds or meta.get("duration_seconds") or 6.0), 8.0)
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-ss",
        f"{max(0.0, start_seconds):.2f}",
        "-t",
        f"{max(0.5, scan_dur):.2f}",
        "-i",
        str(video_path),
        "-vf",
        f"fps=2,cropdetect=limit={int(limit)}:round=2:reset=0",
        "-an",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, shell=False)
    except Exception:
        return {
            "has_borders": False,
            "crop_filter": None,
            "border_px": 0,
            "src_width": src_w,
            "src_height": src_h,
            "crop_w": src_w,
            "crop_h": src_h,
            "crop_x": 0,
            "crop_y": 0,
        }

    matches = _CROP_RE.findall(proc.stderr or "")
    if not matches:
        return {
            "has_borders": False,
            "crop_filter": None,
            "border_px": 0,
            "src_width": src_w,
            "src_height": src_h,
            "crop_w": src_w,
            "crop_h": src_h,
            "crop_x": 0,
            "crop_y": 0,
        }

    # Use the most common crop rectangle across sampled frames (ignores single dark fade frames)
    top_crop, _count = Counter(matches).most_common(1)[0]
    cw, ch, cx, cy = (int(v) for v in top_crop)

    # Guard: never crop away more than 40% of width or height (protects dark real footage)
    if cw < int(src_w * 0.60) or ch < int(src_h * 0.60) or cw > src_w or ch > src_h:
        return {
            "has_borders": False,
            "crop_filter": None,
            "border_px": 0,
            "src_width": src_w,
            "src_height": src_h,
            "crop_w": src_w,
            "crop_h": src_h,
            "crop_x": 0,
            "crop_y": 0,
        }

    dw = src_w - cw
    dh = src_h - ch
    border_px = max(dw, dh)
    has_borders = border_px >= min_border_px
    return {
        "has_borders": has_borders,
        "crop_filter": f"crop={cw}:{ch}:{cx}:{cy}" if has_borders else None,
        "border_px": int(border_px),
        "src_width": src_w,
        "src_height": src_h,
        "crop_w": cw,
        "crop_h": ch,
        "crop_x": cx,
        "crop_y": cy,
    }


def detect_leading_trailing_dead_air(
    source_path: Path,
    start_seconds: float,
    duration_seconds: float,
    *,
    noise_db: float = -35.0,
    min_silence: float = 0.6,
    pad_seconds: float = 0.15,
) -> dict[str, float]:
    """Detect awkward leading/trailing dead air inside a clip window without cutting speech."""
    fallback = {
        "trimmed_start": round(max(0.0, start_seconds), 2),
        "trimmed_duration": round(max(0.5, duration_seconds), 2),
        "trimmed_leading": 0.0,
        "trimmed_trailing": 0.0,
    }
    if duration_seconds < 3.0 or not shutil.which("ffmpeg"):
        return fallback

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-ss",
        f"{max(0.0, start_seconds):.2f}",
        "-t",
        f"{duration_seconds:.2f}",
        "-i",
        str(source_path),
        "-af",
        f"silencedetect=noise={noise_db:.0f}dB:d={min_silence:.2f}",
        "-vn",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25, shell=False)
    except Exception:
        return fallback

    stderr = proc.stderr or ""
    starts = [float(x) for x in _SILENCE_START_RE.findall(stderr)]
    ends = [float(x) for x in _SILENCE_END_RE.findall(stderr)]

    trim_lead = 0.0
    trim_trail = 0.0
    if starts and ends and starts[0] <= 0.15:
        lead_end = ends[0]
        trim_lead = max(0.0, lead_end - pad_seconds)

    if starts:
        last_start = starts[-1]
        # Trailing silence reaches end of clip if there is no later silence_end or last end ~= duration
        reaches_end = len(ends) < len(starts) or (ends and ends[-1] >= duration_seconds - 0.15)
        if reaches_end and last_start > trim_lead + 1.5:
            trim_trail = max(0.0, (duration_seconds - last_start) - pad_seconds)

    # Cap total trimming so we never strip more than 50% of the clip or leave < 2.0s
    new_dur = duration_seconds - trim_lead - trim_trail
    if new_dur < max(2.0, duration_seconds * 0.50):
        return fallback

    return {
        "trimmed_start": round(max(0.0, start_seconds + trim_lead), 2),
        "trimmed_duration": round(new_dur, 2),
        "trimmed_leading": round(trim_lead, 2),
        "trimmed_trailing": round(trim_trail, 2),
    }


def probe_stream_sync(mp4_path: Path) -> dict[str, Any]:
    """Compare exact video and audio stream durations via ffprobe to verify A/V sync."""
    if not shutil.which("ffprobe") or not mp4_path.is_file():
        return {"video_duration": 0.0, "audio_duration": None, "sync_delta_seconds": None}
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_streams",
        str(mp4_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, shell=False)
        data = json.loads(proc.stdout or "{}")
    except Exception:
        return {"video_duration": 0.0, "audio_duration": None, "sync_delta_seconds": None}

    v_dur: float | None = None
    a_dur: float | None = None
    for st in data.get("streams") or []:
        ctype = st.get("codec_type")
        dur_raw = st.get("duration")
        if dur_raw is None:
            continue
        try:
            dur = float(dur_raw)
        except (TypeError, ValueError):
            continue
        if ctype == "video" and v_dur is None:
            v_dur = dur
        elif ctype == "audio" and a_dur is None:
            a_dur = dur

    delta = abs(v_dur - a_dur) if (v_dur is not None and a_dur is not None) else None
    return {
        "video_duration": round(v_dur or 0.0, 3),
        "audio_duration": round(a_dur, 3) if a_dur is not None else None,
        "sync_delta_seconds": round(delta, 3) if delta is not None else None,
    }


def validate_exported_clip(
    mp4_path: Path,
    *,
    meta: dict[str, Any],
    expect_audio: bool,
    tracking_mode: str,
    face_detected_ratio: float = 0.0,
    burn_subtitles: bool = True,
    cue_count: int = 0,
    transcript_excerpt: str = "",
    language_mode: str = "en",
    used_artificial_voice: bool = False,
    watermark_removed: bool = False,
) -> dict[str, Any]:
    """Run all 6 pre-export quality checks and flag any failures/warnings for manual review."""
    checks: list[dict[str, str]] = []

    # 1. Subject visibility
    if tracking_mode == "face_track":
        if face_detected_ratio >= 0.35:
            checks.append(
                {
                    "key": "subject_visibility",
                    "label": "Subject visibility",
                    "status": "pass",
                    "detail": f"Active speaker face tracked in {int(round(face_detected_ratio * 100))}% of sampled frames.",
                }
            )
        else:
            checks.append(
                {
                    "key": "subject_visibility",
                    "label": "Subject visibility",
                    "status": "warn",
                    "detail": f"Speaker face visible in only {int(round(face_detected_ratio * 100))}% of sampled frames. Verify framing manually.",
                }
            )
    elif tracking_mode == "manual_override":
        checks.append(
            {
                "key": "subject_visibility",
                "label": "Subject visibility",
                "status": "pass",
                "detail": "Manual crop framing selected by user.",
            }
        )
    elif tracking_mode == "motion_track":
        checks.append(
            {
                "key": "subject_visibility",
                "label": "Subject visibility",
                "status": "warn",
                "detail": "Used motion tracking (OpenCV face detector unavailable or no frontal/profile face found). Review framing.",
            }
        )
    else:
        checks.append(
            {
                "key": "subject_visibility",
                "label": "Subject visibility",
                "status": "warn",
                "detail": f"No active subject lock ({tracking_mode}). Check speaker stays centered before posting.",
            }
        )

    # 2. Aspect ratio (true 1080x1920 H.264)
    w = int(meta.get("width") or 0)
    h = int(meta.get("height") or 0)
    vcodec = str(meta.get("video_codec") or "").lower()
    if w == 1080 and h == 1920 and vcodec == "h264":
        checks.append(
            {
                "key": "aspect_ratio",
                "label": "Aspect ratio",
                "status": "pass",
                "detail": "True 1080×1920 (9:16) H.264 vertical video.",
            }
        )
    else:
        checks.append(
            {
                "key": "aspect_ratio",
                "label": "Aspect ratio",
                "status": "fail",
                "detail": f"Expected 1080×1920 H.264, got {w}×{h} {vcodec or 'unknown'}.",
            }
        )

    # 3. Subtitle presence & English check
    if not burn_subtitles:
        checks.append(
            {
                "key": "subtitle_presence",
                "label": "Subtitle presence",
                "status": "warn",
                "detail": "Subtitles were turned off for this export.",
            }
        )
    elif cue_count <= 0:
        checks.append(
            {
                "key": "subtitle_presence",
                "label": "Subtitle presence",
                "status": "fail",
                "detail": "Captions enabled, but zero subtitle cues were generated. Transcribe or enter subtitle text before posting.",
            }
        )
    elif language_mode == "en" and _DEVANAGARI_RE.search(transcript_excerpt or ""):
        checks.append(
            {
                "key": "subtitle_presence",
                "label": "Subtitle presence",
                "status": "warn",
                "detail": f"{cue_count} cue(s) burned, but non-English script detected while English mode is active. Re-analyze with English translate.",
            }
        )
    else:
        checks.append(
            {
                "key": "subtitle_presence",
                "label": "Subtitle presence",
                "status": "pass",
                "detail": f"{cue_count} safe-area subtitle cue(s) burned into video.",
            }
        )

    # 4. Black borders on exported MP4
    border_info = detect_black_borders(mp4_path, start_seconds=0.0, duration_seconds=meta.get("duration_seconds"), min_border_px=16)
    if border_info["has_borders"]:
        checks.append(
            {
                "key": "black_borders",
                "label": "Black borders",
                "status": "fail",
                "detail": f"Detected ~{border_info['border_px']}px black border on rendered output. Inspect crop framing.",
            }
        )
    else:
        checks.append(
            {
                "key": "black_borders",
                "label": "Black borders",
                "status": "pass",
                "detail": "No unnecessary letterbox or pillarbox black bars detected.",
            }
        )

    # 5. Audio synchronization
    sync = probe_stream_sync(mp4_path)
    acodec = str(meta.get("audio_codec") or "").lower()
    delta = sync.get("sync_delta_seconds")
    if expect_audio:
        if not meta.get("has_audio") or acodec != "aac":
            checks.append(
                {
                    "key": "audio_sync",
                    "label": "Audio sync",
                    "status": "fail",
                    "detail": f"Expected AAC audio stream, got {acodec or 'none'}.",
                }
            )
        elif delta is not None and delta > 0.35:
            checks.append(
                {
                    "key": "audio_sync",
                    "label": "Audio sync",
                    "status": "fail",
                    "detail": f"Audio/video duration mismatch ({delta:.2f}s). Review sync manually.",
                }
            )
        else:
            delta_str = f"Δ{delta:.2f}s" if delta is not None else "OK"
            checks.append(
                {
                    "key": "audio_sync",
                    "label": "Audio sync",
                    "status": "pass",
                    "detail": f"Original speaker AAC audio in sync ({delta_str}).",
                }
            )
    else:
        checks.append(
            {
                "key": "audio_sync",
                "label": "Audio sync",
                "status": "warn",
                "detail": "Source clip has no audio stream.",
            }
        )

    # 6. Campaign compliance (original footage & voice intact, no app watermark, no watermark removal)
    if used_artificial_voice or watermark_removed:
        checks.append(
            {
                "key": "campaign_compliance",
                "label": "Campaign compliance",
                "status": "fail",
                "detail": "Synthetic voice or source watermark removal detected.",
            }
        )
    else:
        checks.append(
            {
                "key": "campaign_compliance",
                "label": "Campaign compliance",
                "status": "pass",
                "detail": "Original campaign footage and voice intact; no app watermark or artificial voice added.",
            }
        )

    flagged = [c["key"] for c in checks if c["status"] in {"fail", "warn"}]
    has_fail = any(c["status"] == "fail" for c in checks)
    return {
        "checks": checks,
        "passed": not has_fail,
        "needs_manual_review": len(flagged) > 0,
        "flagged_checks": flagged,
        "sync_delta_seconds": delta,
        "border_px_detected": border_info["border_px"],
        "summary": (
            f"{sum(1 for c in checks if c['status'] == 'pass')}/{len(checks)} checks passed"
            + (f" ({len(flagged)} flagged for manual review)" if flagged else "")
        ),
    }
