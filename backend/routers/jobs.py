"""Processing history, job progress SSE streaming, retry, and cancel routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from ..database import clear_finished_jobs, delete_job, get_job, list_jobs
from ..services.job_manager import job_manager
from ..validators import ValidationError, validate_identifier


router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("")
def get_jobs(
    status: str = Query(default="", max_length=40),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict:
    return {"jobs": list_jobs(status=status, limit=limit)}


@router.get("/{job_id}")
def get_job_detail(job_id: str) -> dict:
    try:
        validate_identifier(job_id, "job ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job


@router.get("/{job_id}/stream")
async def stream_job(job_id: str) -> StreamingResponse:
    try:
        validate_identifier(job_id, "job ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return StreamingResponse(
        job_manager.stream_job_events(job_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{job_id}/retry")
def retry_job(job_id: str) -> dict:
    try:
        validate_identifier(job_id, "job ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    updated = job_manager.retry_job(job_id)
    if not updated:
        raise HTTPException(status_code=409, detail="Only failed or cancelled jobs can be retried.")
    return {"job": updated}


@router.post("/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    try:
        validate_identifier(job_id, "job ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    cancelled = job_manager.cancel_job(job_id)
    if not cancelled:
        raise HTTPException(status_code=409, detail="Job is not currently running or queued.")
    return {"cancelled": True, "id": job_id}


@router.delete("")
def clear_jobs() -> dict:
    removed = clear_finished_jobs()
    return {"deleted_count": removed}


@router.delete("/{job_id}")
def remove_job(job_id: str) -> dict:
    try:
        validate_identifier(job_id, "job ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.get("status") in {"queued", "running"}:
        raise HTTPException(status_code=409, detail="Cancel this active job before deleting it.")
    delete_job(job_id)
    return {"deleted": True, "id": job_id}
