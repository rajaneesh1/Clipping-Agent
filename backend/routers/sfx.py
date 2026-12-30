"""Upload, list, stream, and delete user-supplied licensed sound effects."""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ..config import settings
from ..database import create_sfx_asset, delete_sfx_asset, get_sfx_asset, list_sfx_assets
from ..services.ffprobe_service import probe_video
from ..validators import (
    ValidationError,
    resolve_confined_path,
    sanitize_filename,
    validate_identifier,
    validate_sfx_extension,
)

router = APIRouter(prefix="/api/sfx", tags=["sfx"])


@router.get("")
def get_sfx_library() -> dict:
    return {"sfx": list_sfx_assets()}


@router.post("/upload", status_code=201)
async def upload_sfx(
    file: UploadFile = File(...),
    name: str | None = Form(default=None),
) -> dict:
    orig_name = sanitize_filename(file.filename or "sfx.wav")
    try:
        ext = validate_sfx_extension(orig_name)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    settings.sfx_dir.mkdir(parents=True, exist_ok=True)
    asset_id = f"sfx_{uuid.uuid4().hex[:12]}"
    dest = settings.sfx_dir / f"{asset_id}{ext}"

    total = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(256 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > settings.max_sfx_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Sound effect exceeds {settings.max_sfx_bytes // (1024 * 1024)} MB limit.",
                    )
                out.write(chunk)
        if total == 0:
            raise HTTPException(status_code=400, detail="Uploaded audio file is empty.")

        meta = probe_video(dest)
        if not meta.get("has_audio") or float(meta.get("duration_seconds") or 0.0) <= 0.05:
            raise HTTPException(
                status_code=400,
                detail="File does not contain a valid playable audio track.",
            )
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Invalid audio file: {exc}") from exc
    finally:
        await file.close()

    display_name = (name or Path(orig_name).stem.replace("_", " ")).strip()[:120] or orig_name
    record = create_sfx_asset(
        asset_id=asset_id,
        name=display_name,
        original_filename=orig_name,
        file_path=str(dest),
        duration_seconds=meta.get("duration_seconds"),
        file_size_bytes=total,
    )
    return {"sfx": record}


@router.get("/{asset_id}/stream")
def stream_sfx(asset_id: str) -> FileResponse:
    try:
        validate_identifier(asset_id, "sound effect ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    asset = get_sfx_asset(asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Sound effect not found.")
    try:
        safe_path = resolve_confined_path(settings.sfx_dir, asset["file_path"])
    except ValidationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not safe_path.is_file():
        raise HTTPException(status_code=404, detail="Sound effect file missing from disk.")
    return FileResponse(str(safe_path))


@router.delete("/{asset_id}")
def remove_sfx(asset_id: str) -> dict:
    try:
        validate_identifier(asset_id, "sound effect ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    asset = get_sfx_asset(asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Sound effect not found.")
    try:
        safe_path = resolve_confined_path(settings.sfx_dir, asset["file_path"])
        safe_path.unlink(missing_ok=True)
    except ValidationError:
        pass
    delete_sfx_asset(asset_id)
    return {"deleted": True, "id": asset_id}
