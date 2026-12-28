"""Official YouTube Data API v3 (Shorts) & Instagram Graph API (Reels) publishing service.

Uses Python standard library HTTP only (`urllib.request`) — zero paid SDKs or extra deps.
Every outbound OAuth/publishing endpoint is pinned to official Google or Meta HTTPS hosts.
Tokens are never returned in API payloads or written to logs.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import database
from ..config import settings


# Strict official HTTPS endpoints
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"

INSTAGRAM_AUTH_URL = "https://www.instagram.com/oauth/authorize"
INSTAGRAM_TOKEN_URL = "https://api.instagram.com/oauth/access_token"
INSTAGRAM_GRAPH_BASE = "https://graph.instagram.com"
INSTAGRAM_SCOPES = "instagram_business_basic,instagram_business_content_publish"

_STATE_TTL_SECONDS = 600
_MAX_PENDING_STATES = 500
_state_lock = threading.Lock()
_pending_states: dict[str, dict[str, Any]] = {}


def _app_base_url() -> str:
    raw = os.getenv("APP_URL", "").strip()
    if raw:
        return raw.rstrip("/")
    return f"http://127.0.0.1:{settings.api_port}"


def get_redirect_uri(platform: str) -> str:
    if platform not in {"youtube", "instagram"}:
        raise ValueError("Unsupported platform.")
    return f"{_app_base_url()}/auth/callback/{platform}"


def is_platform_configured(platform: str) -> bool:
    if platform == "youtube":
        return bool(os.getenv("YOUTUBE_CLIENT_ID", "").strip() and os.getenv("YOUTUBE_CLIENT_SECRET", "").strip())
    if platform == "instagram":
        return bool(os.getenv("INSTAGRAM_APP_ID", "").strip() and os.getenv("INSTAGRAM_APP_SECRET", "").strip())
    return False


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def create_oauth_state(platform: str) -> tuple[str, str]:
    now = time.time()
    with _state_lock:
        expired = [k for k, v in _pending_states.items() if v["expires_at"] <= now]
        for k in expired:
            _pending_states.pop(k, None)
        while len(_pending_states) >= _MAX_PENDING_STATES:
            oldest = next(iter(_pending_states), None)
            if oldest is None:
                break
            _pending_states.pop(oldest, None)
        state = secrets.token_hex(32)
        nonce = secrets.token_hex(32)
        _pending_states[state] = {
            "platform": platform,
            "nonce_hash": _sha256_hex(nonce),
            "expires_at": now + _STATE_TTL_SECONDS,
        }
    return state, nonce


def consume_oauth_state(platform: str, incoming_state: str, cookie_nonce: str) -> bool:
    if not incoming_state or not cookie_nonce:
        return False
    with _state_lock:
        entry = _pending_states.pop(incoming_state, None)
    if not entry:
        return False
    if entry["platform"] != platform or entry["expires_at"] <= time.time():
        return False
    return hmac.compare_digest(entry["nonce_hash"], _sha256_hex(cookie_nonce))


def build_authorization_url(platform: str) -> tuple[str, str]:
    """Build official provider OAuth authorization URL and return (url, nonce_cookie_value)."""
    if not is_platform_configured(platform):
        env_hint = (
            "YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET"
            if platform == "youtube"
            else "INSTAGRAM_APP_ID and INSTAGRAM_APP_SECRET"
        )
        raise RuntimeError(f"OAuth credentials missing. Configure {env_hint} first.")

    state, nonce = create_oauth_state(platform)
    redirect_uri = get_redirect_uri(platform)

    if platform == "youtube":
        params = {
            "client_id": os.environ["YOUTUBE_CLIENT_ID"].strip(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": YOUTUBE_SCOPES,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
        return f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}", nonce

    params = {
        "client_id": os.environ["INSTAGRAM_APP_ID"].strip(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": INSTAGRAM_SCOPES,
        "state": state,
    }
    return f"{INSTAGRAM_AUTH_URL}?{urllib.parse.urlencode(params)}", nonce


def _http_form_post(url: str, data: dict[str, str], timeout: int = 20) -> dict[str, Any]:
    encoded = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Provider HTTP {exc.code}: {body}") from exc


def _http_json_get(url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> dict[str, Any]:
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Provider HTTP {exc.code}: {body}") from exc


def exchange_code_and_store_account(platform: str, code: str) -> dict[str, Any]:
    """Exchange OAuth authorization code for tokens and save account metadata in SQLite."""
    redirect_uri = get_redirect_uri(platform)
    now = datetime.now(timezone.utc)

    if platform == "youtube":
        tokens = _http_form_post(
            GOOGLE_TOKEN_URL,
            {
                "client_id": os.environ["YOUTUBE_CLIENT_ID"].strip(),
                "client_secret": os.environ["YOUTUBE_CLIENT_SECRET"].strip(),
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
            },
        )
        access_token = str(tokens.get("access_token") or "")
        if not access_token:
            raise RuntimeError("Google token response did not include an access token.")
        refresh_token = tokens.get("refresh_token")
        expires_in = int(tokens.get("expires_in") or 3600)
        expires_at = (now + timedelta(seconds=expires_in)).isoformat()

        channel_name = "YouTube Channel"
        channel_id = None
        try:
            info = _http_json_get(
                f"{YOUTUBE_API_BASE}/channels?part=snippet&mine=true",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            items = info.get("items") or []
            if items:
                channel_id = str(items[0].get("id") or "")
                channel_name = str(items[0].get("snippet", {}).get("title") or channel_name)
        except Exception:
            pass

        return database.upsert_oauth_account(
            platform="youtube",
            account_id=channel_id,
            account_name=channel_name,
            scopes=str(tokens.get("scope") or YOUTUBE_SCOPES),
            access_token=access_token,
            refresh_token=str(refresh_token) if refresh_token else None,
            token_expires_at=expires_at,
        )

    # Instagram Graph API token exchange + long-lived upgrade attempt
    short_tokens = _http_form_post(
        INSTAGRAM_TOKEN_URL,
        {
            "client_id": os.environ["INSTAGRAM_APP_ID"].strip(),
            "client_secret": os.environ["INSTAGRAM_APP_SECRET"].strip(),
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "code": code,
        },
    )
    access_token = str(short_tokens.get("access_token") or "")
    if not access_token:
        raise RuntimeError("Instagram token response did not include an access token.")
    user_id = str(short_tokens.get("user_id") or "") or None
    expires_at: str | None = (now + timedelta(hours=1)).isoformat()

    try:
        ll_params = urllib.parse.urlencode(
            {
                "grant_type": "ig_exchange_token",
                "client_secret": os.environ["INSTAGRAM_APP_SECRET"].strip(),
                "access_token": access_token,
            }
        )
        long_lived = _http_json_get(f"{INSTAGRAM_GRAPH_BASE}/access_token?{ll_params}")
        if long_lived.get("access_token"):
            access_token = str(long_lived["access_token"])
            expires_in = int(long_lived.get("expires_in") or 5184000)
            expires_at = (now + timedelta(seconds=expires_in)).isoformat()
    except Exception:
        pass

    username = "Instagram Account"
    try:
        me = _http_json_get(
            f"{INSTAGRAM_GRAPH_BASE}/me?fields=id,username&access_token={urllib.parse.quote(access_token)}"
        )
        user_id = str(me.get("id") or user_id or "") or None
        if me.get("username"):
            username = f"@{me['username']}"
    except Exception:
        pass

    return database.upsert_oauth_account(
        platform="instagram",
        account_id=user_id,
        account_name=username,
        scopes=INSTAGRAM_SCOPES,
        access_token=access_token,
        refresh_token=None,
        token_expires_at=expires_at,
    )


def _refresh_youtube_token_if_needed(account: dict[str, Any]) -> str:
    access_token = str(account.get("access_token") or "")
    expires_raw = account.get("token_expires_at")
    refresh_token = account.get("refresh_token")

    needs_refresh = False
    if expires_raw:
        try:
            exp = datetime.fromisoformat(str(expires_raw).replace("Z", "+00:00"))
            needs_refresh = exp <= datetime.now(timezone.utc) + timedelta(seconds=90)
        except ValueError:
            needs_refresh = False

    if not needs_refresh:
        return access_token
    if not refresh_token or not is_platform_configured("youtube"):
        return access_token

    refreshed = _http_form_post(
        GOOGLE_TOKEN_URL,
        {
            "client_id": os.environ["YOUTUBE_CLIENT_ID"].strip(),
            "client_secret": os.environ["YOUTUBE_CLIENT_SECRET"].strip(),
            "refresh_token": str(refresh_token),
            "grant_type": "refresh_token",
        },
    )
    new_token = str(refreshed.get("access_token") or "")
    if not new_token:
        raise RuntimeError("Failed to refresh Google OAuth access token.")
    expires_in = int(refreshed.get("expires_in") or 3600)
    new_expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
    database.upsert_oauth_account(
        platform="youtube",
        account_id=account.get("account_id"),
        account_name=account.get("account_name"),
        scopes=account.get("scopes") or YOUTUBE_SCOPES,
        access_token=new_token,
        refresh_token=str(refresh_token),
        token_expires_at=new_expires_at,
    )
    return new_token


def build_shorts_metadata(clip: dict[str, Any]) -> dict[str, Any]:
    tags = [str(t).lstrip("#").strip() for t in (clip.get("hashtags") or []) if str(t).strip()]
    title = str(clip.get("title") or "ClipAgent Short").strip()[:92]
    if "#shorts" not in title.lower() and len(title) <= 92:
        title = f"{title} #Shorts"[:100]
    desc_parts = [str(clip.get("description") or "").strip()]
    if clip.get("hashtags"):
        desc_parts.append(" ".join(clip["hashtags"]))
    description = "\n\n".join(p for p in desc_parts if p)[:4900]
    return {
        "title": title,
        "description": description,
        "tags": tags[:15],
    }


def upload_youtube_short(
    *,
    video_path: Path,
    clip: dict[str, Any],
    account: dict[str, Any],
    privacy_status: str = "private",
) -> str:
    """Upload a rendered 9:16 MP4 to YouTube Shorts via the official resumable API."""
    if not video_path.is_file():
        raise FileNotFoundError(f"Rendered clip file not found: {video_path.name}")
    access_token = _refresh_youtube_token_if_needed(account)
    meta = build_shorts_metadata(clip)
    file_size = video_path.stat().st_size

    safe_privacy = privacy_status if privacy_status in {"private", "unlisted", "public"} else "private"
    payload = json.dumps(
        {
            "snippet": {
                "title": meta["title"],
                "description": meta["description"],
                "tags": meta["tags"],
                "categoryId": "22",
            },
            "status": {
                "privacyStatus": safe_privacy,
                "selfDeclaredMadeForKids": False,
            },
        }
    ).encode("utf-8")

    init_req = urllib.request.Request(
        f"{YOUTUBE_UPLOAD_URL}?uploadType=resumable&part=snippet,status",
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "video/mp4",
            "X-Upload-Content-Length": str(file_size),
        },
    )
    try:
        with urllib.request.urlopen(init_req, timeout=30) as init_resp:
            upload_url = init_resp.headers.get("Location")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"YouTube upload init failed (HTTP {exc.code}): {body}") from exc

    if not upload_url or not upload_url.startswith("https://"):
        raise RuntimeError("YouTube resumable upload URL was missing or invalid.")

    try:
        with video_path.open("rb") as video_stream:
            put_req = urllib.request.Request(
                upload_url,
                data=video_stream,
                method="PUT",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "video/mp4",
                    "Content-Length": str(file_size),
                },
            )
            with urllib.request.urlopen(put_req, timeout=300) as put_resp:
                result = json.loads(put_resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"YouTube video upload failed (HTTP {exc.code}): {body}") from exc

    video_id = str(result.get("id") or "")
    if not video_id:
        raise RuntimeError("YouTube upload finished without returning a video ID.")
    return video_id


def publish_instagram_reel(
    *,
    clip: dict[str, Any],
    account: dict[str, Any],
    public_video_url: str,
) -> str:
    """Create and publish an Instagram Reel via the official Instagram Graph API."""
    if not public_video_url.startswith("https://"):
        raise RuntimeError(
            "Instagram Graph API requires a publicly reachable HTTPS video_url. "
            "Configure PUBLIC_MEDIA_BASE_URL (or upload via your public host) to publish Reels."
        )
    ig_user_id = str(account.get("account_id") or "")
    access_token = str(account.get("access_token") or "")
    if not ig_user_id or not access_token:
        raise RuntimeError("Instagram account credentials are incomplete. Reconnect your account.")

    caption = build_shorts_metadata(clip)["description"][:2100]
    container = _http_form_post(
        f"{INSTAGRAM_GRAPH_BASE}/{urllib.parse.quote(ig_user_id)}/media",
        {
            "media_type": "REELS",
            "video_url": public_video_url,
            "caption": caption,
            "share_to_feed": "true",
            "access_token": access_token,
        },
    )
    creation_id = str(container.get("id") or "")
    if not creation_id:
        raise RuntimeError("Instagram did not return a media container ID.")

    published = _http_form_post(
        f"{INSTAGRAM_GRAPH_BASE}/{urllib.parse.quote(ig_user_id)}/media_publish",
        {
            "creation_id": creation_id,
            "access_token": access_token,
        },
    )
    media_id = str(published.get("id") or "")
    if not media_id:
        raise RuntimeError("Instagram Reel publish did not return a media ID.")
    return media_id


def enforce_publish_authorization(
    *,
    schedule: dict[str, Any],
    app_settings: dict[str, Any],
    has_prior_published: bool,
) -> None:
    """Enforce ClipAgent AI's explicit authorization gate before any upload."""
    mode = str(app_settings.get("publishing_mode", "review"))
    require_first = bool(app_settings.get("require_first_upload_approval", True))
    approved = bool(schedule.get("approved_by_user", False))

    if mode == "review" and not approved:
        raise PermissionError(
            "Review mode is enabled. Approve this scheduled upload explicitly before publishing."
        )
    if require_first and not has_prior_published and not approved:
        raise PermissionError(
            "First-upload approval is required. Explicitly approve this clip before your first upload."
        )


