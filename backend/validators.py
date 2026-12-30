"""Input validation and path safety helpers for ClipAgent AI."""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .config import settings


ALLOWED_YOUTUBE_HOSTS = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
        "www.youtu.be",
    }
)

YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
UUID_LIKE_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


class ValidationError(ValueError):
    """Raised when user-supplied input fails strict validation."""


def _is_blocked_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if not host or host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    except ValueError:
        return False


def validate_youtube_url(raw_url: str) -> tuple[str, str]:
    """Validate and normalize a YouTube video URL.

    Returns (normalized_canonical_url, video_id).
    Strictly allows only official YouTube hosts and rejects playlists-only,
    non-HTTP(S) schemes, credentials in URLs, or private/loopback addresses.
    """
    if not raw_url or not isinstance(raw_url, str):
        raise ValidationError("Please enter a YouTube video URL.")

    candidate = raw_url.strip()
    if len(candidate) > 2048:
        raise ValidationError("The URL is too long. Please paste a standard YouTube video link.")

    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"}:
        raise ValidationError("Only http:// and https:// YouTube URLs are allowed.")

    if parsed.username or parsed.password:
        raise ValidationError("URLs containing embedded credentials are not allowed.")

    hostname = (parsed.hostname or "").lower().rstrip(".")
    if _is_blocked_host(hostname) or hostname not in ALLOWED_YOUTUBE_HOSTS:
        raise ValidationError(
            "Only standard YouTube video links (youtube.com or youtu.be) are supported."
        )

    video_id = ""
    if hostname in {"youtu.be", "www.youtu.be"}:
        parts = [p for p in parsed.path.split("/") if p]
        if parts:
            video_id = parts[0]
    else:
        path = parsed.path or ""
        if path == "/watch":
            qs = parse_qs(parsed.query)
            ids = qs.get("v", [])
            if ids:
                video_id = ids[0]
        elif path.startswith("/shorts/") or path.startswith("/live/") or path.startswith("/embed/"):
            parts = [p for p in path.split("/") if p]
            if len(parts) >= 2:
                video_id = parts[1]

    if not YOUTUBE_ID_RE.match(video_id):
        raise ValidationError(
            "Could not find a valid 11-character YouTube video ID in that URL."
        )

    canonical = f"https://www.youtube.com/watch?v={video_id}"
    return canonical, video_id


def sanitize_filename(filename: str) -> str:
    """Return a clean basename safe for Windows and POSIX filesystems."""
    raw_name = Path(filename or "video.mp4").name
    cleaned = SAFE_FILENAME_RE.sub("_", raw_name).strip("._")
    if not cleaned:
        cleaned = "video.mp4"
    # Prevent Windows reserved names
    stem = Path(cleaned).stem.upper()
    if stem in {"CON", "PRN", "AUX", "NUL"} or re.match(r"^(COM|LPT)[1-9]$", stem):
        cleaned = f"clip_{cleaned}"
    return cleaned[:160]


def validate_video_extension(filename: str) -> str:
    """Verify the uploaded filename has an allowed video extension."""
    ext = Path(filename or "").suffix.lower()
    if ext not in settings.allowed_video_extensions:
        allowed = ", ".join(settings.allowed_video_extensions)
        raise ValidationError(f"Unsupported video format '{ext or 'unknown'}'. Allowed: {allowed}.")
    return ext


def validate_sfx_extension(filename: str) -> str:
    """Verify the uploaded sound-effect filename has an allowed audio extension."""
    ext = Path(filename or "").suffix.lower()
    if ext not in settings.allowed_sfx_extensions:
        allowed = ", ".join(settings.allowed_sfx_extensions)
        raise ValidationError(f"Unsupported audio format '{ext or 'unknown'}'. Allowed: {allowed}.")
    return ext


def validate_identifier(identifier: str, label: str = "ID") -> str:
    """Validate opaque record identifiers before path or DB use."""
    if not identifier or not UUID_LIKE_RE.match(identifier):
        raise ValidationError(f"Invalid {label}.")
    return identifier


def resolve_confined_path(base_dir: Path, target_path: str | Path) -> Path:
    """Resolve a path and enforce it remains strictly inside base_dir."""
    base_resolved = base_dir.resolve()
    resolved = Path(target_path).resolve()
    try:
        resolved.relative_to(base_resolved)
    except ValueError as exc:
        raise ValidationError("Path escapes the allowed storage directory.") from exc
    if resolved == base_resolved:
        raise ValidationError("Target path cannot be the storage root directory.")
    return resolved


def validate_clip_duration(duration_seconds: int) -> int:
    """Ensure requested target clip duration is one of the supported presets."""
    if duration_seconds not in settings.allowed_clip_durations:
        allowed = ", ".join(str(d) for d in settings.allowed_clip_durations)
        raise ValidationError(f"Unsupported clip duration {duration_seconds}s. Choose one of: {allowed}s.")
    return duration_seconds
