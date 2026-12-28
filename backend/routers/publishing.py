"""Phase 5 publishing, OAuth 2.0 authorization, scheduling, and explicit upload approval routes."""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ..config import settings
from ..database import (
    create_publish_schedule,
    delete_oauth_account,
    delete_publish_schedule,
    get_all_settings,
    get_clip,
    get_oauth_account,
    get_publish_schedule,
    has_prior_published_upload,
    list_clips,
    list_public_oauth_accounts,
    list_publish_schedules,
    update_clip,
    update_publish_schedule,
)
from ..services.publishing_service import (
    build_authorization_url,
    consume_oauth_state,
    enforce_publish_authorization,
    exchange_code_and_store_account,
    get_redirect_uri,
    is_platform_configured,
    publish_instagram_reel,
    propose_schedule_slots,
    upload_youtube_short,
)
from ..validators import ValidationError, resolve_confined_path, validate_identifier


router = APIRouter(prefix="/api/publishing", tags=["publishing"])
callback_router = APIRouter(tags=["oauth-callback"])

STATE_COOKIE_NAME = "clipagent_oauth_state_nonce"


class ScheduleCreatePayload(BaseModel):
    clip_id: str = Field(..., min_length=6, max_length=64)
    platform: Literal["youtube_shorts", "instagram_reels"]
    scheduled_for: str = Field(..., min_length=10, max_length=48)
    approved_by_user: bool = False


class ScheduleUpdatePayload(BaseModel):
    scheduled_for: str | None = Field(default=None, min_length=10, max_length=48)
    approved_by_user: bool | None = None
    status: Literal["awaiting_approval", "approved", "cancelled"] | None = None


class ScheduleProposePayload(BaseModel):
    platforms: list[Literal["youtube_shorts", "instagram_reels"]] = Field(
        default_factory=lambda: ["youtube_shorts"]
    )
    video_id: str | None = None


class PublishNowPayload(BaseModel):
    privacy_status: Literal["private", "unlisted", "public"] = "private"


def _build_account_summary(platform: str, public_map: dict[str, dict]) -> dict:
    configured = is_platform_configured(platform)
    acct = public_map.get(platform)
    redirect_uri = get_redirect_uri(platform)
    if acct:
        return {
            "connected": True,
            "configured": configured,
            "status": "connected",
            "account_name": acct.get("account_name"),
            "account_id": acct.get("account_id"),
            "connected_at": acct.get("connected_at"),
            "redirect_uri": redirect_uri,
            "note": f"Connected as {acct.get('account_name') or platform}.",
        }
    if configured:
        return {
            "connected": False,
            "configured": True,
            "status": "ready_to_connect",
            "account_name": None,
            "account_id": None,
            "connected_at": None,
            "redirect_uri": redirect_uri,
            "note": "Credentials configured. Click Connect to authorize via OAuth.",
        }
    env_names = (
        "YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET"
        if platform == "youtube"
        else "INSTAGRAM_APP_ID / INSTAGRAM_APP_SECRET"
    )
    return {
        "connected": False,
        "configured": False,
        "status": "not_configured",
        "account_name": None,
        "account_id": None,
        "connected_at": None,
        "redirect_uri": redirect_uri,
        "note": f"Set {env_names} to enable official OAuth publishing.",
    }


@router.get("/overview")
def publishing_overview() -> dict:
    app_settings = get_all_settings()
    public_accounts = list_public_oauth_accounts()
    return {
        "publishing_mode": app_settings.get("publishing_mode", "review"),
        "require_first_upload_approval": bool(app_settings.get("require_first_upload_approval", True)),
        "has_prior_published_upload": has_prior_published_upload(),
        "accounts": {
            "youtube": _build_account_summary("youtube", public_accounts),
            "instagram": _build_account_summary("instagram", public_accounts),
        },
        "schedules": list_publish_schedules(),
    }