def propose_schedule_slots(
    *,
    clips: list[dict[str, Any]],
    platforms: list[str],
    existing_schedules: list[dict[str, Any]],
    start_from: datetime | None = None,
) -> list[dict[str, Any]]:
    """Build staggered daily posting proposals for clips that aren't already scheduled."""
    base = (start_from or datetime.now(timezone.utc)).replace(minute=0, second=0, microsecond=0)
    # Default peak hours UTC (13:30 UTC ~ 19:00 IST, 04:30 UTC ~ 10:00 IST)
    slot_hours = [13, 16, 11]
    already = {(s["clip_id"], s["platform"]) for s in existing_schedules if s.get("status") != "cancelled"}
    valid_platforms = [p for p in platforms if p in {"youtube_shorts", "instagram_reels"}]
    if not valid_platforms:
        valid_platforms = ["youtube_shorts"]

    proposals: list[dict[str, Any]] = []
    day_offset = 1
    slot_idx = 0
    for clip in clips:
        for platform in valid_platforms:
            if (clip["id"], platform) in already:
                continue
            hour = slot_hours[slot_idx % len(slot_hours)]
            slot_dt = (base + timedelta(days=day_offset)).replace(hour=hour, minute=30, second=0, microsecond=0)
            proposals.append(
                {
                    "clip_id": clip["id"],
                    "platform": platform,
                    "scheduled_for": slot_dt.isoformat(),
                }
            )
            slot_idx += 1
            if slot_idx % len(valid_platforms) == 0:
                day_offset += 1
    return proposals
