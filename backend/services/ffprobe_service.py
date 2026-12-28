"""FFprobe metadata extraction, thumbnail generation, and memory-safe audio chunking."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from ..config import settings


def _parse_fps(rate_str: str | None) -> float | None:
    if not rate_str or rate_str in {"0/0", "N/A"}:
        return None
    try:
        if "/" in rate_str:
            num_s, den_s = rate_str.split("/", 1)
            den = float(den_s)
            return round(float(num_s) / den, 2) if den > 0 else None
        return round(float(rate_str), 2)
    except (ValueError, ZeroDivisionError):
        return None


def probe_video(file_path: Path) -> dict[str, Any]:
    """Run ffprobe on a local video file and return structured metadata."""
    if not shutil.which("ffprobe"):
        raise RuntimeError(
            "ffprobe is not installed or not in PATH. Install FFmpeg to inspect video files."
        )
    if not file_path.is_file():
        raise FileNotFoundError(f"Video file not found: {file_path.name}")

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(file_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, shell=False)
    if proc.returncode != 0:
        err = (proc.stderr or "Unable to read video metadata.").strip()
        raise RuntimeError(f"FFprobe failed: {err[:300]}")

    payload = json.loads(proc.stdout or "{}")
    fmt = payload.get("format", {}) or {}
    streams = payload.get("streams", []) or []

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration = None
    raw_duration = fmt.get("duration") or (video_stream or {}).get("duration")
    if raw_duration is not None:
        try:
            duration = round(float(raw_duration), 2)
        except ValueError:
            duration = None

    bitrate = None
    if fmt.get("bit_rate") is not None:
        try:
            bitrate = int(fmt["bit_rate"])
        except ValueError:
            bitrate = None

    return {
        "duration_seconds": duration,
        "file_size_bytes": file_path.stat().st_size,
        "width": int(video_stream["width"]) if video_stream and video_stream.get("width") else None,
        "height": int(video_stream["height"]) if video_stream and video_stream.get("height") else None,
        "fps": _parse_fps((video_stream or {}).get("avg_frame_rate") or (video_stream or {}).get("r_frame_rate")),
        "video_codec": (video_stream or {}).get("codec_name"),
        "audio_codec": (audio_stream or {}).get("codec_name"),
        "bitrate": bitrate,
        "has_audio": audio_stream is not None,
    }


def extract_thumbnail(file_path: Path, output_path: Path, duration_seconds: float | None = None) -> bool:
    """Extract a single clean JPEG thumbnail using FFmpeg."""
    if not shutil.which("ffmpeg"):
        return False
    output_path.parent.mkdir(parents=True, exist_ok=True)
    seek_sec = 2.0
    if duration_seconds and duration_seconds > 0:
        seek_sec = min(max(duration_seconds * 0.12, 0.5), min(duration_seconds * 0.5, 30.0))

    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{seek_sec:.2f}",
        "-i",
        str(file_path),
        "-frames:v",
        "1",
        "-vf",
        "scale=640:-2",
        "-q:v",
        "3",
        str(output_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, shell=False)
    if proc.returncode == 0 and output_path.is_file() and output_path.stat().st_size > 0:
        return True

    # Fallback to frame 0 for ultra-short clips
    fallback_cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(file_path),
        "-frames:v",
        "1",
        "-vf",
        "scale=640:-2",
        "-q:v",
        "3",
        str(output_path),
    ]
    proc2 = subprocess.run(fallback_cmd, capture_output=True, text=True, timeout=60, shell=False)
    return proc2.returncode == 0 and output_path.is_file() and output_path.stat().st_size > 0


def build_chunk_plan(duration_seconds: float | None, chunk_minutes: int) -> list[dict[str, Any]]:
    """Compute non-overlapping time windows for processing long (4+ hour) videos safely."""
    if not duration_seconds or duration_seconds <= 0:
        return []
    chunk_len = max(60, chunk_minutes * 60)
    total = max(1, math.ceil(duration_seconds / chunk_len))
    chunks: list[dict[str, Any]] = []
    for idx in range(total):
        start = round(idx * chunk_len, 2)
        end = round(min(duration_seconds, (idx + 1) * chunk_len), 2)
        chunks.append(
            {
                "index": idx + 1,
                "start_seconds": start,
                "end_seconds": end,
                "duration_seconds": round(end - start, 2),
                "audio_ready": False,
                "audio_path": None,
                "status": "planned",
            }
        )
    return chunks


def extract_audio_chunks(
    file_path: Path,
    video_id: str,
    duration_seconds: float | None,
    has_audio: bool,
    chunk_minutes: int,
    ffmpeg_threads: int = 0,
    on_progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    """Extract 16kHz mono WAV chunks for low-memory faster-whisper processing.

    Uses stream seeking per chunk so even a 4-hour+ video keeps RAM usage flat
    and supports resuming or retrying failed stages cleanly.
    """
    plan = build_chunk_plan(duration_seconds, chunk_minutes)
    if not plan:
        return []

    if not has_audio or not shutil.which("ffmpeg"):
        for chunk in plan:
            chunk["status"] = "no_audio" if not has_audio else "planned"
        return plan

    out_dir = settings.chunks_dir / video_id
    out_dir.mkdir(parents=True, exist_ok=True)
    total = len(plan)

    for idx, chunk in enumerate(plan):
        if should_cancel and should_cancel():
            raise InterruptedError("Processing cancelled by user.")

        out_wav = out_dir / f"chunk_{chunk['index']:03d}.wav"
        cmd = ["ffmpeg", "-y"]
        if ffmpeg_threads > 0:
            cmd.extend(["-threads", str(ffmpeg_threads)])
        cmd.extend(
            [
                "-ss",
                f"{chunk['start_seconds']:.2f}",
                "-t",
                f"{chunk['duration_seconds']:.2f}",
                "-i",
                str(file_path),
                "-vn",
                "-acodec",
                "pcm_s16le",
                "-ar",
                "16000",
                "-ac",
                "1",
                str(out_wav),
            ]
        )
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, shell=False)
        if proc.returncode != 0 or not out_wav.is_file():
            err_tail = (proc.stderr or "FFmpeg audio extraction failed.").strip()[-240:]
            chunk["status"] = "failed"
            chunk["error"] = err_tail
            raise RuntimeError(f"Audio chunk {chunk['index']}/{total} failed: {err_tail}")

        chunk["audio_ready"] = True
        chunk["audio_path"] = str(out_wav)
        chunk["size_bytes"] = out_wav.stat().st_size
        chunk["status"] = "ready"

        if on_progress:
            on_progress(idx + 1, total, f"Extracted audio chunk {idx + 1} of {total}")

    return plan
