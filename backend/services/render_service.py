"""Automatic 9:16 (1080x1920) watermark-free FFmpeg clip renderer.

Supports:
- Smart Center Crop (talking-head podcasts) & Blur-Fill Fit (wide gameplay/action)
- Smooth subtle dynamic zoom effect (punch-in emphasis)
- Burned-in ASS subtitles (Hinglish & English) + 3-second opening hook overlay
- Audio loudness normalization (-16 LUFS EBU R128)
- NVIDIA h264_nvenc GPU encoding when genuinely available, with clean libx264 fallback
- Live progress parsing via FFmpeg `-progress pipe:1`
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from ..config import settings
from .crop_service import build_crop_x_expression, detect_crop_keyframes
from .ffprobe_service import extract_thumbnail, probe_video
from .quality_validator import (
    detect_black_borders,
    detect_leading_trailing_dead_air,
    validate_exported_clip,
)
from .subtitle_service import escape_ffmpeg_filter_path, write_clip_subtitles


OUT_WIDTH = 1080
OUT_HEIGHT = 1920

_NVENC_CACHE: bool | None = None


def is_nvenc_usable() -> bool:
    """Verify FFmpeg can actually initialize h264_nvenc on an available NVIDIA GPU."""
    global _NVENC_CACHE
    if _NVENC_CACHE is not None:
        return _NVENC_CACHE
    if not shutil.which("ffmpeg") or not shutil.which("nvidia-smi"):
        _NVENC_CACHE = False
        return False
    try:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=256x256:d=0.1",
                "-c:v",
                "h264_nvenc",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
        )
        _NVENC_CACHE = proc.returncode == 0
    except Exception:
        _NVENC_CACHE = False
    return _NVENC_CACHE


def _build_filter_complex(
    *,
    layout: str,
    dynamic_zoom: bool,
    ass_path: Path | None,
    crop_x_expr: str = "clip((iw-ow)*0.5000,0,iw-ow)",
    border_crop_filter: str | None = None,
) -> str:
    """Compose FFmpeg filter_complex graph for 1080x1920 output."""
    pre_crop = f"{border_crop_filter}," if border_crop_filter else ""
    if layout == "blur_fit":
        # Keep full landscape action sharp on a softly blurred vertical canvas
        base = (
            f"[0:v]{pre_crop}split=2[bg_in][fg_in];"
            f"[bg_in]scale={OUT_WIDTH}:{OUT_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={OUT_WIDTH}:{OUT_HEIGHT},gblur=sigma=24[bg];"
            f"[fg_in]scale={OUT_WIDTH}:{OUT_HEIGHT}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[framed]"
        )
    else:
        # Talking-head / action smart crop with smooth horizontal tracking or manual override
        base = (
            f"[0:v]{pre_crop}scale={OUT_WIDTH}:{OUT_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={OUT_WIDTH}:{OUT_HEIGHT}:x='{crop_x_expr}':y=(ih-oh)/2,setsar=1[framed]"
        )

    chain_label = "framed"
    stages: list[str] = [base]

    if dynamic_zoom:
        # Subtle breathing punch-in zoom (up to +7%) without heavy zoompan memory cost
        zoom_stage = (
            f"[{chain_label}]scale=iw*(1+0.07*pow(sin(t*0.35)\\,2)):ih*(1+0.07*pow(sin(t*0.35)\\,2)):eval=frame,"
            f"crop={OUT_WIDTH}:{OUT_HEIGHT}[zoomed]"
        )
        stages.append(zoom_stage)
        chain_label = "zoomed"

    if ass_path and ass_path.is_file():
        escaped = escape_ffmpeg_filter_path(ass_path)
        stages.append(f"[{chain_label}]ass='{escaped}'[vout]")
        chain_label = "vout"
    else:
        stages.append(f"[{chain_label}]format=yuv420p[vout]")
        chain_label = "vout"

    if chain_label == "vout" and ass_path and ass_path.is_file():
        # Ensure yuv420p pixel format for universal Shorts/Reels playback compatibility
        stages[-1] = stages[-1].replace("[vout]", "[subbed]")
        stages.append("[subbed]format=yuv420p[vout]")

    return ";".join(stages)


def _build_sfx_audio_filter(
    *,
    has_audio: bool,
    sfx_items: list[dict[str, Any]],
    duration_sec: float,
) -> str:
    """Build FFmpeg audio filtergraph mixing delayed SFX with sidechain ducking under speech."""
    sfx_labels: list[str] = []
    stages: list[str] = []

    for idx, item in enumerate(sfx_items):
        input_idx = idx + 1  # 0 is main video
        delay_ms = max(0, int(round(float(item.get("start_seconds") or 0.0) * 1000.0)))
        vol = max(0.0, min(1.5, float(item.get("volume", 0.4))))
        label = f"sfx{idx}"
        stages.append(
            f"[{input_idx}:a:0]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"volume={vol:.3f},adelay={delay_ms}|{delay_ms}[{label}]"
        )
        sfx_labels.append(f"[{label}]")

    if len(sfx_labels) == 1:
        # Strip brackets for clean reuse or pass through anull
        stages.append(f"{sfx_labels[0]}apad=whole_dur={duration_sec:.2f},atrim=0:{duration_sec:.2f}[sfx_bus]")
    else:
        stages.append(
            f"{''.join(sfx_labels)}amix=inputs={len(sfx_labels)}:duration=longest:dropout_transition=0:normalize=0,"
            f"apad=whole_dur={duration_sec:.2f},atrim=0:{duration_sec:.2f}[sfx_bus]"
        )

    if has_audio:
        # Speech priority: sidechaincompress smoothly ducks SFX underneath spoken voice
        stages.append("[0:a:0]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[speech_main][speech_sc]")
        stages.append(
            "[sfx_bus][speech_sc]sidechaincompress=threshold=0.03:ratio=6:attack=15:release=250:makeup=1[sfx_ducked]"
        )
        stages.append(
            "[speech_main][sfx_ducked]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
            "loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
        )
    else:
        stages.append("[sfx_bus]loudnorm=I=-16:TP=-1.5:LRA=11[aout]")

    return ";".join(stages)


def render_clip_to_vertical_mp4(
    *,
    source_path: Path,
    clip: dict[str, Any],
    layout: str = "smart_crop",
    crop_x_override: float | None = None,
    burn_subtitles: bool = True,
    include_hook: bool = True,
    dynamic_zoom: bool = True,
    hardware_mode: str = "nvidia_cuda",
    ffmpeg_threads: int = 0,
    has_audio: bool = True,
    sound_effects: list[dict[str, Any]] | None = None,
    trim_dead_air: bool = True,
    language_mode: str = "en",
    on_progress: Callable[[float, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Render a single watermark-free 1080x1920 MP4 clip with FFmpeg."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("FFmpeg is not installed or not in PATH.")
    if not source_path.is_file():
        raise FileNotFoundError(f"Source video file not found: {source_path.name}")

    clip_id = str(clip["id"])
    start_sec = max(0.0, float(clip["start_seconds"]))
    end_sec = max(start_sec + 0.5, float(clip["end_seconds"]))
    duration_sec = round(end_sec - start_sec, 2)
    dead_air_trimmed = 0.0
    shifted_words = clip.get("transcript_words")

    if has_audio and trim_dead_air and duration_sec >= 3.0:
        if on_progress:
            on_progress(1.5, "Trimming leading/trailing dead air...")
        trim_info = detect_leading_trailing_dead_air(source_path, start_sec, duration_sec)
        lead_trim = float(trim_info.get("trimmed_leading") or 0.0)
        trail_trim = float(trim_info.get("trimmed_trailing") or 0.0)
        if lead_trim > 0.0 or trail_trim > 0.0:
            start_sec = float(trim_info["trimmed_start"])
            duration_sec = float(trim_info["trimmed_duration"])
            dead_air_trimmed = round(lead_trim + trail_trim, 2)
            if lead_trim > 0.0 and isinstance(shifted_words, list):
                adjusted: list[dict[str, Any]] = []
                for w in shifted_words:
                    if not isinstance(w, dict):
                        continue
                    try:
                        ws = float(w.get("start", 0.0)) - lead_trim
                        we = float(w.get("end", ws + 0.1)) - lead_trim
                    except (TypeError, ValueError):
                        continue
                    if we <= 0.0 or ws >= duration_sec:
                        continue
                    adjusted.append(
                        {
                            **w,
                            "start": round(max(0.0, ws), 3),
                            "end": round(min(duration_sec, max(0.05, we)), 3),
                        }
                    )
                shifted_words = adjusted

    settings.clips_dir.mkdir(parents=True, exist_ok=True)
    settings.thumbnails_dir.mkdir(parents=True, exist_ok=True)

    output_mp4 = settings.clips_dir / f"{clip_id}.mp4"
    temp_mp4 = settings.clips_dir / f"{clip_id}.tmp.mp4"
    thumb_jpg = settings.thumbnails_dir / f"{clip_id}.jpg"

    transcript_excerpt = str(clip.get("transcript_excerpt") or "")
    sub_info = write_clip_subtitles(
        output_dir=settings.clips_dir,
        clip_id=clip_id,
        transcript_excerpt=transcript_excerpt,
        duration_seconds=duration_sec,
        word_timestamps=shifted_words,
        hook_text=clip.get("hook_text"),
        burn_subtitles=burn_subtitles,
        include_hook=include_hook,
    )

    use_nvenc = hardware_mode in {"nvidia_cuda", "auto"} and is_nvenc_usable()
    encoder = "h264_nvenc" if use_nvenc else "libx264"

    effective_layout = layout if layout in {"smart_crop", "blur_fit"} else "smart_crop"
    tracking_mode = "blur_fit"
    crop_keyframes_count = 0
    face_detected_ratio = 0.0
    crop_x_expr = "clip((iw-ow)*0.5000,0,iw-ow)"

    if on_progress:
        on_progress(2.5, "Checking source frame for unnecessary black borders...")
    border_info = detect_black_borders(
        source_path,
        start_seconds=start_sec,
        duration_seconds=duration_sec,
    )
    border_crop_filter = border_info["crop_filter"] if border_info.get("has_borders") else None

    if effective_layout == "smart_crop":
        if crop_x_override is not None:
            tracking_mode = "manual_override"
            crop_x_expr = build_crop_x_expression(manual_crop_x=float(crop_x_override))
        else:
            if on_progress:
                on_progress(3.5, "Tracking active speaker face / motion for smooth 9:16 crop...")
            track = detect_crop_keyframes(source_path, start_sec, duration_sec)
            tracking_mode = str(track.get("mode_used") or "center_fallback")
            face_detected_ratio = float(track.get("face_detected_ratio") or 0.0)
            keyframes = list(track.get("keyframes") or [])
            crop_keyframes_count = len(keyframes)
            crop_x_expr = build_crop_x_expression(keyframes=keyframes)

    valid_sfx: list[dict[str, Any]] = []
    for item in sound_effects or []:
        p = Path(str(item.get("file_path") or ""))
        if not p.is_file():
            raise FileNotFoundError(f"Sound effect file not found: {item.get('name') or p.name}")
        valid_sfx.append(
            {
                "file_path": str(p),
                "start_seconds": max(0.0, min(duration_sec, float(item.get("start_seconds") or 0.0))),
                "volume": max(0.0, min(1.5, float(item.get("volume", 0.4)))),
                "name": str(item.get("name") or p.stem),
            }
        )
    valid_sfx = valid_sfx[:10]

    filter_complex = _build_filter_complex(
        layout=effective_layout,
        dynamic_zoom=dynamic_zoom,
        ass_path=sub_info["ass_path"],
        crop_x_expr=crop_x_expr,
        border_crop_filter=border_crop_filter,
    )
    if valid_sfx:
        audio_graph = _build_sfx_audio_filter(
            has_audio=has_audio,
            sfx_items=valid_sfx,
            duration_sec=duration_sec,
        )
        filter_complex = f"{filter_complex};{audio_graph}"

    cmd = ["ffmpeg", "-y", "-nostdin", "-hide_banner", "-progress", "pipe:1", "-nostats"]
    if ffmpeg_threads > 0:
        cmd.extend(["-threads", str(ffmpeg_threads)])

    cmd.extend(
        [
            "-ss",
            f"{start_sec:.2f}",
            "-t",
            f"{duration_sec:.2f}",
            "-i",
            str(source_path),
        ]
    )
    for item in valid_sfx:
        cmd.extend(["-i", item["file_path"]])

    cmd.extend(["-filter_complex", filter_complex, "-map", "[vout]"])

    expect_audio = bool(has_audio or valid_sfx)
    if valid_sfx:
        cmd.extend(["-map", "[aout]", "-c:a", "aac", "-b:a", "160k", "-ar", "48000"])
    elif has_audio:
        cmd.extend(
            [
                "-map",
                "0:a:0?",
                "-af",
                "loudnorm=I=-16:TP=-1.5:LRA=11",
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                "-ar",
                "48000",
            ]
        )
    else:
        cmd.append("-an")

    if use_nvenc:
        cmd.extend(["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23", "-b:v", "0"])
    else:
        cmd.extend(["-c:v", "libx264", "-preset", "fast", "-crf", "22"])

    # Preserve natural skin tones with explicit BT.709 color tags (no artificial color grading)
    cmd.extend(
        [
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-max_muxing_queue_size",
            "1024",
            "-movflags",
            "+faststart",
            "-r",
            "30",
            str(temp_mp4),
        ]
    )

    if on_progress:
        on_progress(6.0, f"Encoding 1080×1920 MP4 with {encoder} ({effective_layout})...")

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        shell=False,
    )

    stderr_chunks: list[str] = []
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if should_cancel and should_cancel():
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                temp_mp4.unlink(missing_ok=True)
                raise InterruptedError("Clip render cancelled by user.")

            clean = line.strip()
            if clean.startswith("out_time_ms="):
                raw_ms = clean.split("=", 1)[1].strip()
                if raw_ms.isdigit():
                    elapsed_sec = int(raw_ms) / 1_000_000.0
                    pct = min(94.0, max(6.0, 6.0 + (elapsed_sec / max(0.5, duration_sec)) * 88.0))
                    if on_progress:
                        on_progress(
                            round(pct, 1),
                            f"Rendering frame {elapsed_sec:.1f}s / {duration_sec:.1f}s ({encoder})",
                        )

        stderr_output = proc.stderr.read() if proc.stderr else ""
        if stderr_output:
            stderr_chunks.append(stderr_output)
        proc.wait()
    finally:
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()

    if proc.returncode != 0 or not temp_mp4.is_file() or temp_mp4.stat().st_size == 0:
        temp_mp4.unlink(missing_ok=True)
        err_tail = "".join(stderr_chunks).strip()[-360:] or "FFmpeg clip export failed."
        msg = f"FFmpeg render error: {err_tail}"
        print(f"[ClipAgent ERROR] {clip_id}: {msg}", file=sys.stderr, flush=True)
        raise RuntimeError(msg)

    # Verify exported container strictly with ffprobe before replacing output MP4
    try:
        verified = verify_rendered_clip(temp_mp4, expect_audio=expect_audio)
    except Exception as exc:
        temp_mp4.unlink(missing_ok=True)
        print(f"[ClipAgent ERROR] {clip_id} ffprobe check failed: {exc}", file=sys.stderr, flush=True)
        raise

    quality_report = validate_exported_clip(
        temp_mp4,
        meta=verified,
        expect_audio=expect_audio,
        tracking_mode=tracking_mode,
        face_detected_ratio=face_detected_ratio,
        burn_subtitles=burn_subtitles,
        cue_count=int(sub_info["cue_count"]),
        transcript_excerpt=transcript_excerpt,
        language_mode=language_mode,
        used_artificial_voice=False,
        watermark_removed=False,
    )
    if quality_report.get("needs_manual_review"):
        print(
            f"[ClipAgent REVIEW] {clip_id}: flagged checks={quality_report.get('flagged_checks')} ({quality_report.get('summary')})",
            file=sys.stderr,
            flush=True,
        )

    temp_mp4.replace(output_mp4)
    has_thumb = extract_thumbnail(output_mp4, thumb_jpg, duration_sec)

    return {
        "file_path": str(output_mp4),
        "thumbnail_path": str(thumb_jpg) if has_thumb else None,
        "subtitle_path": str(sub_info["srt_path"]) if sub_info["srt_path"] else None,
        "file_size_bytes": output_mp4.stat().st_size,
        "encoder_used": encoder,
        "render_layout": effective_layout,
        "tracking_mode": tracking_mode,
        "crop_keyframes_count": crop_keyframes_count,
        "face_detected_ratio": face_detected_ratio,
        "black_bars_trimmed": bool(border_crop_filter),
        "dead_air_trimmed_seconds": dead_air_trimmed,
        "trimmed_start_seconds": start_sec,
        "trimmed_duration_seconds": duration_sec,
        "sfx_count": len(valid_sfx),
        "resolution": f"{OUT_WIDTH}x{OUT_HEIGHT}",
        "video_codec": verified["video_codec"],
        "audio_codec": verified["audio_codec"],
        "verified_duration_seconds": verified["duration_seconds"],
        "ffprobe_verified": True,
        "cue_count": sub_info["cue_count"],
        "subtitle_timing_mode": sub_info["timing_mode"],
        "has_hook": sub_info["has_hook"],
        "quality_report": quality_report,
        "needs_manual_review": bool(quality_report.get("needs_manual_review")),
    }


def verify_rendered_clip(mp4_path: Path, *, expect_audio: bool = True) -> dict[str, Any]:
    """Validate rendered MP4 matches 1080x1920 H.264 (+ AAC when source has audio) via ffprobe."""
    if not mp4_path.is_file() or mp4_path.stat().st_size <= 0:
        raise RuntimeError("Exported MP4 file is missing or empty.")

    meta = probe_video(mp4_path)
    issues: list[str] = []
    if meta.get("width") != OUT_WIDTH or meta.get("height") != OUT_HEIGHT:
        issues.append(f"expected {OUT_WIDTH}x{OUT_HEIGHT}, got {meta.get('width')}x{meta.get('height')}")
    if str(meta.get("video_codec") or "").lower() != "h264":
        issues.append(f"expected video codec h264, got {meta.get('video_codec')}")
    if expect_audio:
        if not meta.get("has_audio"):
            issues.append("expected AAC audio track, got no audio stream")
        elif str(meta.get("audio_codec") or "").lower() != "aac":
            issues.append(f"expected audio codec aac, got {meta.get('audio_codec')}")
    dur = float(meta.get("duration_seconds") or 0.0)
    if dur < 0.4:
        issues.append(f"unexpected short duration ({dur:.2f}s)")

    if issues:
        raise RuntimeError("Export verification failed (" + "; ".join(issues) + ").")
    return meta
