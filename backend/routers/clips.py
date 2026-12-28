"""Clips gallery, Phase 3 highlight analysis, Phase 4 vertical rendering, streaming, and downloads."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from ..config import settings
from ..database import (
    create_job,
    delete_clip,
    get_clip,
    get_video,
    list_clips,
    update_clip,
)
from ..services.job_manager import job_manager
from ..services.storage_service import remove_clip_artifacts
from ..validators import ValidationError, resolve_confined_path, sanitize_filename, validate_identifier


router = APIRouter(prefix="/api/clips", tags=["clips"])


class ClipUpdatePayload(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=180)
    hook_text: str | None = Field(default=None, max_length=160)
    description: str | None = Field(default=None, max_length=800)
    hashtags: list[str] | None = None
    status: Literal["draft", "approved", "ready"] | None = None


class RenderClipPayload(BaseModel):
    layout: Literal["smart_crop", "blur_fit"] | None = None
    burn_subtitles: bool | None = None
    include_hook: bool | None = None
    dynamic_zoom: bool | None = None


@router.get("")
def get_clips(
    video_id: str = Query(default="", max_length=64),
    duration: int | None = Query(default=None),
    min_score: float = Query(default=0.0, ge=0.0, le=100.0),
    search: str = Query(default="", max_length=160),
    sort: Literal["score", "timeline"] = Query(default="score"),
) -> dict:
    clips = list_clips(
        video_id=video_id,
        duration=duration,
        min_score=min_score,
        search=search,
        sort_by=sort,
    )
    return {
        "clips": clips,
        "phase_status": "phase_4_active",
        "note": "Watermark-free 1080×1920 vertical rendering with subtitles, opening hooks, and dynamic zoom is active.",
    }


@router.post("/analyze/{video_id}", status_code=202)
def trigger_highlight_analysis(video_id: str) -> dict:
    try:
        validate_identifier(video_id, "video ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    video = get_video(video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video not found.")
    if video["status"] != "ready":
        raise HTTPException(
            status_code=409,
            detail="Video must finish Phase 2 preparation before AI highlight analysis.",
        )
    job = create_job(video_id, "analyze_highlights", stage="Queued for Highlight Analysis")
    job_manager.enqueue(job["id"])
    return {"video_id": video_id, "job": job}


@router.post("/{clip_id}/render", status_code=202)
def trigger_clip_render(clip_id: str, payload: RenderClipPayload | None = None) -> dict:
    try:
        validate_identifier(clip_id, "clip ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clip = get_clip(clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found.")
    video = get_video(clip["video_id"])
    if not video or not video.get("file_path"):
        raise HTTPException(status_code=409, detail="Source video file is unavailable.")

    opts = payload.model_dump(exclude_none=True) if payload else {}
    job = create_job(
        clip["video_id"],
        "render_clip",
        stage="Queued for 9:16 Export",
        clip_id=clip_id,
        metadata=opts,
    )
    job_manager.enqueue(job["id"])
    return {"clip_id": clip_id, "job": job}


@router.post("/render-batch/{video_id}", status_code=202)
def trigger_batch_render(video_id: str, payload: RenderClipPayload | None = None) -> dict:
    try:
        validate_identifier(video_id, "video ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    video = get_video(video_id)
    if not video or not video.get("file_path"):
        raise HTTPException(status_code=404, detail="Source video file not available.")

    clips = [c for c in list_clips(video_id=video_id) if not c.get("has_file")]
    if not clips:
        return {"video_id": video_id, "jobs": [], "message": "All clips are already rendered."}

    opts = payload.model_dump(exclude_none=True) if payload else {}
    created_jobs = []
    for clip in clips:
        job = create_job(
            video_id,
            "render_clip",
            stage="Queued for 9:16 Export",
            clip_id=clip["id"],
            metadata=opts,
        )
        job_manager.enqueue(job["id"])
        created_jobs.append(job)

    return {"video_id": video_id, "jobs": created_jobs}


@router.get("/{clip_id}")
def get_clip_detail(clip_id: str) -> dict:
    try:
        validate_identifier(clip_id, "clip ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clip = get_clip(clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found.")
    return clip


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


@router.get("/{clip_id}/stream")
def stream_rendered_clip(clip_id: str, request: Request) -> StreamingResponse:
    try:
        validate_identifier(clip_id, "clip ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clip = get_clip(clip_id)
    if not clip or not clip.get("file_path"):
        raise HTTPException(status_code=404, detail="Rendered clip file not available.")
    try:
        media_path = resolve_confined_path(settings.clips_dir, clip["file_path"])
    except ValidationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not media_path.is_file():
        raise HTTPException(status_code=404, detail="Rendered clip file missing from disk.")

    file_size = media_path.stat().st_size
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
            media_type="video/mp4",
            headers=headers,
        )

    headers = {"Accept-Ranges": "bytes", "Content-Length": str(file_size)}
    return StreamingResponse(
        _file_range_iterator(media_path, 0, file_size),
        status_code=200,
        media_type="video/mp4",
        headers=headers,
    )


@router.get("/{clip_id}/download")
def download_rendered_clip(clip_id: str) -> FileResponse:
    try:
        validate_identifier(clip_id, "clip ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clip = get_clip(clip_id)
    if not clip or not clip.get("file_path"):
        raise HTTPException(status_code=404, detail="Rendered clip file not available.")
    try:
        media_path = resolve_confined_path(settings.clips_dir, clip["file_path"])
    except ValidationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not media_path.is_file():
        raise HTTPException(status_code=404, detail="Rendered clip file missing.")
    download_name = sanitize_filename(f"{clip['title']}_9x16.mp4")
    return FileResponse(str(media_path), media_type="video/mp4", filename=download_name)


@router.get("/{clip_id}/subtitles")
def download_clip_subtitles(clip_id: str) -> FileResponse:
    try:
        validate_identifier(clip_id, "clip ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clip = get_clip(clip_id)
    if not clip or not clip.get("subtitle_path"):
        raise HTTPException(status_code=404, detail="Subtitles file not available for this clip.")
    try:
        sub_path = resolve_confined_path(settings.clips_dir, clip["subtitle_path"])
    except ValidationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not sub_path.is_file():
        raise HTTPException(status_code=404, detail="Subtitles file missing.")
    download_name = sanitize_filename(f"{clip['title']}.srt")
    return FileResponse(str(sub_path), media_type="application/x-subrip", filename=download_name)


@router.get("/{clip_id}/thumbnail")
def get_clip_thumbnail(clip_id: str) -> FileResponse:
    try:
        validate_identifier(clip_id, "clip ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clip = get_clip(clip_id)
    if not clip or not clip.get("thumbnail_path"):
        raise HTTPException(status_code=404, detail="Clip thumbnail not available.")
    try:
        thumb_path = resolve_confined_path(settings.thumbnails_dir, clip["thumbnail_path"])
    except ValidationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not thumb_path.is_file():
        raise HTTPException(status_code=404, detail="Clip thumbnail missing.")
    return FileResponse(str(thumb_path), media_type="image/jpeg")


@router.patch("/{clip_id}")
def edit_clip(clip_id: str, payload: ClipUpdatePayload) -> dict:
    try:
        validate_identifier(clip_id, "clip ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    existing = get_clip(clip_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Clip not found.")

    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    if "hashtags" in updates:
        updates["hashtags"] = [
            (f"#{str(tag).lstrip('#').strip().replace(' ', '')}").lower()
            for tag in updates["hashtags"]
            if str(tag).strip()
        ][:10]
    updated = update_clip(clip_id, **updates)
    return {"clip": updated}


@router.delete("/{clip_id}")
def remove_clip(clip_id: str) -> dict:
    try:
        validate_identifier(clip_id, "clip ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clip = get_clip(clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found.")
    remove_clip_artifacts(clip)
    delete_clip(clip_id)
    return {"deleted": True, "id": clip_id}
