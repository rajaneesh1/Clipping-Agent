"""Automated integration tests for SQLite CRUD and FFmpeg/FFprobe Phase 2 pipeline."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend import database
from backend.config import Settings, settings as _global_settings
from backend.services.ffprobe_service import (
    build_chunk_plan,
    extract_audio_chunks,
    extract_thumbnail,
    probe_video,
)


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self._orig_data_dir = _global_settings.data_dir
        self._orig_db_path = _global_settings.db_path
        self._orig_chunks_dir = _global_settings.chunks_dir

        object.__setattr__(_global_settings, "data_dir", self.tmp_path)
        object.__setattr__(_global_settings, "db_path", self.tmp_path / "test.db")
        object.__setattr__(_global_settings, "chunks_dir", self.tmp_path / "chunks")
        _global_settings.ensure_directories()
        database.init_db()

    def tearDown(self) -> None:
        object.__setattr__(_global_settings, "data_dir", self._orig_data_dir)
        object.__setattr__(_global_settings, "db_path", self._orig_db_path)
        object.__setattr__(_global_settings, "chunks_dir", self._orig_chunks_dir)
        self._tmp.cleanup()

    def test_sqlite_video_job_and_settings_crud(self) -> None:
        video = database.create_video(
            source_type="local",
            title="Four Hour Stream VOD",
            original_filename="stream_vod.mp4",
            duration_seconds=15000.0,
            chunk_minutes=15,
            target_clip_duration=30,
        )
        self.assertEqual(video["status"], "queued")
        fetched = database.get_video(video["id"])
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["title"], "Four Hour Stream VOD")

        job = database.create_job(video["id"], "ingest_local", stage="Inspecting Video")
        database.update_job(job["id"], status="failed", error_message="Test error")
        failed = database.get_job(job["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["error_message"], "Test error")

        updated_settings = database.update_settings({"chunk_minutes": 20, "publishing_mode": "review"})
        self.assertEqual(updated_settings["chunk_minutes"], 20)
        self.assertEqual(updated_settings["publishing_mode"], "review")

        # Parameterized search ignores SQL injection payloads safely
        results = database.list_videos(search="' OR '1'='1")
        self.assertEqual(len(results), 0)

        self.assertTrue(database.delete_video(video["id"]))
        self.assertIsNone(database.get_video(video["id"]))

    def test_chunk_plan_supports_four_hour_plus_videos(self) -> None:
        four_hours_ten_min = 4 * 3600 + 600
        plan = build_chunk_plan(four_hours_ten_min, chunk_minutes=15)
        self.assertEqual(len(plan), 17)
        self.assertEqual(plan[0]["start_seconds"], 0.0)
        self.assertEqual(plan[-1]["end_seconds"], float(four_hours_ten_min))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_real_ffmpeg_probe_thumbnail_and_audio_chunks(self) -> None:
        sample = self.tmp_path / "sample.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=320x180:d=3:r=24",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=3",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                "-shortest",
                str(sample),
            ],
            check=True,
            capture_output=True,
        )

        meta = probe_video(sample)
        self.assertEqual(meta["width"], 320)
        self.assertEqual(meta["height"], 180)
        self.assertTrue(meta["has_audio"])
        self.assertGreaterEqual(meta["duration_seconds"], 2.5)

        thumb = self.tmp_path / "thumb.jpg"
        self.assertTrue(extract_thumbnail(sample, thumb, meta["duration_seconds"]))
        self.assertTrue(thumb.is_file() and thumb.stat().st_size > 0)

        manifest = extract_audio_chunks(
            file_path=sample,
            video_id="vid_test123",
            duration_seconds=meta["duration_seconds"],
            has_audio=meta["has_audio"],
            chunk_minutes=15,
        )
        self.assertEqual(len(manifest), 1)
        self.assertTrue(manifest[0]["audio_ready"])
        self.assertTrue(Path(manifest[0]["audio_path"]).is_file())


if __name__ == "__main__":
    unittest.main()
