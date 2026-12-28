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
from pathlib import Path
from typing import Any, Callable

from ..config import settings
from .ffprobe_service import extract_thumbnail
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
) -> str:
    """Compose FFmpeg filter_complex graph for 1080x1920 output."""
    if layout == "blur_fit":
        # Keep full landscape action sharp on a softly blurred vertical canvas
        base = (
            f"[0:v]split=2[bg_in][fg_in];"
            f"[bg_in]scale={OUT_WIDTH}:{OUT_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={OUT_WIDTH}:{OUT_HEIGHT},gblur=sigma=24[bg];"
            f"[fg_in]scale={OUT_WIDTH}:{OUT_HEIGHT}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[framed]"
        )
    else:
        # Talking-head smart center crop filling 1080x1920 cleanly
        base = (
            f"[0:v]scale={OUT_WIDTH}:{OUT_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={OUT_WIDTH}:{OUT_HEIGHT},setsar=1[framed]"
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


def render_clip_to_vertical_mp4(
    *,
    source_path: Path,
    clip: dict[str, Any],
    layout: str = "smart_crop",
    burn_subtitles: bool = True,
    include_hook: bool = True,
    dynamic_zoom: bool = True,
    hardware_mode: str = "nvidia_cuda",
    ffmpeg_threads: int = 0,
    has_audio: bool = True,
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

    settings.clips_dir.mkdir(parents=True, exist_ok=True)
    settings.thumbnails_dir.mkdir(parents=True, exist_ok=True)

    output_mp4 = settings.clips_dir / f"{clip_id}.mp4"
    temp_mp4 = settings.clips_dir / f"{clip_id}.tmp.mp4"
    thumb_jpg = settings.thumbnails_dir / f"{clip_id}.jpg"

    sub_info = write_clip_subtitles(
        output_dir=settings.clips_dir,
        clip_id=clip_id,
        transcript_excerpt=str(clip.get("transcript_excerpt") or ""),
        duration_seconds=duration_sec,
        hook_text=clip.get("hook_text"),
        burn_subtitles=burn_subtitles,
        include_hook=include_hook,
    )

    use_nvenc = hardware_mode in {"nvidia_cuda", "auto"} and is_nvenc_usable()
    encoder = "h264_nvenc" if use_nvenc else "libx264"

    effective_layout = layout if layout in {"smart_crop", "blur_fit"} else "smart_crop"
    filter_complex = _build_filter_complex(
        layout=effective_layout,
        dynamic_zoom=dynamic_zoom,
        ass_path=sub_info["ass_path"],
    )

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
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
        ]
    )

    if has_audio:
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

    cmd.extend(["-max_muxing_queue_size", "1024", "-movflags", "+faststart", "-r", "30", str(temp_mp4)])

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
        raise RuntimeError(f"FFmpeg render error: {err_tail}")

    temp_mp4.replace(output_mp4)
    has_thumb = extract_thumbnail(output_mp4, thumb_jpg, duration_sec)

    return {
        "file_path": str(output_mp4),
        "thumbnail_path": str(thumb_jpg) if has_thumb else None,
        "subtitle_path": str(sub_info["srt_path"]) if sub_info["srt_path"] else None,
        "file_size_bytes": output_mp4.stat().st_size,
        "encoder_used": encoder,
        "render_layout": effective_layout,
        "resolution": f"{OUT_WIDTH}x{OUT_HEIGHT}",
        "cue_count": sub_info["cue_count"],
        "has_hook": sub_info["has_hook"],
    }
