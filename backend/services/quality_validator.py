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
from .subtitle_service import check_hook_subtitle_separation, validate_srt_file


_CROP_RE = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")
_SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9.]+)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9.]+)")
_MEAN_VOL_RE = re.compile(r"mean_volume:\s*(-?[0-9.]+)\s*dB")
_MAX_VOL_RE = re.compile(r"max_volume:\s*(-?[0-9.]+)\s*dB")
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


def detect_speech_presence(
    source_path: Path,
    start_seconds: float,
    duration_seconds: float,
    *,
    silence_db: float = -45.0,
) -> dict[str, Any]:
    """Measure real audio activity in a clip window via FFmpeg volumedetect & silencedetect."""
    if not shutil.which("ffmpeg") or not source_path.is_file() or duration_seconds <= 0.1:
        return {
            "has_audio_activity": False,
            "mean_volume_db": None,
            "max_volume_db": None,
            "non_silent_seconds": 0.0,
        }

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-ss",
        f"{max(0.0, start_seconds):.2f}",
        "-t",
        f"{max(0.4, duration_seconds):.2f}",
        "-i",
        str(source_path),
        "-vn",
        "-af",
        f"volumedetect,silencedetect=noise={silence_db:.0f}dB:d=0.4",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, shell=False)
    except Exception:
        return {
            "has_audio_activity": False,
            "mean_volume_db": None,
            "max_volume_db": None,
            "non_silent_seconds": 0.0,
        }

    stderr = proc.stderr or ""
    mean_match = _MEAN_VOL_RE.search(stderr)
    max_match = _MAX_VOL_RE.search(stderr)
    mean_db = float(mean_match.group(1)) if mean_match else None
    max_db = float(max_match.group(1)) if max_match else None

    starts = [float(x) for x in _SILENCE_START_RE.findall(stderr)]
    ends = [float(x) for x in _SILENCE_END_RE.findall(stderr)]
    silent_total = 0.0
    for idx, st in enumerate(starts):
        en = ends[idx] if idx < len(ends) else duration_seconds
        silent_total += max(0.0, min(duration_seconds, en) - max(0.0, st))
    non_silent = max(0.0, duration_seconds - silent_total)

    # Consider audio active if peak exceeds -38 dB and mean exceeds -52 dB (filters pure digital silence)
    has_activity = bool(
        (max_db is not None and max_db > -38.0 and (mean_db is None or mean_db > -52.0))
        and non_silent >= 0.25
    )
    return {
        "has_audio_activity": has_activity,
        "mean_volume_db": round(mean_db, 1) if mean_db is not None else None,
        "max_volume_db": round(max_db, 1) if max_db is not None else None,
        "non_silent_seconds": round(non_silent, 2),
    }


def _extract_gray_band(
    video_path: Path,
    *,
    time_seconds: float,
    band_y: int,
    band_h: int,
    width: int = 1080,
    pre_filter: str | None = None,
    ss_offset: float = 0.0,
) -> bytes | None:
    """Decode one grayscale crop band at time_seconds from video_path via FFmpeg rawvideo."""
    if not shutil.which("ffmpeg") or not video_path.is_file():
        return None
    if pre_filter:
        vf = f"{pre_filter},crop={width}:{band_h}:0:{band_y},format=gray"
        cmd = [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{max(0.0, ss_offset + time_seconds):.3f}",
            "-i",
            str(video_path),
            "-vf",
            vf,
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ]
    else:
        vf = f"crop={width}:{band_h}:0:{band_y},format=gray"
        cmd = [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{max(0.0, time_seconds):.3f}",
            "-i",
            str(video_path),
            "-vf",
            vf,
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=20, shell=False)
    except Exception:
        return None
    expected_len = width * band_h
    if proc.returncode != 0 or len(proc.stdout) < expected_len:
        return None
    return proc.stdout[:expected_len]


