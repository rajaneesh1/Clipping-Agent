"""Authorized YouTube metadata inspection and retrieval via yt-dlp.

Always invokes yt-dlp with an explicit argv list (shell=False) and validates
every URL against the official YouTube host allowlist first.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from ..config import settings
from ..validators import validate_youtube_url


PROGRESS_RE = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")


class YtDlpUnavailableError(RuntimeError):
    """Raised when yt-dlp is not installed on the host machine."""


def _ytdlp_cmd_prefix() -> list[str]:
    try:
        import yt_dlp  # noqa: F401

        return [sys.executable, "-m", "yt_dlp"]
    except ImportError:
        pass
    if shutil.which("yt-dlp"):
        return ["yt-dlp"]
    raise YtDlpUnavailableError(
        "yt-dlp is not installed. Run 'pip install yt-dlp' in your local backend environment."
    )


def _friendly_error(stderr: str) -> str:
    lower = (stderr or "").lower()
    if "private video" in lower:
        return "This YouTube video is private and cannot be retrieved."
    if "sign in to confirm your age" in lower or "age-restricted" in lower:
        return "This YouTube video is age-restricted and requires authorized browser cookies."
    if "video unavailable" in lower or "has been removed" in lower:
        return "This YouTube video is unavailable or has been removed."
    if "members-only" in lower or "join this channel" in lower:
        return "This video is members-only and cannot be retrieved without authorization."
    if "403" in lower or "forbidden" in lower:
        return (
            "YouTube blocked this download request (HTTP 403 Forbidden). "
            "Update yt-dlp inside .venv ('.\\.venv\\Scripts\\pip install -U yt-dlp') and retry, "
            "or upload the local MP4 directly."
        )
    if "429" in lower or "too many requests" in lower:
        return "YouTube temporarily rate-limited requests (HTTP 429). Wait a few minutes and retry."
    if "unable to resolve" in lower or "network" in lower or "timed out" in lower:
        return "Network error while contacting YouTube. Check your connection and retry."
    cleaned = (stderr or "yt-dlp failed to retrieve video information.").strip()
    return cleaned.splitlines()[-1][:280] if cleaned else "yt-dlp failed."


def inspect_youtube_video(raw_url: str) -> dict[str, Any]:
    """Fetch metadata for a single YouTube video without downloading media."""
    canonical_url, video_id = validate_youtube_url(raw_url)
    prefix = _ytdlp_cmd_prefix()

    cmd = [
        *prefix,
        "--dump-single-json",
        "--no-playlist",
        "--skip-download",
        "--no-warnings",
        "--socket-timeout",
        "20",
        canonical_url,
    ]
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        shell=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(_friendly_error(proc.stderr))

    data = json.loads(proc.stdout or "{}")
    duration = data.get("duration")
    if duration is not None and duration > settings.max_video_duration_seconds:
        raise RuntimeError(
            f"Video length ({duration / 3600:.1f} h) exceeds the configured limit "
            f"({settings.max_video_duration_seconds / 3600:.1f} h)."
        )

    return {
        "youtube_id": video_id,
        "canonical_url": canonical_url,
        "title": data.get("title") or f"YouTube Video {video_id}",
        "channel_name": data.get("uploader") or data.get("channel") or "Unknown Channel",
        "description": (data.get("description") or "")[:1200],
        "duration_seconds": float(duration) if duration is not None else None,
        "thumbnail_url": data.get("thumbnail"),
        "width": data.get("width"),
        "height": data.get("height"),
        "fps": data.get("fps"),
        "is_live": bool(data.get("is_live")),
        "estimated_filesize_bytes": data.get("filesize_approx") or data.get("filesize"),
    }


def download_youtube_video(
    raw_url: str,
    video_id_record: str,
    on_progress: Callable[[float, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    """Download a single authorized YouTube video up to 1080p MP4."""
    canonical_url, _yt_id = validate_youtube_url(raw_url)
    prefix = _ytdlp_cmd_prefix()

    settings.downloads_dir.mkdir(parents=True, exist_ok=True)
    output_template = str(settings.downloads_dir / f"{video_id_record}.%(ext)s")

    # Try default client first; if YouTube returns HTTP 403 Forbidden (common with SABR/signature checks),
    # retry automatically with alternate public YouTube player clients and without chunk-range forcing.
    attempts: list[tuple[str, list[str]]] = [
        (
            "default",
            [
                "--concurrent-fragments",
                "8",
                "--http-chunk-size",
                "10M",
            ],
        ),
        (
            "android_vr/tv fallback",
            [
                "--extractor-args",
                "youtube:player_client=android_vr,tv,web_safari",
                "--concurrent-fragments",
                "4",
            ],
        ),
        (
            "mweb/ios fallback",
            [
                "--extractor-args",
                "youtube:player_client=mweb,ios,web",
                "--concurrent-fragments",
                "1",
            ],
        ),
    ]

    last_error = ""
    for attempt_idx, (label, extra_flags) in enumerate(attempts):
        if attempt_idx > 0 and on_progress:
            on_progress(0.0, f"YouTube returned 403 — retrying with {label}...")

        cmd = [
            *prefix,
            "--no-playlist",
            "--newline",
            "--no-warnings",
            "--ignore-config",
            "--force-ipv4",
            "--socket-timeout",
            "30",
            *extra_flags,
            "--format",
            "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best[height<=1080]/best",
            "--merge-output-format",
            "mp4",
            "--retries",
            "3",
            "--fragment-retries",
            "5",
            "--output",
            output_template,
            canonical_url,
        ]

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            shell=False,
        )

        recent_lines: list[str] = []
        last_pct = 0.0
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                if should_cancel and should_cancel():
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    raise InterruptedError("Download cancelled by user.")

                clean = line.strip()
                if clean:
                    recent_lines.append(clean)
                    if len(recent_lines) > 12:
                        recent_lines.pop(0)

                match = PROGRESS_RE.search(clean)
                if match:
                    last_pct = max(0.0, min(100.0, float(match.group(1))))
                    if on_progress:
                        on_progress(last_pct, clean[:120])
                elif clean and on_progress and (
                    clean.startswith("[Merger]")
                    or clean.startswith("[download] Destination:")
                    or clean.startswith("[youtube]")
                ):
                    on_progress(last_pct, clean[:120])

            proc.wait()
        finally:
            if proc.stdout:
                proc.stdout.close()

        if proc.returncode == 0:
            break

        last_error = "\n".join(recent_lines)
        lower_err = last_error.lower()
        is_403 = "403" in lower_err or "forbidden" in lower_err
        if not is_403 or attempt_idx == len(attempts) - 1:
            raise RuntimeError(_friendly_error(last_error))

    matches = sorted(settings.downloads_dir.glob(f"{video_id_record}.*"))
    media_files = [m for m in matches if m.suffix.lower() in settings.allowed_video_extensions]
    if not media_files:
        raise RuntimeError("Download completed, but the resulting video file could not be located.")
    return media_files[0]
