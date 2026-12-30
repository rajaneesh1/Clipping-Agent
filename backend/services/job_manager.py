"""Background job runner with SQLite persistence, retry, cancellation, and SSE updates."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from pathlib import Path
from typing import Any, AsyncIterator

from ..config import settings
from ..database import (
    get_all_settings,
    get_clip,
    get_job,
    get_sfx_asset,
    get_video,
    log_error,
    replace_video_clips,
    update_clip,
    update_job,
    update_video,
    utc_now_iso,
)
from ..validators import resolve_confined_path
from .ffprobe_service import extract_audio_chunks, extract_thumbnail, probe_video
from .highlight_pipeline import run_highlight_detection
from .render_service import render_clip_to_vertical_mp4
from .storage_service import ensure_disk_space
from .ytdlp_service import download_youtube_video, inspect_youtube_video


class JobManager:
    """Thread-based background queue tuned for low overhead on Windows laptops."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel_flags: dict[str, threading.Event] = {}
        self._active_threads: dict[str, threading.Thread] = {}

    def _is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            ev = self._cancel_flags.get(job_id)
            return bool(ev and ev.is_set())

    def cancel_job(self, job_id: str) -> bool:
        with self._lock:
            ev = self._cancel_flags.get(job_id)
            if ev:
                ev.set()
        job = get_job(job_id)
        if not job:
            return False
        if job["status"] in {"queued", "running"}:
            update_job(
                job_id,
                status="cancelled",
                stage="Cancelled",
                detail_message="Cancelled by user.",
                completed_at=utc_now_iso(),
            )
            update_video(job["video_id"], status="cancelled")
            return True
        return False

    def enqueue(self, job_id: str) -> None:
        ev = threading.Event()
        with self._lock:
            self._cancel_flags[job_id] = ev
        thread = threading.Thread(target=self._run_job, args=(job_id,), daemon=True)
        with self._lock:
            self._active_threads[job_id] = thread
        thread.start()

    def retry_job(self, job_id: str) -> dict[str, Any] | None:
        job = get_job(job_id)
        if not job or job["status"] not in {"failed", "cancelled"}:
            return None
        updated = update_job(
            job_id,
            status="queued",
            stage="Retrying",
            progress_percent=0,
            error_message=None,
            detail_message="Re-queued for processing.",
            chunks_completed=0,
            attempt_count=int(job.get("attempt_count", 1)) + 1,
            started_at=None,
            completed_at=None,
        )
        update_video(job["video_id"], status="queued", error_message=None)
        self.enqueue(job_id)
        return updated

    def _run_job(self, job_id: str) -> None:
        job = get_job(job_id)
        if not job:
            return
        video_id = job["video_id"]
        video = get_video(video_id)
        if not video:
            update_job(job_id, status="failed", stage="Failed", error_message="Source video record not found.")
            return

        app_settings = get_all_settings()
        chunk_minutes = int(video.get("chunk_minutes") or app_settings.get("chunk_minutes") or settings.default_chunk_minutes)
        ffmpeg_threads = int(app_settings.get("ffmpeg_threads") or settings.ffmpeg_threads)

        try:
            update_job(
                job_id,
                status="running",
                stage="Validating",
                progress_percent=4,
                started_at=utc_now_iso(),
                error_message=None,
                detail_message="Checking storage and source requirements...",
            )
            update_video(video_id, status="processing", error_message=None)
            ensure_disk_space()

            if self._is_cancelled(job_id):
                raise InterruptedError("Processing cancelled by user.")

            # Phase 3: AI Highlight Detection job branch
            if job["job_type"] == "analyze_highlights":
                def _on_ai(pct: float, stage: str, msg: str) -> None:
                    update_job(
                        job_id,
                        stage=stage,
                        progress_percent=pct,
                        detail_message=msg,
                    )

                result = run_highlight_detection(
                    video=video,
                    settings_dict=app_settings,
                    on_progress=_on_ai,
                    should_cancel=lambda: self._is_cancelled(job_id),
                )
                saved = replace_video_clips(
                    video_id,
                    result["clips"],
                    analysis_engine=result["engine_label"],
                    content_style=result["content_style"],
                    language_mode=result["language_mode"],
                )
                update_video(video_id, status="ready", error_message=None)
                update_job(
                    job_id,
                    status="completed",
                    stage="Highlights Ready",
                    progress_percent=100,
                    chunks_completed=len(video.get("chunks_manifest") or []),
                    chunks_total=len(video.get("chunks_manifest") or []),
                    detail_message=f"Generated {len(saved)} non-overlapping clips using {result['engine_label']}.",
                    completed_at=utc_now_iso(),
                )
                return

            # Phase 4: Automatic 9:16 1080x1920 FFmpeg clip rendering job branch
            if job["job_type"] == "render_clip":
                clip_id = job.get("clip_id")
                if not clip_id:
                    raise RuntimeError("Missing clip ID for render job.")
                clip = get_clip(clip_id)
                if not clip:
                    raise RuntimeError("Clip record not found.")
                source_path_str = video.get("file_path")
                if not source_path_str or not Path(source_path_str).is_file():
                    raise FileNotFoundError("Source video file is missing from local storage.")

                opts = job.get("metadata") or {}
                layout = str(opts.get("layout") or app_settings.get("render_layout") or "smart_crop")
                raw_crop_x = opts.get("crop_x", clip.get("crop_x"))
                crop_x_override = float(raw_crop_x) if raw_crop_x is not None else None
                burn_subtitles = bool(opts.get("burn_subtitles", app_settings.get("auto_subtitles", True)))
                include_hook = bool(opts.get("include_hook", True))
                dynamic_zoom = bool(opts.get("dynamic_zoom", app_settings.get("auto_zoom_effects", True)))
                hardware_mode = str(app_settings.get("hardware_mode") or "nvidia_cuda")

                update_clip(
                    clip_id,
                    status="rendering",
                    render_error=None,
                    render_layout=layout,
                    crop_x=crop_x_override,
                )

                def _on_render(pct: float, msg: str) -> None:
                    update_job(job_id, stage="Rendering 9:16 MP4", progress_percent=pct, detail_message=msg)

                raw_sfx = opts.get("sound_effects", clip.get("sound_effects") or [])
                resolved_sfx: list[dict[str, Any]] = []
                for entry in raw_sfx if isinstance(raw_sfx, list) else []:
                    if not isinstance(entry, dict):
                        continue
                    asset_id = str(entry.get("asset_id") or "")
                    asset = get_sfx_asset(asset_id)
                    if not asset:
                        raise RuntimeError(f"Sound effect asset '{asset_id}' not found. Re-upload or remove it from the clip timeline.")
                    safe_sfx_path = resolve_confined_path(settings.sfx_dir, asset["file_path"])
                    resolved_sfx.append(
                        {
                            "asset_id": asset_id,
                            "name": asset["name"],
                            "file_path": str(safe_sfx_path),
                            "start_seconds": float(entry.get("start_seconds") or 0.0),
                            "volume": float(entry.get("volume", 0.4)),
                        }
                    )

                try:
                    rendered = render_clip_to_vertical_mp4(
                        source_path=Path(source_path_str),
                        clip=clip,
                        layout=layout,
                        crop_x_override=crop_x_override,
                        burn_subtitles=burn_subtitles,
                        include_hook=include_hook,
                        dynamic_zoom=dynamic_zoom,
                        hardware_mode=hardware_mode,
                        ffmpeg_threads=ffmpeg_threads,
                        has_audio=bool(video.get("has_audio")),
                        sound_effects=resolved_sfx,
                        language_mode=str(app_settings.get("whisper_language") or "en"),
                        whisper_model=str(app_settings.get("whisper_model") or "small"),
                        whisper_compute_type=str(app_settings.get("whisper_compute_type") or "int8_float16"),
                        on_progress=_on_render,
                        should_cancel=lambda: self._is_cancelled(job_id),
                    )
                except Exception as exc:
                    update_clip(clip_id, status="failed", render_error=str(exc)[:400])
                    raise

                quality_report = rendered.get("quality_report") or {}
                clip_updates: dict[str, Any] = {
                    "status": "ready",
                    "file_path": rendered["file_path"],
                    "thumbnail_path": rendered["thumbnail_path"],
                    "subtitle_path": rendered["subtitle_path"],
                    "render_layout": rendered["render_layout"],
                    "tracking_mode": rendered["tracking_mode"],
                    "encoder_used": rendered["encoder_used"],
                    "resolution": rendered["resolution"],
                    "file_size_bytes": rendered["file_size_bytes"],
                    "rendered_at": utc_now_iso(),
                    "render_error": None,
                    "quality_report": quality_report,
                    "needs_manual_review": bool(rendered.get("needs_manual_review")),
                }
                if rendered.get("repaired_transcript_excerpt"):
                    clip_updates["transcript_excerpt"] = rendered["repaired_transcript_excerpt"]
                if rendered.get("repaired_transcript_words"):
                    clip_updates["transcript_words"] = rendered["repaired_transcript_words"]
                if rendered.get("repaired_hook_text"):
                    clip_updates["hook_text"] = rendered["repaired_hook_text"]
                if rendered.get("repaired_hook_options"):
                    clip_updates["hook_options"] = rendered["repaired_hook_options"]
                update_clip(clip_id, **clip_updates)
                sfx_note = f", {rendered.get('sfx_count', 0)} SFX" if rendered.get("sfx_count") else ""
                trim_notes: list[str] = []
                if rendered.get("black_bars_trimmed"):
                    trim_notes.append("black bars removed")
                dead_air_sec = float(rendered.get("dead_air_trimmed_seconds") or 0.0)
                if dead_air_sec > 0.0:
                    trim_notes.append(f"{dead_air_sec:.1f}s dead air trimmed")
                extra_note = f", {', '.join(trim_notes)}" if trim_notes else ""
                qr_summary = f" — {quality_report['summary']}" if quality_report.get("summary") else ""
                update_job(
                    job_id,
                    status="completed",
                    stage="Review Required" if rendered.get("needs_manual_review") else "Clip Exported",
                    progress_percent=100,
                    detail_message=(
                        f"Exported {rendered['resolution']} {rendered.get('video_codec', 'h264')}"
                        f"{'/' + str(rendered['audio_codec']) if rendered.get('audio_codec') else ''} MP4 "
                        f"via {rendered['encoder_used']} ({rendered['tracking_mode']}, "
                        f"subs: {rendered.get('subtitle_timing_mode', 'none')}{sfx_note}{extra_note}, "
                        f"watermark-free){qr_summary}."
                    ),
                    completed_at=utc_now_iso(),
                )
                return

            file_path_str = video.get("file_path")

            # Step 1: Download if YouTube source and not yet downloaded
            if job["job_type"] == "ingest_youtube" and (not file_path_str or not Path(file_path_str).is_file()):
                source_url = video.get("source_url") or ""
                update_job(
                    job_id,
                    stage="Fetching Metadata",
                    progress_percent=8,
                    detail_message="Retrieving YouTube video information...",
                )
                meta = inspect_youtube_video(source_url)
                update_video(
                    video_id,
                    title=meta["title"],
                    channel_name=meta["channel_name"],
                    description=meta["description"],
                    duration_seconds=meta["duration_seconds"],
                )

                if self._is_cancelled(job_id):
                    raise InterruptedError("Processing cancelled by user.")

                update_job(
                    job_id,
                    stage="Downloading Video",
                    progress_percent=12,
                    detail_message="Starting authorized yt-dlp download...",
                )

                def _on_dl(pct: float, msg: str) -> None:
                    scaled = 12.0 + (pct * 0.48)  # 12% -> 60%
                    update_job(
                        job_id,
                        stage="Downloading Video",
                        progress_percent=round(scaled, 1),
                        detail_message=msg,
                    )

                downloaded_path = download_youtube_video(
                    source_url,
                    video_id,
                    on_progress=_on_dl,
                    should_cancel=lambda: self._is_cancelled(job_id),
                )
                file_path_str = str(downloaded_path)
                update_video(video_id, file_path=file_path_str)

            if not file_path_str or not Path(file_path_str).is_file():
                raise FileNotFoundError("Video file is missing from local storage.")

            media_path = Path(file_path_str)

            # Step 2: Inspect media streams via FFprobe
            update_job(
                job_id,
                stage="Inspecting Video",
                progress_percent=64,
                detail_message="Reading video resolution, FPS, codecs, and audio streams...",
            )
            probe = probe_video(media_path)
            duration = probe.get("duration_seconds")
            if duration and duration > settings.max_video_duration_seconds:
                raise RuntimeError(
                    f"Video duration ({duration / 3600:.1f} h) exceeds configured maximum."
                )

            update_video(video_id, **probe)

            if self._is_cancelled(job_id):
                raise InterruptedError("Processing cancelled by user.")

            # Step 3: Extract JPEG thumbnail via FFmpeg
            update_job(
                job_id,
                stage="Extracting Thumbnail",
                progress_percent=72,
                detail_message="Generating video preview thumbnail...",
            )
            thumb_path = settings.thumbnails_dir / f"{video_id}.jpg"
            has_thumb = extract_thumbnail(media_path, thumb_path, duration)
            if has_thumb:
                update_video(video_id, thumbnail_path=str(thumb_path))

            # Step 4: Chunk audio (16kHz mono WAV) for low-memory 4+ hr processing
            update_job(
                job_id,
                stage="Chunking Audio",
                progress_percent=76,
                detail_message=f"Splitting audio into {chunk_minutes}-minute chunks for memory-safe analysis...",
            )

            def _on_chunk(done: int, total: int, msg: str) -> None:
                scaled = 76.0 + ((done / max(1, total)) * 22.0)  # 76% -> 98%
                update_job(
                    job_id,
                    stage="Chunking Audio",
                    progress_percent=round(scaled, 1),
                    chunks_completed=done,
                    chunks_total=total,
                    detail_message=msg,
                )

            manifest = extract_audio_chunks(
                file_path=media_path,
                video_id=video_id,
                duration_seconds=duration,
                has_audio=bool(probe.get("has_audio")),
                chunk_minutes=chunk_minutes,
                ffmpeg_threads=ffmpeg_threads,
                on_progress=_on_chunk,
                should_cancel=lambda: self._is_cancelled(job_id),
            )

            update_video(
                video_id,
                status="ready",
                chunk_minutes=chunk_minutes,
                chunk_count=len(manifest),
                chunks_manifest=manifest,
                error_message=None,
            )
            update_job(
                job_id,
                status="completed",
                stage="Ready for AI Analysis",
                progress_percent=100,
                chunks_completed=len(manifest),
                chunks_total=len(manifest),
                detail_message=f"Prepared {len(manifest)} chunk(s) for Phase 3 highlight detection.",
                completed_at=utc_now_iso(),
            )
        except InterruptedError as exc:
            update_job(
                job_id,
                status="cancelled",
                stage="Cancelled",
                detail_message=str(exc),
                completed_at=utc_now_iso(),
            )
            update_video(video_id, status="cancelled")
        except Exception as exc:
            message = str(exc) or "Unexpected processing error."
            current_job = get_job(job_id) or {}
            print(
                f"[ClipAgent ERROR] {job.get('job_type')} ({job_id}) [{current_job.get('stage', 'Processing')}]: {message}",
                file=sys.stderr,
                flush=True,
            )
            log_error(
                stage=current_job.get("stage", "Processing"),
                message=message,
                job_id=job_id,
                video_id=video_id,
                error_code=type(exc).__name__,
            )
            update_job(
                job_id,
                status="failed",
                stage="Failed",
                error_message=message,
                detail_message="You can retry this job after resolving the issue.",
                completed_at=utc_now_iso(),
            )
            if job.get("job_type") != "render_clip":
                update_video(video_id, status="failed", error_message=message)
        finally:
            with self._lock:
                self._cancel_flags.pop(job_id, None)
                self._active_threads.pop(job_id, None)

    async def stream_job_events(self, job_id: str) -> AsyncIterator[str]:
        """Yield Server-Sent Events with real SQLite job progress."""
        last_payload = ""
        while True:
            job = get_job(job_id)
            if not job:
                yield f"data: {json.dumps({'error': 'Job not found'})}\n\n"
                return
            encoded = json.dumps(job)
            if encoded != last_payload:
                yield f"data: {encoded}\n\n"
                last_payload = encoded
            if job["status"] in {"completed", "failed", "cancelled"}:
                return
            await asyncio.sleep(0.6)


job_manager = JobManager()
