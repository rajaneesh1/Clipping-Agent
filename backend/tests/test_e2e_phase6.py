"""End-to-end integration test covering Phases 2 through 6 in an isolated temp workspace."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend import database
from backend.config import settings
from backend.services.ffprobe_service import extract_audio_chunks, extract_thumbnail, probe_video
from backend.services.highlight_pipeline import run_highlight_detection
from backend.services.publishing_service import enforce_publish_authorization
from backend.services.render_service import render_clip_to_vertical_mp4
from backend.services.storage_service import cleanup_temp_artifacts, get_storage_breakdown


class Phase6EndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)

        self._orig = {
            "data_dir": settings.data_dir,
            "db_path": settings.db_path,
            "uploads_dir": settings.uploads_dir,
            "downloads_dir": settings.downloads_dir,
            "thumbnails_dir": settings.thumbnails_dir,
            "chunks_dir": settings.chunks_dir,
            "clips_dir": settings.clips_dir,
        }

        object.__setattr__(settings, "data_dir", self.tmp_path)
        object.__setattr__(settings, "db_path", self.tmp_path / "e2e_phase6.sqlite3")
        object.__setattr__(settings, "uploads_dir", self.tmp_path / "uploads")
        object.__setattr__(settings, "downloads_dir", self.tmp_path / "downloads")
        object.__setattr__(settings, "thumbnails_dir", self.tmp_path / "thumbnails")
        object.__setattr__(settings, "chunks_dir", self.tmp_path / "chunks")
        object.__setattr__(settings, "clips_dir", self.tmp_path / "clips")
        settings.ensure_directories()
        database.init_db()

    def tearDown(self) -> None:
        for attr, original_value in self._orig.items():
            object.__setattr__(settings, attr, original_value)
        self._tmp.cleanup()

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"),
        "ffmpeg/ffprobe required for full Phase 2-6 end-to-end test",
    )
    def test_full_pipeline_ingest_analyze_render_publish_gate_and_cleanup(self) -> None:
        # Phase 2: Create a real synthetic landscape MP4 inside uploads_dir
        source_mp4 = settings.uploads_dir / "source_podcast.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=3:size=640x360:rate=24",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=3",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                str(source_mp4),
            ],
            check=True,
            shell=False,
        )

        meta = probe_video(source_mp4)
        self.assertEqual(meta["width"], 640)
        self.assertEqual(meta["height"], 360)
        self.assertTrue(meta["has_audio"])

        video = database.create_video(
            source_type="local",
            title="E2E Podcast Recording",
            original_filename="source_podcast.mp4",
            file_path=str(source_mp4),
            duration_seconds=meta["duration_seconds"],
            file_size_bytes=meta["file_size_bytes"],
            chunk_minutes=15,
            target_clip_duration=15,
        )

        thumb_path = settings.thumbnails_dir / f"{video['id']}.jpg"
        self.assertTrue(extract_thumbnail(source_mp4, thumb_path, meta["duration_seconds"]))
        self.assertTrue(thumb_path.is_file())

        chunks = extract_audio_chunks(
            file_path=source_mp4,
            video_id=video["id"],
            duration_seconds=meta["duration_seconds"],
            has_audio=True,
            chunk_minutes=15,
        )
        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0]["audio_ready"])
        chunk_wav = Path(chunks[0]["audio_path"])
        self.assertTrue(chunk_wav.is_file())

        video = database.update_video(
            video["id"],
            thumbnail_path=str(thumb_path),
            width=meta["width"],
            height=meta["height"],
            fps=meta["fps"],
            video_codec=meta["video_codec"],
            audio_codec=meta["audio_codec"],
            bitrate=meta["bitrate"],
            has_audio=True,
            chunk_count=len(chunks),
            chunks_manifest=chunks,
            status="ready",
        )
        assert video is not None

        # Phase 3: Run highlight detection and persist clips
        app_settings = database.get_all_settings()
        app_settings["hardware_mode"] = "cpu"
        analysis = run_highlight_detection(
            video=video,
            settings_dict=app_settings,
        )
        self.assertGreaterEqual(len(analysis["clips"]), 1)

        clips = database.replace_video_clips(
            video["id"],
            analysis["clips"],
            analysis_engine=analysis["engine_label"],
            content_style=analysis["content_style"],
            language_mode=analysis["language_mode"],
        )
        self.assertGreaterEqual(len(clips), 1)
        target_clip = clips[0]
        target_clip = database.update_clip(
            target_clip["id"],
            hook_text="Wait for this key insight",
            title="Top Podcast Takeaway",
        )
        assert target_clip is not None

        # Phase 4: Render vertical 1080x1920 MP4 with captions, hook, and zoom
        render_result = render_clip_to_vertical_mp4(
            source_path=source_mp4,
            clip={
                "id": target_clip["id"],
                "start_seconds": 0.0,
                "end_seconds": 2.0,
                "hook_text": target_clip["hook_text"],
                "transcript_excerpt": "Dosto ye moment sach mein kaafi insightful hai",
            },
            layout="smart_crop",
            burn_subtitles=True,
            include_hook=True,
            dynamic_zoom=True,
            hardware_mode="cpu",
            has_audio=True,
        )
        rendered_mp4 = Path(render_result["file_path"])
        self.assertTrue(rendered_mp4.is_file())
        rendered_meta = probe_video(rendered_mp4)
        self.assertEqual(rendered_meta["width"], 1080)
        self.assertEqual(rendered_meta["height"], 1920)
        self.assertTrue(rendered_meta["has_audio"])

        database.update_clip(
            target_clip["id"],
            status="ready",
            file_path=render_result["file_path"],
            subtitle_path=render_result["subtitle_path"],
            thumbnail_path=render_result["thumbnail_path"],
            resolution=render_result["resolution"],
            encoder_used=render_result["encoder_used"],
            file_size_bytes=render_result["file_size_bytes"],
        )

        # Phase 5: Enforce approval gate & strip OAuth tokens from public listing
        database.upsert_oauth_account(
            platform="youtube",
            account_id="UC_E2E_TEST",
            account_name="Local Creator",
            scopes="youtube.upload",
            access_token="secret_tok_value",
            refresh_token="secret_ref_value",
            token_expires_at="2027-06-01T00:00:00+00:00",
        )
        public_accounts = database.list_public_oauth_accounts()
        self.assertNotIn("access_token", public_accounts["youtube"])
        self.assertNotIn("refresh_token", public_accounts["youtube"])

        schedule = database.create_publish_schedule(
            clip_id=target_clip["id"],
            platform="youtube_shorts",
            scheduled_for="2027-02-01T14:00:00+00:00",
            approved_by_user=False,
        )
        with self.assertRaises(PermissionError):
            enforce_publish_authorization(
                schedule=schedule,
                app_settings=app_settings,
                has_prior_published=database.has_prior_published_upload(),
            )

        approved_schedule = database.update_publish_schedule(
            schedule["id"],
            approved_by_user=True,
            status="approved",
        )
        assert approved_schedule is not None
        enforce_publish_authorization(
            schedule=approved_schedule,
            app_settings=app_settings,
            has_prior_published=database.has_prior_published_upload(),
        )

        # Phase 6: Storage breakdown + safe cleanup preserves source & final rendered MP4
        leftover_tmp = settings.clips_dir / f"{target_clip['id']}.tmp.mp4"
        leftover_tmp.write_bytes(b"partial-render-bytes")

        before = get_storage_breakdown()
        self.assertGreater(before["categories"]["chunks"]["bytes"], 0)
        self.assertGreater(before["categories"]["clips"]["bytes"], 0)
        self.assertGreater(before["categories"]["uploads"]["bytes"], 0)
        self.assertGreater(before["reclaimable_bytes"], 0)

        cleaned = cleanup_temp_artifacts()
        updated_videos = database.mark_all_audio_chunks_cleaned()
        self.assertGreaterEqual(cleaned["removed_files"], 2)
        self.assertGreater(cleaned["reclaimed_bytes"], 0)
        self.assertEqual(updated_videos, 1)

        self.assertFalse(chunk_wav.exists())
        self.assertFalse(leftover_tmp.exists())
        self.assertTrue(source_mp4.is_file())
        self.assertTrue(rendered_mp4.is_file())

        refreshed_video = database.get_video(video["id"])
        assert refreshed_video is not None
        self.assertFalse(refreshed_video["chunks_manifest"][0]["audio_ready"])
        self.assertEqual(refreshed_video["chunks_manifest"][0]["status"], "cleaned")

        after = get_storage_breakdown()
        self.assertEqual(after["categories"]["chunks"]["bytes"], 0)
        self.assertEqual(after["categories"]["chunks"]["files"], 0)

        # Phase 6: Startup crash recovery resets orphaned running jobs & rendering clips
        stuck_job = database.create_job(video["id"], "render_clip", stage="Rendering", clip_id=target_clip["id"])
        database.update_job(stuck_job["id"], status="running")
        database.update_clip(target_clip["id"], status="rendering")

        recovered = database.recover_interrupted_jobs()
        self.assertEqual(recovered["recovered_jobs"], 1)
        self.assertEqual(recovered["recovered_clips"], 1)

        recovered_job = database.get_job(stuck_job["id"])
        recovered_clip = database.get_clip(target_clip["id"])
        assert recovered_job is not None and recovered_clip is not None
        self.assertEqual(recovered_job["status"], "failed")
        self.assertIn("Retry", recovered_job["error_message"] or "")
        self.assertEqual(recovered_clip["status"], "failed")
        self.assertIn("Re-render", recovered_clip["render_error"] or "")


if __name__ == "__main__":
    unittest.main()
