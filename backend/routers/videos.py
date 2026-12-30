"""Video inspection, YouTube retrieval, local upload, streaming, and library routes."""

from __future__ import annotations

import math
import uuid
from pathlib import Path
from typing import Iterator

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from ..config import settings
from ..database import (
    create_job,
    create_video,
    delete_video,
    get_all_settings,
    get_video,
    list_clips,
    list_videos,
)
from ..services.job_manager import job_manager
from ..services.storage_service import ensure_disk_space, remove_clip_artifacts, remove_video_artifacts
from ..services.ytdlp_service import YtDlpUnavailableError, inspect_youtube_video
from ..validators import (
    ValidationError,
    resolve_confined_path,
    sanitize_filename,
    validate_clip_duration,
    validate_identifier,
    validate_video_extension,
    validate_youtube_url,
)


router = APIRouter(prefix="/api/videos", tags=["videos"])


class YouTubeInspectRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=2048)


class YouTubeIngestRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=2048)
    target_clip_duration: int = Field(default=30)
    chunk_minutes: int | None = Field(default=None, ge=2, le=60)
    title: str | None = Field(default=None, max_length=240)
    channel_name: str | None = Field(default=None, max_length=160)
    duration_seconds: float | None = Field(default=None, ge=0)


def _chunk_plan_preview(duration_seconds: float | None, chunk_minutes: int) -> dict:
    if not duration_seconds or duration_seconds <= 0:
        return {"chunk_minutes": chunk_minutes, "estimated_chunks": None}
    return {
        "chunk_minutes": chunk_minutes,
        "estimated_chunks": max(1, math.ceil(duration_seconds / (chunk_minutes * 60))),
    }


@router.get("")
def get_videos(
    search: str = Query(default="", max_length=200),
    status: str = Query(default="", max_length=40),
) -> dict:
    return {"videos": list_videos(search=search, status=status)}


@router.post("/inspect")
def inspect_youtube(payload: YouTubeInspectRequest) -> dict:
    try:
        canonical_url, _yt_id = validate_youtube_url(payload.url)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    app_settings = get_all_settings()
    chunk_minutes = int(app_settings.get("chunk_minutes") or settings.default_chunk_minutes)

    try:
        meta = inspect_youtube_video(canonical_url)
    except YtDlpUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    meta["chunk_plan"] = _chunk_plan_preview(meta.get("duration_seconds"), chunk_minutes)
    return meta


@router.post("/ingest/youtube", status_code=201)
def ingest_youtube(payload: YouTubeIngestRequest) -> dict:
    try:
        canonical_url, yt_id = validate_youtube_url(payload.url)
        target_dur = validate_clip_duration(payload.target_clip_duration)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    app_settings = get_all_settings()
    chunk_minutes = int(payload.chunk_minutes or app_settings.get("chunk_minutes") or settings.default_chunk_minutes)

    video = create_video(
        source_type="youtube",
        source_url=canonical_url,
        youtube_id=yt_id,
        title=(payload.title or "").strip() or f"YouTube Video ({yt_id})",
        channel_name=(payload.channel_name or "").strip() or None,
        duration_seconds=payload.duration_seconds,
        chunk_minutes=chunk_minutes,
        target_clip_duration=target_dur,
    )
    job = create_job(video["id"], "ingest_youtube", stage="Queued for Retrieval")
    job_manager.enqueue(job["id"])
    return {"video": video, "job": job}