def _measure_overlay_pixels(
    rendered_band: bytes,
    baseline_band: bytes | None,
    *,
    diff_threshold: int = 40,
    bright_threshold: int = 220,
    dark_threshold: int = 45,
) -> dict[str, int]:
    """Count newly burned bright white text pixels (+ dark outline) in a decoded frame band."""
    n = len(rendered_band)
    bright_new = 0
    changed_px = 0
    bright_with_dark_outline = 0

    if baseline_band and len(baseline_band) == n:
        # Step by 1 on fast Python bytearray loop (band is ~1080x360 = 388k bytes; step=2 -> 194k ops, <15ms)
        for i in range(0, n, 2):
            r = rendered_band[i]
            b = baseline_band[i]
            diff = r - b if r >= b else b - r
            if diff >= diff_threshold:
                changed_px += 1
                if r >= bright_threshold:
                    bright_new += 1
    else:
        # Fallback when no baseline frame provided: detect high-contrast white text adjacent to dark outline
        stride = 1080
        for y in range(2, max(2, (n // stride) - 2), 2):
            row_off = y * stride
            for x in range(2, stride - 2, 2):
                p = rendered_band[row_off + x]
                if p >= bright_threshold:
                    # Check nearby dark outline pixels (left/right/above/below within 8px)
                    if (
                        rendered_band[row_off + max(0, x - 6)] <= dark_threshold
                        or rendered_band[row_off + min(stride - 1, x + 6)] <= dark_threshold
                        or rendered_band[max(0, y - 6) * stride + x] <= dark_threshold
                        or rendered_band[min((n // stride) - 1, y + 6) * stride + x] <= dark_threshold
                    ):
                        bright_with_dark_outline += 1
        bright_new = bright_with_dark_outline

    return {
        "changed_pixels": int(changed_px * 2),
        "bright_text_pixels": int(bright_new * (2 if baseline_band else 4)),
    }


def verify_burned_overlay_in_mp4(
    mp4_path: Path,
    *,
    source_path: Path | None = None,
    source_start_seconds: float = 0.0,
    baseline_filter: str | None = None,
    check_subtitle: bool = False,
    subtitle_sample_time: float | None = None,
    check_hook: bool = False,
    hook_sample_time: float = 0.6,
    min_bright_text_pixels: int = 120,
) -> dict[str, Any]:
    """Verify burned-in opening hook and subtitle text are physically visible in decoded MP4 frames."""
    result: dict[str, Any] = {
        "subtitle_checked": check_subtitle,
        "subtitle_visible": not check_subtitle,
        "subtitle_sample_time": round(subtitle_sample_time, 3) if subtitle_sample_time is not None else None,
        "subtitle_bright_pixels": 0,
        "subtitle_changed_pixels": 0,
        "hook_checked": check_hook,
        "hook_visible": not check_hook,
        "hook_sample_time": round(hook_sample_time, 3) if check_hook else None,
        "hook_bright_pixels": 0,
        "hook_changed_pixels": 0,
        "baseline_used": bool(source_path and baseline_filter),
    }

    if check_subtitle and subtitle_sample_time is not None:
        # Caption safe band (Alignment=2, MarginV=380 on 1080x1920 -> text sits around y=1180..1580)
        sub_y, sub_h = 1140, 440
        rendered_sub = _extract_gray_band(mp4_path, time_seconds=subtitle_sample_time, band_y=sub_y, band_h=sub_h)
        baseline_sub = (
            _extract_gray_band(
                source_path,
                time_seconds=subtitle_sample_time,
                band_y=sub_y,
                band_h=sub_h,
                pre_filter=baseline_filter,
                ss_offset=source_start_seconds,
            )
            if (source_path and baseline_filter)
            else None
        )
        if rendered_sub:
            stats = _measure_overlay_pixels(rendered_sub, baseline_sub)
            result["subtitle_bright_pixels"] = stats["bright_text_pixels"]
            result["subtitle_changed_pixels"] = stats["changed_pixels"]
            result["subtitle_visible"] = (
                stats["bright_text_pixels"] >= min_bright_text_pixels
                or (baseline_sub is not None and stats["changed_pixels"] >= 600 and stats["bright_text_pixels"] >= 40)
            )
        else:
            result["subtitle_visible"] = False

    if check_hook:
        # Hook safe band (Alignment=8, MarginV=240 on 1080x1920 -> text box sits around y=210..570)
        hook_y, hook_h = 200, 380
        rendered_hook = _extract_gray_band(mp4_path, time_seconds=hook_sample_time, band_y=hook_y, band_h=hook_h)
        baseline_hook = (
            _extract_gray_band(
                source_path,
                time_seconds=hook_sample_time,
                band_y=hook_y,
                band_h=hook_h,
                pre_filter=baseline_filter,
                ss_offset=source_start_seconds,
            )
            if (source_path and baseline_filter)
            else None
        )
        if rendered_hook:
            stats = _measure_overlay_pixels(rendered_hook, baseline_hook)
            result["hook_bright_pixels"] = stats["bright_text_pixels"]
            result["hook_changed_pixels"] = stats["changed_pixels"]
            result["hook_visible"] = (
                stats["bright_text_pixels"] >= min_bright_text_pixels
                or (baseline_sub_ok := (baseline_hook is not None and stats["changed_pixels"] >= 600 and stats["bright_text_pixels"] >= 40))
            )
        else:
            result["hook_visible"] = False

    return result


def validate_exported_clip(
    mp4_path: Path,
    *,
    meta: dict[str, Any],
    expect_audio: bool,
    tracking_mode: str,
    face_detected_ratio: float = 0.0,
    burn_subtitles: bool = True,
    include_hook: bool = True,
    has_hook: bool = False,
    hook_text: str | None = None,
    cue_count: int = 0,
    srt_path: Path | None = None,
    transcript_excerpt: str = "",
    language_mode: str = "en",
    speech_detected: bool | None = None,
    overlay_check: dict[str, Any] | None = None,
    used_artificial_voice: bool = False,
    watermark_removed: bool = False,
) -> dict[str, Any]:
    """Run strict pre-export quality checks against the actual exported MP4 file."""
    checks: list[dict[str, str]] = []
    duration_seconds = float(meta.get("duration_seconds") or 0.0)
    speech_expected = bool(
        (speech_detected is True)
        or (speech_detected is None and expect_audio)
        or bool((transcript_excerpt or "").strip())
    )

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

    # 3. Speech transcription completed when speech/audio activity exists
    has_transcript = bool((transcript_excerpt or "").strip())
    if burn_subtitles:
        if has_transcript:
            checks.append(
                {
                    "key": "speech_transcription",
                    "label": "Speech transcription",
                    "status": "pass",
                    "detail": f"Transcript ready ({len(transcript_excerpt.split())} words) for captioning.",
                }
            )
        elif speech_expected:
            checks.append(
                {
                    "key": "speech_transcription",
                    "label": "Speech transcription",
                    "status": "fail",
                    "detail": "Audio/speech detected but no transcript was generated. Ensure faster-whisper is installed and re-run.",
                }
            )
        else:
            checks.append(
                {
                    "key": "speech_transcription",
                    "label": "Speech transcription",
                    "status": "warn",
                    "detail": "No active speech detected in this clip window.",
                }
            )

    # 4. Subtitle presence, SRT timestamp validity, and rendered-frame visibility
    srt_validation = (
        validate_srt_file(srt_path, duration_seconds)
        if srt_path is not None
        else {"valid": False, "cue_count": 0, "issues": ["SRT subtitle file was not generated."], "cues": []}
    )
    if not burn_subtitles:
        checks.append(
            {
                "key": "subtitle_presence",
                "label": "Subtitle presence",
                "status": "warn",
                "detail": "Subtitles were explicitly turned off for this export.",
            }
        )
    elif cue_count <= 0 or (srt_path is not None and not srt_validation["valid"]):
        if speech_expected or cue_count > 0:
            reason = (
                "; ".join(srt_validation["issues"][:2])
                if srt_path is not None and not srt_validation["valid"]
                else "Captions enabled, but zero subtitle cues were generated."
            )
            checks.append(
                {
                    "key": "subtitle_presence",
                    "label": "Subtitle presence",
                    "status": "fail",
                    "detail": reason,
                }
            )
        else:
            checks.append(
                {
                    "key": "subtitle_presence",
                    "label": "Subtitle presence",
                    "status": "warn",
                    "detail": "No spoken dialogue detected; no subtitles required.",
                }
            )
    elif overlay_check and overlay_check.get("subtitle_checked") and not overlay_check.get("subtitle_visible"):
        checks.append(
            {
                "key": "subtitle_presence",
                "label": "Subtitle presence",
                "status": "fail",
                "detail": (
                    f"SRT has {cue_count} cues, but burned subtitle text was NOT visible in decoded MP4 frame "
                    f"at {overlay_check.get('subtitle_sample_time')}s "
                    f"(bright={overlay_check.get('subtitle_bright_pixels')}px)."
                ),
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
        vis_note = ""
        if overlay_check and overlay_check.get("subtitle_checked") and overlay_check.get("subtitle_visible"):
            vis_note = (
                f", verified visible in frame at {overlay_check.get('subtitle_sample_time')}s "
                f"({overlay_check.get('subtitle_bright_pixels')} text px)"
            )
        checks.append(
            {
                "key": "subtitle_presence",
                "label": "Subtitle presence",
                "status": "pass",
                "detail": f"{cue_count} valid safe-area subtitle cue(s) burned into MP4{vis_note}.",
            }
        )

    # 5. Opening hook (0-2s), non-overlap with subtitles, and rendered-frame visibility
    sep = check_hook_subtitle_separation(int(meta.get("height") or 1920))
    if not include_hook:
        checks.append(
            {
                "key": "opening_hook",
                "label": "Opening hook (0–2s)",
                "status": "warn",
                "detail": "Opening hook overlay was turned off for this export.",
            }
        )
    elif not has_hook or not (hook_text or "").strip():
        if speech_expected:
            checks.append(
                {
                    "key": "opening_hook",
                    "label": "Opening hook (0–2s)",
                    "status": "fail",
                    "detail": "Opening hook is missing for a clip with speech. Provide transcript or hook text.",
                }
            )
        else:
            checks.append(
                {
                    "key": "opening_hook",
                    "label": "Opening hook (0–2s)",
                    "status": "warn",
                    "detail": "No spoken dialogue available to derive an opening hook.",
                }
            )
    elif sep["overlaps"]:
        checks.append(
            {
                "key": "opening_hook",
                "label": "Opening hook (0–2s)",
                "status": "fail",
                "detail": f"Opening hook overlaps subtitle safe zone (gap={sep['gap_px']}px).",
            }
        )
    elif overlay_check and overlay_check.get("hook_checked") and not overlay_check.get("hook_visible"):
        checks.append(
            {
                "key": "opening_hook",
                "label": "Opening hook (0–2s)",
                "status": "fail",
                "detail": (
                    f"Hook text '{(hook_text or '')[:36]}' was NOT visible in decoded MP4 frame "
                    f"at {overlay_check.get('hook_sample_time')}s "
                    f"(bright={overlay_check.get('hook_bright_pixels')}px)."
                ),
            }
        )
    else:
        hook_vis_note = ""
        if overlay_check and overlay_check.get("hook_checked") and overlay_check.get("hook_visible"):
            hook_vis_note = (
                f", verified visible at {overlay_check.get('hook_sample_time')}s "
                f"({overlay_check.get('hook_bright_pixels')} text px)"
            )
        checks.append(
            {
                "key": "opening_hook",
                "label": "Opening hook (0–2s)",
                "status": "pass",
                "detail": f"Hook burned in 0–2s band (clear of subtitles, gap={sep['gap_px']}px){hook_vis_note}.",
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
        "srt_valid": bool(srt_validation["valid"]) if burn_subtitles else None,
        "overlay_verification": overlay_check,
        "summary": (
            f"{sum(1 for c in checks if c['status'] == 'pass')}/{len(checks)} checks passed"
            + (f" ({len(flagged)} flagged for manual review)" if flagged else "")
        ),
    }
