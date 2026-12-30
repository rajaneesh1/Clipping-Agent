"""SQLite database layer for ClipAgent AI.

Uses WAL mode, foreign keys, thread-safe per-call connections, and
100% parameterized SQL queries.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .config import settings


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS videos (
    id TEXT PRIMARY KEY,
    source_type TEXT NOT NULL CHECK(source_type IN ('youtube', 'local')),
    source_url TEXT,
    youtube_id TEXT,
    title TEXT NOT NULL,
    channel_name TEXT,
    description TEXT,
    original_filename TEXT,
    file_path TEXT,
    thumbnail_path TEXT,
    duration_seconds REAL,
    file_size_bytes INTEGER,
    width INTEGER,
    height INTEGER,
    fps REAL,
    video_codec TEXT,
    audio_codec TEXT,
    bitrate INTEGER,
    has_audio INTEGER NOT NULL DEFAULT 0,
    chunk_minutes INTEGER NOT NULL DEFAULT 15,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    chunks_manifest_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK(status IN ('queued', 'processing', 'ready', 'failed', 'cancelled')),
    error_message TEXT,
    target_clip_duration INTEGER NOT NULL DEFAULT 30,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    video_id TEXT NOT NULL,
    clip_id TEXT,
    job_type TEXT NOT NULL CHECK(job_type IN ('ingest_youtube', 'ingest_local', 'analyze_highlights', 'render_clip', 'publish_clip')),
    stage TEXT NOT NULL DEFAULT 'Queued',
    progress_percent REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK(status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    chunks_completed INTEGER NOT NULL DEFAULT 0,
    chunks_total INTEGER NOT NULL DEFAULT 0,
    detail_message TEXT,
    error_message TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    attempt_count INTEGER NOT NULL DEFAULT 1,
    started_at TEXT,
    completed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (video_id) REFERENCES videos(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS clips (
    id TEXT PRIMARY KEY,
    video_id TEXT NOT NULL,
    title TEXT NOT NULL,
    hook_text TEXT,
    hook_options_json TEXT NOT NULL DEFAULT '[]',
    description TEXT,
    hashtags_json TEXT NOT NULL DEFAULT '[]',
    start_seconds REAL NOT NULL,
    end_seconds REAL NOT NULL,
    duration_seconds REAL NOT NULL,
    engagement_score REAL,
    reason TEXT,
    score_breakdown_json TEXT NOT NULL DEFAULT '{}',
    transcript_excerpt TEXT,
    transcript_words_json TEXT NOT NULL DEFAULT '[]',
    analysis_engine TEXT,
    content_style TEXT,
    language_mode TEXT,
    file_path TEXT,
    thumbnail_path TEXT,
    subtitle_path TEXT,
    render_layout TEXT DEFAULT 'smart_crop',
    crop_x REAL,
    tracking_mode TEXT,
    sound_effects_json TEXT NOT NULL DEFAULT '[]',
    encoder_used TEXT,
    resolution TEXT,
    file_size_bytes INTEGER,
    rendered_at TEXT,
    render_error TEXT,
    quality_report_json TEXT NOT NULL DEFAULT '{}',
    needs_manual_review INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK(status IN ('draft', 'rendering', 'ready', 'approved', 'scheduled', 'published', 'failed')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (video_id) REFERENCES videos(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS publish_schedules (
    id TEXT PRIMARY KEY,
    clip_id TEXT NOT NULL,
    platform TEXT NOT NULL CHECK(platform IN ('youtube_shorts', 'instagram_reels')),
    scheduled_for TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'awaiting_approval'
        CHECK(status IN ('awaiting_approval', 'approved', 'uploading', 'published', 'failed', 'cancelled')),
    approved_by_user INTEGER NOT NULL DEFAULT 0,
    remote_post_id TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (clip_id) REFERENCES clips(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS error_logs (
    id TEXT PRIMARY KEY,
    job_id TEXT,
    video_id TEXT,
    stage TEXT NOT NULL,
    error_code TEXT,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_accounts (
    platform TEXT PRIMARY KEY CHECK(platform IN ('youtube', 'instagram')),
    account_id TEXT,
    account_name TEXT,
    scopes TEXT,
    access_token TEXT NOT NULL,
    refresh_token TEXT,
    token_expires_at TEXT,
    connected_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sound_effects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    file_path TEXT NOT NULL,
    duration_seconds REAL,
    file_size_bytes INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_video_id ON jobs(video_id);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status);
CREATE INDEX IF NOT EXISTS idx_clips_video_id ON clips(video_id);
CREATE INDEX IF NOT EXISTS idx_publish_scheduled_for ON publish_schedules(scheduled_for);
"""