@router.post("/upload", status_code=201)
async def upload_local_video(
    file: UploadFile = File(...),
    title: str = Form(default=""),
    target_clip_duration: int = Form(default=30),
    chunk_minutes: int | None = Form(default=None),
) -> dict:
    try:
        ext = validate_video_extension(file.filename or "")
        safe_original = sanitize_filename(file.filename or f"upload{ext}")
        target_dur = validate_clip_duration(int(target_clip_duration))
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    app_settings = get_all_settings()
    effective_chunks = int(chunk_minutes or app_settings.get("chunk_minutes") or settings.default_chunk_minutes)
    effective_chunks = max(2, min(60, effective_chunks))

    try:
        ensure_disk_space()
    except RuntimeError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc

    vid = f"vid_{uuid.uuid4().hex[:12]}"
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    dest = resolve_confined_path(settings.uploads_dir, settings.uploads_dir / f"{vid}{ext}")

    bytes_written = 0
    read_chunk_size = 1024 * 1024  # 1 MB streaming copy to keep RAM flat on multi-GB files
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(read_chunk_size)
                if not chunk:
                    break
                bytes_written += len(chunk)
                if bytes_written > settings.max_upload_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds the maximum allowed upload size ({settings.max_upload_bytes // (1024 * 1024)} MB).",
                    )
                out.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Failed to save uploaded file: {exc}") from exc
    finally:
        await file.close()

    if bytes_written == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    display_title = title.strip()[:240] or Path(safe_original).stem.replace("_", " ").strip() or "Uploaded Video"

    video = create_video(
        video_id=vid,
        source_type="local",
        title=display_title,
        original_filename=safe_original,
        file_path=str(dest),
        file_size_bytes=bytes_written,
        chunk_minutes=effective_chunks,
        target_clip_duration=target_dur,
    )
    job = create_job(video["id"], "ingest_local", stage="Queued for Inspection")
    job_manager.enqueue(job["id"])
    return {"video": video, "job": job}


@router.get("/{video_id}")
def get_video_detail(video_id: str) -> dict:
    try:
        validate_identifier(video_id, "video ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    video = get_video(video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found.")
    return video


@router.get("/{video_id}/thumbnail")
def get_video_thumbnail(video_id: str) -> FileResponse:
    try:
        validate_identifier(video_id, "video ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    video = get_video(video_id)
    if not video or not video.get("thumbnail_path"):
        raise HTTPException(status_code=404, detail="Thumbnail not available.")
    try:
        thumb_path = resolve_confined_path(settings.thumbnails_dir, video["thumbnail_path"])
    except ValidationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not thumb_path.is_file():
        raise HTTPException(status_code=404, detail="Thumbnail file missing.")
    return FileResponse(str(thumb_path), media_type="image/jpeg")


def _file_range_iterator(path: Path, start: int, length: int, chunk_size: int = 512 * 1024) -> Iterator[bytes]:
    remaining = length
    with path.open("rb") as f:
        f.seek(start)
        while remaining > 0:
            data = f.read(min(chunk_size, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


@router.get("/{video_id}/stream")
def stream_video(video_id: str, request: Request) -> StreamingResponse:
    try:
        validate_identifier(video_id, "video ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    video = get_video(video_id)
    if not video or not video.get("file_path"):
        raise HTTPException(status_code=404, detail="Video file not available.")
    try:
        media_path = resolve_confined_path(settings.data_dir, video["file_path"])
    except ValidationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not media_path.is_file():
        raise HTTPException(status_code=404, detail="Video file missing from disk.")

    file_size = media_path.stat().st_size
    ext = media_path.suffix.lower()
    mime_map = {
        ".mp4": "video/mp4",
        ".m4v": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".mkv": "video/x-matroska",
        ".avi": "video/x-msvideo",
    }
    media_type = mime_map.get(ext, "application/octet-stream")

    range_header = request.headers.get("range")
    if range_header and range_header.startswith("bytes="):
        parts = range_header.replace("bytes=", "").split("-", 1)
        try:
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if len(parts) > 1 and parts[1] else file_size - 1
        except ValueError as exc:
            raise HTTPException(status_code=416, detail="Invalid Range header.") from exc
        end = min(end, file_size - 1)
        if start < 0 or start > end or start >= file_size:
            raise HTTPException(status_code=416, detail="Requested range not satisfiable.")
        length = (end - start) + 1
        headers = {
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
        }
        return StreamingResponse(
            _file_range_iterator(media_path, start, length),
            status_code=206,
            media_type=media_type,
            headers=headers,
        )

    headers = {"Accept-Ranges": "bytes", "Content-Length": str(file_size)}
    return StreamingResponse(
        _file_range_iterator(media_path, 0, file_size),
        status_code=200,
        media_type=media_type,
        headers=headers,
    )


@router.post("/{video_id}/reprocess")
def reprocess_video(video_id: str) -> dict:
    try:
        validate_identifier(video_id, "video ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    video = get_video(video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found.")
    job_type = "ingest_youtube" if video["source_type"] == "youtube" else "ingest_local"
    job = create_job(video_id, job_type, stage="Queued for Reprocessing")
    job_manager.enqueue(job["id"])
    return {"video": video, "job": job}


@router.delete("")
def clear_finished_videos() -> dict:
    """Delete all non-active (ready/failed/cancelled) videos and remove their source, chunk, and clip files."""
    videos = list_videos()
    targets = [v for v in videos if v.get("status") not in {"queued", "processing"}]
    deleted_count = 0
    for video in targets:
        vid = str(video["id"])
        for clip in list_clips(video_id=vid):
            remove_clip_artifacts(clip)
        remove_video_artifacts(video)
        if delete_video(vid):
            deleted_count += 1
    return {"deleted_count": deleted_count}


@router.delete("/{video_id}")
def remove_video(video_id: str) -> dict:
    try:
        validate_identifier(video_id, "video ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    video = get_video(video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found.")
    for clip in list_clips(video_id=video_id):
        remove_clip_artifacts(clip)
    remove_video_artifacts(video)
    deleted = delete_video(video_id)
    return {"deleted": deleted, "id": video_id}