@router.get("/accounts/{platform}/auth-url")
def get_oauth_url(platform: Literal["youtube", "instagram"], response: Response) -> dict:
    try:
        auth_url, nonce = build_authorization_url(platform)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    is_https = get_redirect_uri(platform).startswith("https://")
    response.set_cookie(
        key=STATE_COOKIE_NAME,
        value=nonce,
        httponly=True,
        secure=is_https,
        samesite="none" if is_https else "lax",
        path=f"/auth/callback/{platform}",
        max_age=600,
    )
    return {"url": auth_url, "redirect_uri": get_redirect_uri(platform)}


@router.post("/accounts/{platform}/disconnect")
def disconnect_account(platform: Literal["youtube", "instagram"]) -> dict:
    removed = delete_oauth_account(platform)
    return {"disconnected": removed, "platform": platform}


@router.post("/schedules", status_code=201)
def create_schedule(payload: ScheduleCreatePayload) -> dict:
    try:
        validate_identifier(payload.clip_id, "clip ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clip = get_clip(payload.clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found.")
    try:
        datetime.fromisoformat(payload.scheduled_for.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="scheduled_for must be a valid ISO-8601 timestamp.") from exc

    created = create_publish_schedule(
        clip_id=payload.clip_id,
        platform=payload.platform,
        scheduled_for=payload.scheduled_for,
        approved_by_user=payload.approved_by_user,
    )
    return {"schedule": created}


@router.post("/schedules/propose", status_code=201)
def propose_schedules(payload: ScheduleProposePayload) -> dict:
    clips = list_clips(video_id=payload.video_id or "", sort_by="score")
    eligible = [c for c in clips if c.get("has_file") or c.get("status") in {"ready", "approved"}]
    if not eligible:
        eligible = clips
    existing = list_publish_schedules()
    proposals = propose_schedule_slots(
        clips=eligible,
        platforms=list(payload.platforms),
        existing_schedules=existing,
    )
    created = [
        create_publish_schedule(
            clip_id=p["clip_id"],
            platform=p["platform"],
            scheduled_for=p["scheduled_for"],
            approved_by_user=False,
        )
        for p in proposals
    ]
    return {"created": created, "count": len(created)}