DEFAULT_SETTINGS: dict[str, Any] = {
    "chunk_minutes": 15,
    "hardware_mode": "nvidia_cuda",  # auto | cpu | nvidia_cuda (Acer Nitro V15 GPU speed default)
    "default_clip_duration": 30,  # 15 | 30 | 45 | 60
    "max_clips_per_video": 15,  # 5..20
    "content_style": "talking_head",  # talking_head | gaming | livestream | balanced
    "ollama_base_url": "http://127.0.0.1:11434",
    "ollama_model": "llama3.2:3b",  # lightweight 4 GB VRAM default
    "whisper_model": "small",
    "whisper_compute_type": "int8_float16",  # int8_float16 | float16 | int8
    "whisper_language": "en",  # en (auto-translate to English) | hinglish | hi | auto
    "publishing_mode": "review",  # review | automatic
    "require_first_upload_approval": True,
    "auto_subtitles": True,
    "auto_zoom_effects": True,
    "render_layout": "smart_crop",  # smart_crop | blur_fit
    "ffmpeg_threads": 0,
}


def get_db_path() -> Path:
    settings.ensure_directories()
    return settings.db_path


@contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(get_db_path()), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Initialize database schema, run safe Phase 3 migrations, and seed defaults."""
    with get_connection() as conn:
        conn.executescript(SCHEMA_SQL)
        # Safe additive migration for existing SQLite databases created before Phases 3 & 4
        existing_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(clips)").fetchall()
        }
        migrations = [
            ("hook_options_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("reason", "TEXT"),
            ("score_breakdown_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("transcript_excerpt", "TEXT"),
            ("transcript_words_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("analysis_engine", "TEXT"),
            ("content_style", "TEXT"),
            ("language_mode", "TEXT"),
            ("subtitle_path", "TEXT"),
            ("render_layout", "TEXT DEFAULT 'smart_crop'"),
            ("crop_x", "REAL"),
            ("tracking_mode", "TEXT"),
            ("sound_effects_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("encoder_used", "TEXT"),
            ("resolution", "TEXT"),
            ("file_size_bytes", "INTEGER"),
            ("rendered_at", "TEXT"),
            ("render_error", "TEXT"),
            ("quality_report_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("needs_manual_review", "INTEGER NOT NULL DEFAULT 0"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE clips ADD COLUMN {col_name} {col_def}")

        job_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
        }
        if "clip_id" not in job_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN clip_id TEXT")
        if "metadata_json" not in job_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}'")

        now = utc_now_iso()
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(value), now),
            )


def _row_to_video(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    try:
        item["chunks_manifest"] = json.loads(item.pop("chunks_manifest_json", "[]") or "[]")
    except json.JSONDecodeError:
        item["chunks_manifest"] = []
    item["has_audio"] = bool(item.get("has_audio"))
    item["has_thumbnail"] = bool(item.get("thumbnail_path") and Path(item["thumbnail_path"]).exists())
    item["has_file"] = bool(item.get("file_path") and Path(item["file_path"]).exists())
    return item


def get_all_settings() -> dict[str, Any]:
    result = dict(DEFAULT_SETTINGS)
    with get_connection() as conn:
        rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value_json"])
            except json.JSONDecodeError:
                pass
    return result


def update_settings(updates: dict[str, Any]) -> dict[str, Any]:
    now = utc_now_iso()
    allowed_keys = set(DEFAULT_SETTINGS.keys())
    with get_connection() as conn:
        for key, value in updates.items():
            if key in allowed_keys:
                conn.execute(
                    """
                    INSERT INTO settings (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                    """,
                    (key, json.dumps(value), now),
                )
    return get_all_settings()


def create_video(
    *,
    source_type: str,
    title: str,
    source_url: str | None = None,
    youtube_id: str | None = None,
    channel_name: str | None = None,
    description: str | None = None,
    original_filename: str | None = None,
    file_path: str | None = None,
    duration_seconds: float | None = None,
    file_size_bytes: int | None = None,
    chunk_minutes: int = 15,
    target_clip_duration: int = 30,
    video_id: str | None = None,
) -> dict[str, Any]:
    vid = video_id or f"vid_{uuid.uuid4().hex[:12]}"
    now = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO videos (
                id, source_type, source_url, youtube_id, title, channel_name, description,
                original_filename, file_path, duration_seconds, file_size_bytes,
                chunk_minutes, target_clip_duration, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
            """,
            (
                vid,
                source_type,
                source_url,
                youtube_id,
                title,
                channel_name,
                description,
                original_filename,
                file_path,
                duration_seconds,
                file_size_bytes,
                chunk_minutes,
                target_clip_duration,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM videos WHERE id = ?", (vid,)).fetchone()
    return _row_to_video(row)  # type: ignore[return-value]


def get_video(video_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
    return _row_to_video(row)


def list_videos(search: str = "", status: str = "") -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if status and status in {"queued", "processing", "ready", "failed", "cancelled"}:
        clauses.append("status = ?")
        params.append(status)
    if search.strip():
        like = f"%{search.strip()}%"
        clauses.append("(title LIKE ? OR COALESCE(channel_name, '') LIKE ? OR COALESCE(original_filename, '') LIKE ?)")
        params.extend([like, like, like])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM videos {where} ORDER BY created_at DESC",
            tuple(params),
        ).fetchall()
    return [v for r in rows if (v := _row_to_video(r)) is not None]


ALLOWED_VIDEO_COLUMNS = frozenset(
    {
        "title",
        "channel_name",
        "description",
        "file_path",
        "thumbnail_path",
        "duration_seconds",
        "file_size_bytes",
        "width",
        "height",
        "fps",
        "video_codec",
        "audio_codec",
        "bitrate",
        "has_audio",
        "chunk_minutes",
        "chunk_count",
        "chunks_manifest_json",
        "status",
        "error_message",
        "target_clip_duration",
    }
)


def update_video(video_id: str, **fields: Any) -> dict[str, Any] | None:
    assignments: list[str] = []
    params: list[Any] = []
    if "chunks_manifest" in fields:
        fields["chunks_manifest_json"] = json.dumps(fields.pop("chunks_manifest"))
    if "has_audio" in fields:
        fields["has_audio"] = 1 if fields["has_audio"] else 0

    for col, val in fields.items():
        if col in ALLOWED_VIDEO_COLUMNS:
            assignments.append(f"{col} = ?")
            params.append(val)

    if not assignments:
        return get_video(video_id)

    assignments.append("updated_at = ?")
    params.append(utc_now_iso())
    params.append(video_id)

    with get_connection() as conn:
        conn.execute(
            f"UPDATE videos SET {', '.join(assignments)} WHERE id = ?",
            tuple(params),
        )
        row = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
    return _row_to_video(row)


def delete_video(video_id: str) -> bool:
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM videos WHERE id = ?", (video_id,))
        return cur.rowcount > 0


def create_job(
    video_id: str,
    job_type: str,
    stage: str = "Queued",
    *,
    clip_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    jid = f"job_{uuid.uuid4().hex[:12]}"
    now = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO jobs (
                id, video_id, clip_id, job_type, stage, progress_percent, status,
                chunks_completed, chunks_total, metadata_json, attempt_count, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 0, 'queued', 0, 0, ?, 1, ?, ?)
            """,
            (jid, video_id, clip_id, job_type, stage, json.dumps(metadata or {}), now, now),
        )
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (jid,)).fetchone()
    return _row_to_job(row)  # type: ignore[return-value]


def _row_to_job(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    try:
        item["metadata"] = json.loads(item.pop("metadata_json", "{}") or "{}")
    except json.JSONDecodeError:
        item["metadata"] = {}
    return item


def get_job(job_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT j.*, v.title AS video_title, v.source_type AS video_source_type
            FROM jobs j
            LEFT JOIN videos v ON v.id = j.video_id
            WHERE j.id = ?
            """,
            (job_id,),
        ).fetchone()
    return _row_to_job(row)


def list_jobs(status: str = "", limit: int = 100) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if status and status in {"queued", "running", "completed", "failed", "cancelled"}:
        clauses.append("j.status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(limit, 500)))
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT j.*, v.title AS video_title, v.source_type AS video_source_type,
                   v.duration_seconds AS video_duration_seconds
            FROM jobs j
            LEFT JOIN videos v ON v.id = j.video_id
            {where}
            ORDER BY j.created_at DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
    return [j for r in rows if (j := _row_to_job(r)) is not None]


ALLOWED_JOB_COLUMNS = frozenset(
    {
        "stage",
        "progress_percent",
        "status",
        "chunks_completed",
        "chunks_total",
        "detail_message",
        "error_message",
        "attempt_count",
        "started_at",
        "completed_at",
    }
)


def update_job(job_id: str, **fields: Any) -> dict[str, Any] | None:
    assignments: list[str] = []
    params: list[Any] = []
    for col, val in fields.items():
        if col in ALLOWED_JOB_COLUMNS:
            assignments.append(f"{col} = ?")
            params.append(val)
    if not assignments:
        return get_job(job_id)
    assignments.append("updated_at = ?")
    params.append(utc_now_iso())
    params.append(job_id)
    with get_connection() as conn:
        conn.execute(
            f"UPDATE jobs SET {', '.join(assignments)} WHERE id = ?",
            tuple(params),
        )
    return get_job(job_id)


def delete_job(job_id: str) -> bool:
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        return cur.rowcount > 0


def clear_finished_jobs() -> int:
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM jobs WHERE status IN ('completed', 'failed', 'cancelled')")
        return cur.rowcount


def log_error(stage: str, message: str, job_id: str | None = None, video_id: str | None = None, error_code: str | None = None) -> None:
    eid = f"err_{uuid.uuid4().hex[:10]}"
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO error_logs (id, job_id, video_id, stage, error_code, message, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (eid, job_id, video_id, stage, error_code, message, utc_now_iso()),
        )


def _row_to_clip(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    try:
        item["hashtags"] = json.loads(item.pop("hashtags_json", "[]") or "[]")
    except json.JSONDecodeError:
        item["hashtags"] = []
    try:
        item["score_breakdown"] = json.loads(item.pop("score_breakdown_json", "{}") or "{}")
    except json.JSONDecodeError:
        item["score_breakdown"] = {}
    try:
        raw_words = json.loads(item.pop("transcript_words_json", "[]") or "[]")
        item["transcript_words"] = raw_words if isinstance(raw_words, list) else []
    except json.JSONDecodeError:
        item["transcript_words"] = []
    try:
        raw_hooks = json.loads(item.pop("hook_options_json", "[]") or "[]")
        item["hook_options"] = [str(h) for h in raw_hooks if str(h).strip()][:3] if isinstance(raw_hooks, list) else []
    except json.JSONDecodeError:
        item["hook_options"] = []
    try:
        raw_sfx = json.loads(item.pop("sound_effects_json", "[]") or "[]")
        item["sound_effects"] = raw_sfx if isinstance(raw_sfx, list) else []
    except json.JSONDecodeError:
        item["sound_effects"] = []
    try:
        raw_qr = json.loads(item.pop("quality_report_json", "{}") or "{}")
        item["quality_report"] = raw_qr if isinstance(raw_qr, dict) and raw_qr.get("checks") else None
    except json.JSONDecodeError:
        item["quality_report"] = None
    item["needs_manual_review"] = bool(item.get("needs_manual_review", 0))
    item["has_file"] = bool(item.get("file_path") and Path(item["file_path"]).exists())
    item["has_thumbnail"] = bool(item.get("thumbnail_path") and Path(item["thumbnail_path"]).exists())
    item["has_subtitles"] = bool(item.get("subtitle_path") and Path(item["subtitle_path"]).exists())
    return item


def list_clips(
    video_id: str = "",
    duration: int | None = None,
    min_score: float = 0.0,
    search: str = "",
    sort_by: str = "timeline",
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if video_id:
        clauses.append("c.video_id = ?")
        params.append(video_id)
    if duration is not None and duration in {15, 30, 45, 60}:
        clauses.append("ABS(c.duration_seconds - ?) <= 2.0")
        params.append(float(duration))
    if min_score > 0:
        clauses.append("COALESCE(c.engagement_score, 0) >= ?")
        params.append(float(min_score))
    if search.strip():
        like = f"%{search.strip()}%"
        clauses.append(
            "(c.title LIKE ? OR COALESCE(c.hook_text, '') LIKE ? OR COALESCE(c.description, '') LIKE ? OR COALESCE(c.hashtags_json, '') LIKE ?)"
        )
        params.extend([like, like, like, like])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order = (
        "COALESCE(c.engagement_score, 0) DESC, c.start_seconds ASC"
        if sort_by == "score"
        else "c.start_seconds ASC, COALESCE(c.engagement_score, 0) DESC"
    )
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT c.*, v.title AS video_title, v.has_audio AS video_has_audio
            FROM clips c
            LEFT JOIN videos v ON v.id = c.video_id
            {where}
            ORDER BY {order}
            """,
            tuple(params),
        ).fetchall()
    return [c for r in rows if (c := _row_to_clip(r)) is not None]


def get_clip(clip_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT c.*, v.title AS video_title
            FROM clips c
            LEFT JOIN videos v ON v.id = c.video_id
            WHERE c.id = ?
            """,
            (clip_id,),
        ).fetchone()
    return _row_to_clip(row)


def replace_video_clips(
    video_id: str,
    candidates: list[dict[str, Any]],
    *,
    analysis_engine: str,
    content_style: str,
    language_mode: str,
) -> list[dict[str, Any]]:
    """Atomically replace draft clips for a video with newly ranked Phase 3 clips."""
    now = utc_now_iso()
    with get_connection() as conn:
        conn.execute("DELETE FROM clips WHERE video_id = ? AND status = 'draft'", (video_id,))
        for cand in candidates:
            cid = f"clip_{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO clips (
                    id, video_id, title, hook_text, hook_options_json, description, hashtags_json,
                    start_seconds, end_seconds, duration_seconds, engagement_score,
                    reason, score_breakdown_json, transcript_excerpt, transcript_words_json,
                    analysis_engine, content_style, language_mode, status,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?)
                """,
                (
                    cid,
                    video_id,
                    str(cand.get("title") or "Highlight Clip")[:180],
                    cand.get("hook_text"),
                    json.dumps(cand.get("hook_options") or []),
                    cand.get("description"),
                    json.dumps(cand.get("hashtags") or []),
                    float(cand["start_seconds"]),
                    float(cand["end_seconds"]),
                    float(cand["duration_seconds"]),
                    float(cand.get("engagement_score") or 0.0),
                    cand.get("reason"),
                    json.dumps(cand.get("score_breakdown") or {}),
                    cand.get("transcript_excerpt") or "",
                    json.dumps(cand.get("transcript_words") or []),
                    analysis_engine,
                    content_style,
                    language_mode,
                    now,
                    now,
                ),
            )
    return list_clips(video_id=video_id)


ALLOWED_CLIP_COLUMNS = frozenset(
    {
        "title",
        "hook_text",
        "hook_options_json",
        "description",
        "hashtags_json",
        "transcript_excerpt",
        "transcript_words_json",
        "status",
        "file_path",
        "thumbnail_path",
        "subtitle_path",
        "render_layout",
        "crop_x",
        "tracking_mode",
        "sound_effects_json",
        "encoder_used",
        "resolution",
        "file_size_bytes",
        "rendered_at",
        "render_error",
        "quality_report_json",
        "needs_manual_review",
    }
)


def update_clip(clip_id: str, **fields: Any) -> dict[str, Any] | None:
    if "hashtags" in fields:
        fields["hashtags_json"] = json.dumps(fields.pop("hashtags"))
    if "hook_options" in fields:
        fields["hook_options_json"] = json.dumps(fields.pop("hook_options"))
    if "transcript_words" in fields:
        fields["transcript_words_json"] = json.dumps(fields.pop("transcript_words"))
    if "sound_effects" in fields:
        fields["sound_effects_json"] = json.dumps(fields.pop("sound_effects"))
    if "quality_report" in fields:
        qr = fields.pop("quality_report")
        fields["quality_report_json"] = json.dumps(qr if isinstance(qr, dict) else {})
    if "needs_manual_review" in fields:
        fields["needs_manual_review"] = 1 if fields["needs_manual_review"] else 0
    assignments: list[str] = []
    params: list[Any] = []
    for col, val in fields.items():
        if col in ALLOWED_CLIP_COLUMNS:
            assignments.append(f"{col} = ?")
            params.append(val)
    if not assignments:
        return get_clip(clip_id)
    assignments.append("updated_at = ?")
    params.append(utc_now_iso())
    params.append(clip_id)
    with get_connection() as conn:
        conn.execute(
            f"UPDATE clips SET {', '.join(assignments)} WHERE id = ?",
            tuple(params),
        )
    return get_clip(clip_id)


def delete_clip(clip_id: str) -> bool:
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM clips WHERE id = ?", (clip_id,))
        return cur.rowcount > 0


def delete_clips_bulk(video_id: str = "") -> int:
    with get_connection() as conn:
        if video_id:
            cur = conn.execute("DELETE FROM clips WHERE video_id = ?", (video_id,))
        else:
            cur = conn.execute("DELETE FROM clips")
        return cur.rowcount


def upsert_oauth_account(
    *,
    platform: str,
    account_id: str | None,
    account_name: str | None,
    scopes: str | None,
    access_token: str,
    refresh_token: str | None,
    token_expires_at: str | None,
) -> dict[str, Any]:
    now = utc_now_iso()
    with get_connection() as conn:
        existing = conn.execute(
            "SELECT refresh_token, connected_at FROM oauth_accounts WHERE platform = ?",
            (platform,),
        ).fetchone()
        final_refresh = refresh_token if refresh_token else (existing["refresh_token"] if existing else None)
        connected_at = existing["connected_at"] if existing else now
        conn.execute(
            """
            INSERT INTO oauth_accounts (
                platform, account_id, account_name, scopes,
                access_token, refresh_token, token_expires_at,
                connected_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(platform) DO UPDATE SET
                account_id = excluded.account_id,
                account_name = excluded.account_name,
                scopes = excluded.scopes,
                access_token = excluded.access_token,
                refresh_token = excluded.refresh_token,
                token_expires_at = excluded.token_expires_at,
                updated_at = excluded.updated_at
            """,
            (platform, account_id, account_name, scopes, access_token, final_refresh, token_expires_at, connected_at, now),
        )
    return {
        "platform": platform,
        "account_id": account_id,
        "account_name": account_name,
        "scopes": scopes,
        "token_expires_at": token_expires_at,
        "connected_at": connected_at,
        "updated_at": now,
    }


def get_oauth_account(platform: str) -> dict[str, Any] | None:
    """Internal helper — includes tokens for server-side API uploads only."""
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM oauth_accounts WHERE platform = ?", (platform,)).fetchone()
    return dict(row) if row else None


def list_public_oauth_accounts() -> dict[str, dict[str, Any]]:
    """Return safe account metadata with all tokens completely stripped."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT platform, account_id, account_name, scopes, token_expires_at, connected_at, updated_at
            FROM oauth_accounts
            """
        ).fetchall()
    return {str(r["platform"]): dict(r) for r in rows}


def delete_oauth_account(platform: str) -> bool:
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM oauth_accounts WHERE platform = ?", (platform,))
        return cur.rowcount > 0


def _row_to_schedule(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    d["approved_by_user"] = bool(d.get("approved_by_user", 0))
    d["clip_has_file"] = bool(d.get("clip_file_path") and Path(str(d["clip_file_path"])).is_file())
    d.pop("clip_file_path", None)
    return d


def list_publish_schedules() -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT p.*, c.title AS clip_title, c.resolution AS clip_resolution, c.file_path AS clip_file_path
            FROM publish_schedules p
            LEFT JOIN clips c ON c.id = p.clip_id
            ORDER BY p.scheduled_for ASC
            """
        ).fetchall()
    return [item for r in rows if (item := _row_to_schedule(r)) is not None]


def get_publish_schedule(schedule_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT p.*, c.title AS clip_title, c.resolution AS clip_resolution, c.file_path AS clip_file_path
            FROM publish_schedules p
            LEFT JOIN clips c ON c.id = p.clip_id
            WHERE p.id = ?
            """,
            (schedule_id,),
        ).fetchone()
    return _row_to_schedule(row)


def create_publish_schedule(
    *,
    clip_id: str,
    platform: str,
    scheduled_for: str,
    approved_by_user: bool = False,
) -> dict[str, Any]:
    now = utc_now_iso()
    schedule_id = f"sched_{uuid.uuid4().hex[:12]}"
    status = "approved" if approved_by_user else "awaiting_approval"
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO publish_schedules (
                id, clip_id, platform, scheduled_for, status,
                approved_by_user, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (schedule_id, clip_id, platform, scheduled_for, status, int(approved_by_user), now, now),
        )
    created = get_publish_schedule(schedule_id)
    assert created is not None
    return created


ALLOWED_SCHEDULE_COLUMNS = frozenset(
    {"scheduled_for", "status", "approved_by_user", "remote_post_id", "error_message"}
)


def update_publish_schedule(schedule_id: str, **fields: Any) -> dict[str, Any] | None:
    if "approved_by_user" in fields:
        fields["approved_by_user"] = int(bool(fields["approved_by_user"]))
    assignments: list[str] = []
    params: list[Any] = []
    for col, val in fields.items():
        if col in ALLOWED_SCHEDULE_COLUMNS:
            assignments.append(f"{col} = ?")
            params.append(val)
    if not assignments:
        return get_publish_schedule(schedule_id)
    assignments.append("updated_at = ?")
    params.append(utc_now_iso())
    params.append(schedule_id)
    with get_connection() as conn:
        conn.execute(
            f"UPDATE publish_schedules SET {', '.join(assignments)} WHERE id = ?",
            tuple(params),
        )
    return get_publish_schedule(schedule_id)


def delete_publish_schedule(schedule_id: str) -> bool:
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM publish_schedules WHERE id = ?", (schedule_id,))
        return cur.rowcount > 0


def has_prior_published_upload() -> bool:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM publish_schedules WHERE status = 'published' LIMIT 1"
        ).fetchone()
    return row is not None


def recover_interrupted_jobs() -> dict[str, int]:
    """Reset orphaned running/queued jobs left behind by an unclean server restart."""
    now = utc_now_iso()
    with get_connection() as conn:
        job_cur = conn.execute(
            """
            UPDATE jobs
            SET status = 'failed',
                stage = 'Interrupted',
                error_message = 'Server restarted while job was in progress. Click Retry to resume.',
                completed_at = ?,
                updated_at = ?
            WHERE status IN ('running', 'queued')
            """,
            (now, now),
        )
        clip_cur = conn.execute(
            """
            UPDATE clips
            SET status = 'failed',
                render_error = 'Render interrupted by server restart. Re-render to export.',
                updated_at = ?
            WHERE status = 'rendering'
            """,
            (now,),
        )
    return {"recovered_jobs": job_cur.rowcount, "recovered_clips": clip_cur.rowcount}


def create_sfx_asset(
    *,
    asset_id: str,
    name: str,
    original_filename: str,
    file_path: str,
    duration_seconds: float | None,
    file_size_bytes: int,
) -> dict[str, Any]:
    now = utc_now_iso()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO sound_effects (
                id, name, original_filename, file_path, duration_seconds, file_size_bytes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (asset_id, name[:120], original_filename[:180], file_path, duration_seconds, int(file_size_bytes), now),
        )
        row = conn.execute("SELECT * FROM sound_effects WHERE id = ?", (asset_id,)).fetchone()
    return dict(row) if row else {}


def list_sfx_assets() -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM sound_effects ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


def get_sfx_asset(asset_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM sound_effects WHERE id = ?", (asset_id,)).fetchone()
    return dict(row) if row else None


def delete_sfx_asset(asset_id: str) -> bool:
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM sound_effects WHERE id = ?", (asset_id,))
        return cur.rowcount > 0


def mark_all_audio_chunks_cleaned() -> int:
    """Update videos' chunk manifests after temp WAV cleanup without deleting metadata."""
    now = utc_now_iso()
    updated_count = 0
    with get_connection() as conn:
        rows = conn.execute("SELECT id, chunks_manifest_json FROM videos").fetchall()
        for row in rows:
            try:
                manifest = json.loads(row["chunks_manifest_json"] or "[]")
            except Exception:
                continue
            changed = False
            for chunk in manifest:
                if chunk.get("audio_ready") or chunk.get("audio_path"):
                    chunk["audio_ready"] = False
                    chunk["audio_path"] = None
                    chunk["status"] = "cleaned"
                    changed = True
            if changed:
                conn.execute(
                    "UPDATE videos SET chunks_manifest_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(manifest), now, row["id"]),
                )
                updated_count += 1
    return updated_count

