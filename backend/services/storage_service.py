"""Safe local file storage helpers and disk-space guards."""

from __future__ import annotations

import shutil
from pathlib import Path

from ..config import settings
from ..validators import resolve_confined_path


def get_disk_usage_bytes() -> dict[str, int]:
    settings.ensure_directories()
    usage = shutil.disk_usage(str(settings.data_dir))
    return {
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
    }


def ensure_disk_space(required_bytes: int = 0) -> None:
    usage = get_disk_usage_bytes()
    needed = max(required_bytes, settings.min_free_disk_bytes)
    if usage["free_bytes"] < needed:
        free_mb = usage["free_bytes"] / (1024 * 1024)
        needed_mb = needed / (1024 * 1024)
        raise RuntimeError(
            f"Insufficient disk space: {free_mb:.0f} MB free, at least {needed_mb:.0f} MB required."
        )


def remove_video_artifacts(video: dict) -> None:
    """Safely remove files associated with a video strictly inside data_dir."""
    for key in ("file_path", "thumbnail_path"):
        raw = video.get(key)
        if not raw:
            continue
        try:
            target = resolve_confined_path(settings.data_dir, raw)
            if target.is_file():
                target.unlink(missing_ok=True)
        except Exception:
            pass

    vid = video.get("id")
    if vid:
        try:
            chunk_dir = resolve_confined_path(settings.chunks_dir, settings.chunks_dir / str(vid))
            if chunk_dir.is_dir():
                shutil.rmtree(chunk_dir, ignore_errors=True)
        except Exception:
            pass


def remove_clip_artifacts(clip: dict) -> None:
    """Safely remove rendered MP4, subtitle (.srt/.ass), and thumbnail files for a clip."""
    for key in ("file_path", "thumbnail_path", "subtitle_path"):
        raw = clip.get(key)
        if not raw:
            continue
        try:
            target = resolve_confined_path(settings.data_dir, raw)
            if target.is_file():
                target.unlink(missing_ok=True)
        except Exception:
            pass

    cid = clip.get("id")
    if cid:
        for ext in (".ass", ".srt", ".tmp.mp4"):
            try:
                target = resolve_confined_path(settings.clips_dir, settings.clips_dir / f"{cid}{ext}")
                if target.is_file():
                    target.unlink(missing_ok=True)
            except Exception:
                pass


def _dir_stats(directory: Path) -> dict[str, int]:
    """Return total byte size and regular file count inside a directory."""
    if not directory.is_dir():
        return {"bytes": 0, "files": 0}
    total_bytes = 0
    file_count = 0
    for item in directory.rglob("*"):
        if item.is_file():
            try:
                total_bytes += item.stat().st_size
                file_count += 1
            except OSError:
                pass
    return {"bytes": total_bytes, "files": file_count}


def get_storage_breakdown() -> dict:
    """Return real local disk usage grouped by ClipAgent AI media directories."""
    settings.ensure_directories()
    categories = {
        "uploads": _dir_stats(settings.uploads_dir),
        "downloads": _dir_stats(settings.downloads_dir),
        "chunks": _dir_stats(settings.chunks_dir),
        "clips": _dir_stats(settings.clips_dir),
        "thumbnails": _dir_stats(settings.thumbnails_dir),
    }
    total_app_bytes = sum(cat["bytes"] for cat in categories.values())
    return {
        "categories": categories,
        "total_app_bytes": total_app_bytes,
        "reclaimable_bytes": categories["chunks"]["bytes"],
        "disk": get_disk_usage_bytes(),
    }


def cleanup_temp_artifacts() -> dict[str, int]:
    """Safely remove temporary audio chunk WAVs and partial .tmp.mp4 render files."""
    settings.ensure_directories()
    reclaimed_bytes = 0
    removed_files = 0

    # Remove all temporary chunk files inside chunks_dir while preserving the base folder
    if settings.chunks_dir.is_dir():
        for entry in list(settings.chunks_dir.rglob("*")):
            if entry.is_file():
                try:
                    safe = resolve_confined_path(settings.chunks_dir, entry)
                    size = safe.stat().st_size
                    safe.unlink(missing_ok=True)
                    reclaimed_bytes += size
                    removed_files += 1
                except Exception:
                    pass
        # Prune now-empty per-video chunk subdirectories
        for entry in sorted(settings.chunks_dir.rglob("*"), reverse=True):
            if entry.is_dir():
                try:
                    safe_dir = resolve_confined_path(settings.chunks_dir, entry)
                    if not any(safe_dir.iterdir()):
                        safe_dir.rmdir()
                except Exception:
                    pass

    # Remove leftover partial render temp files (*.tmp.mp4) inside clips_dir
    if settings.clips_dir.is_dir():
        for entry in list(settings.clips_dir.glob("*.tmp.mp4")):
            if entry.is_file():
                try:
                    safe = resolve_confined_path(settings.clips_dir, entry)
                    size = safe.stat().st_size
                    safe.unlink(missing_ok=True)
                    reclaimed_bytes += size
                    removed_files += 1
                except Exception:
                    pass

    return {
        "reclaimed_bytes": reclaimed_bytes,
        "removed_files": removed_files,
    }