@router.patch("/schedules/{schedule_id}")
def update_schedule(schedule_id: str, payload: ScheduleUpdatePayload) -> dict:
    try:
        validate_identifier(schedule_id, "schedule ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    existing = get_publish_schedule(schedule_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Schedule entry not found.")

    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    if "scheduled_for" in updates:
        try:
            datetime.fromisoformat(str(updates["scheduled_for"]).replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid scheduled_for timestamp.") from exc
    if updates.get("approved_by_user") is True and "status" not in updates:
        if existing["status"] == "awaiting_approval":
            updates["status"] = "approved"
    elif updates.get("approved_by_user") is False and "status" not in updates:
        if existing["status"] == "approved":
            updates["status"] = "awaiting_approval"

    updated = update_publish_schedule(schedule_id, **updates)
    return {"schedule": updated}


@router.delete("/schedules/{schedule_id}")
def remove_schedule(schedule_id: str) -> dict:
    try:
        validate_identifier(schedule_id, "schedule ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    existing = get_publish_schedule(schedule_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Schedule entry not found.")
    delete_publish_schedule(schedule_id)
    return {"deleted": True, "id": schedule_id}


@router.post("/schedules/{schedule_id}/publish")
def publish_now(schedule_id: str, payload: PublishNowPayload | None = None) -> dict:
    try:
        validate_identifier(schedule_id, "schedule ID")
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    schedule = get_publish_schedule(schedule_id)
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule entry not found.")
    if schedule["status"] == "published":
        raise HTTPException(status_code=409, detail="This clip has already been published.")

    app_settings = get_all_settings()
    try:
        enforce_publish_authorization(
            schedule=schedule,
            app_settings=app_settings,
            has_prior_published=has_prior_published_upload(),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    clip = get_clip(schedule["clip_id"])
    if not clip or not clip.get("file_path"):
        raise HTTPException(status_code=409, detail="Render this clip to 1080×1920 MP4 before publishing.")

    platform_key = "youtube" if schedule["platform"] == "youtube_shorts" else "instagram"
    account = get_oauth_account(platform_key)
    if not account:
        raise HTTPException(
            status_code=409,
            detail=f"Connect your {platform_key.title()} account via OAuth before publishing.",
        )

    try:
        media_path = resolve_confined_path(settings.clips_dir, clip["file_path"])
    except ValidationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    update_publish_schedule(schedule_id, status="uploading", error_message=None)
    try:
        if platform_key == "youtube":
            privacy = payload.privacy_status if payload else "private"
            remote_id = upload_youtube_short(
                video_path=media_path,
                clip=clip,
                account=account,
                privacy_status=privacy,
            )
        else:
            media_base = os.getenv("PUBLIC_MEDIA_BASE_URL", "").strip().rstrip("/")
            if not media_base:
                raise RuntimeError(
                    "Instagram Graph API requires a publicly accessible HTTPS video URL. "
                    "Set PUBLIC_MEDIA_BASE_URL to enable direct Reels publishing."
                )
            public_url = f"{media_base}/api/clips/{clip['id']}/stream"
            remote_id = publish_instagram_reel(
                clip=clip,
                account=account,
                public_video_url=public_url,
            )
    except Exception as exc:
        failed = update_publish_schedule(schedule_id, status="failed", error_message=str(exc)[:400])
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    updated = update_publish_schedule(
        schedule_id,
        status="published",
        remote_post_id=remote_id,
        error_message=None,
    )
    update_clip(clip["id"], status="published")
    return {"schedule": updated, "remote_post_id": remote_id}


def _callback_html(platform: str, success: bool, error_message: str = "") -> str:
    payload = (
        {"type": "OAUTH_AUTH_SUCCESS", "platform": platform}
        if success
        else {"type": "OAUTH_AUTH_ERROR", "platform": platform, "error": error_message or "Authorization failed."}
    )
    safe_json = json.dumps(payload).replace("<", "\\u003c")
    label = "YouTube" if platform == "youtube" else "Instagram"
    msg = (
        f"{label} account connected. This window will close automatically."
        if success
        else f"{label} authorization failed. You can close this window and try again."
    )
    return f"""<!doctype html>
<html>
  <head><meta charset="utf-8" /><title>{label} Authorization</title></head>
  <body>
    <script>
      (function () {{
        var msg = {safe_json};
        if (window.opener) {{
          window.opener.postMessage(msg, window.location.origin);
          window.close();
        }} else {{
          window.location.href = '/';
        }}
      }})();
    </script>
    <p>{msg}</p>
  </body>
</html>"""


def _handle_oauth_callback(platform: Literal["youtube", "instagram"], request: Request) -> HTMLResponse:
    error_param = request.query_params.get("error")
    if error_param:
        resp = HTMLResponse(_callback_html(platform, False, error_param), status_code=400)
        resp.delete_cookie(STATE_COOKIE_NAME, path=f"/auth/callback/{platform}")
        return resp

    code = request.query_params.get("code", "")
    state = request.query_params.get("state", "")
    nonce = request.cookies.get(STATE_COOKIE_NAME, "")
    if not code or not consume_oauth_state(platform, state, nonce):
        resp = HTMLResponse(_callback_html(platform, False, "Invalid or expired OAuth state."), status_code=400)
        resp.delete_cookie(STATE_COOKIE_NAME, path=f"/auth/callback/{platform}")
        return resp

    try:
        exchange_code_and_store_account(platform, code)
        resp = HTMLResponse(_callback_html(platform, True), status_code=200)
    except Exception as exc:
        resp = HTMLResponse(_callback_html(platform, False, str(exc)[:180]), status_code=400)

    resp.delete_cookie(STATE_COOKIE_NAME, path=f"/auth/callback/{platform}")
    return resp


@callback_router.get("/auth/callback/youtube")
@callback_router.get("/auth/callback/youtube/")
def youtube_oauth_callback(request: Request) -> HTMLResponse:
    return _handle_oauth_callback("youtube", request)


@callback_router.get("/auth/callback/instagram")
@callback_router.get("/auth/callback/instagram/")
def instagram_oauth_callback(request: Request) -> HTMLResponse:
    return _handle_oauth_callback("instagram", request)
