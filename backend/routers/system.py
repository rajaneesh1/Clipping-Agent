"""System diagnostics and settings routes."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..database import get_all_settings, mark_all_audio_chunks_cleaned, update_settings
from ..services.storage_service import cleanup_temp_artifacts, get_storage_breakdown
from ..services.system_service import get_system_capabilities


router = APIRouter(prefix="/api", tags=["system"])


class SettingsUpdate(BaseModel):
    chunk_minutes: int | None = Field(default=None, ge=2, le=60)
    hardware_mode: Literal["auto", "cpu", "nvidia_cuda"] | None = None
    default_clip_duration: Literal[15, 30, 45, 60] | None = None
    max_clips_per_video: int | None = Field(default=None, ge=5, le=20)
    content_style: Literal["talking_head", "gaming", "livestream", "balanced"] | None = None
    ollama_base_url: str | None = Field(default=None, max_length=256)
    ollama_model: str | None = Field(default=None, max_length=128)
    whisper_model: Literal["tiny", "base", "small", "medium", "large-v3"] | None = None
    whisper_compute_type: Literal["int8_float16", "float16", "int8"] | None = None
    whisper_language: Literal["hinglish", "en", "hi", "auto"] | None = None
    publishing_mode: Literal["review", "automatic"] | None = None
    require_first_upload_approval: bool | None = None
    auto_subtitles: bool | None = None
    auto_zoom_effects: bool | None = None
    render_layout: Literal["smart_crop", "blur_fit"] | None = None
    ffmpeg_threads: int | None = Field(default=None, ge=0, le=32)


@router.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "ClipAgent AI"}


@router.get("/system/capabilities")
def system_capabilities() -> dict:
    return get_system_capabilities()


@router.get("/system/storage")
def system_storage() -> dict:
    return get_storage_breakdown()


@router.post("/system/storage/cleanup-chunks")
def system_cleanup_chunks() -> dict:
    result = cleanup_temp_artifacts()
    updated_videos = mark_all_audio_chunks_cleaned()
    return {
        **result,
        "updated_videos": updated_videos,
        "storage": get_storage_breakdown(),
    }


@router.get("/settings")
def read_settings() -> dict:
    return get_all_settings()


@router.put("/settings")
def write_settings(payload: SettingsUpdate) -> dict:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    if "ollama_base_url" in updates:
        url = str(updates["ollama_base_url"]).strip().rstrip("/")
        if not (url.startswith("http://127.0.0.1") or url.startswith("http://localhost")):
            raise HTTPException(
                status_code=400,
                detail="For local privacy, Ollama URL must point to localhost or 127.0.0.1.",
            )
        updates["ollama_base_url"] = url
    return update_settings(updates)
