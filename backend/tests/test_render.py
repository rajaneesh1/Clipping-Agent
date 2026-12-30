"""Unit and real-FFmpeg integration tests for Phase 4 vertical clip rendering."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend import database
from backend.config import settings
from backend.services.ffprobe_service import probe_video
from backend.services.render_service import render_clip_to_vertical_mp4
from backend.services.storage_service import remove_clip_artifacts
from backend.services.subtitle_service import (
    build_ass_content,
    build_srt_content,
    escape_ffmpeg_filter_path,
    split_text_into_caption_cues,
    write_clip_subtitles,
)


class SubtitleGenerationTests(unittest.TestCase):
    def test_caption_cues_and_srt_format(self) -> None:
        text = "Bhai ye podcast moment sach mein game changer tha for every creator out there"
        cues = split_text_into_caption_cues(text, duration_seconds=6.0, max_words_per_cue=4)
        self.assertGreaterEqual(len(cues), 3)
        self.assertEqual(cues[0]["start"], 0.0)
        self.assertAlmostEqual(cues[-1]["end"], 6.0, places=2)
        for prev, curr in zip(cues, cues[1:]):
            self.assertLessEqual(prev["end"], curr["start"] + 0.001)

        srt = build_srt_content(cues)
        self.assertIn("00:00:00,000 -->", srt)
        self.assertIn("Bhai ye podcast moment", srt)

    def test_ass_escapes_override_braces_and_includes_hook(self) -> None:
        cues = split_text_into_caption_cues("Hello {\\b1}world\\Ntest", duration_seconds=4.0)
        ass = build_ass_content(
            cues,
            hook_text="Wait for {\\c&H0000FF&} this twist!",
            duration_seconds=4.0,
        )
        self.assertIn("PlayResX: 1080", ass)
        self.assertIn("PlayResY: 1920", ass)
        self.assertIn("Style: Caption,", ass)
        self.assertIn("Style: Hook,", ass)
        self.assertIn("Dialogue: 2,0:00:00.00,0:00:02.00,Hook", ass)
        self.assertNotIn("{\\c&H0000FF&}", ass)
        self.assertNotIn("{\\b1}", ass)

    def test_escape_ffmpeg_filter_path_escapes_special_chars(self) -> None:
        raw = Path("/tmp/clip's,test[1]/sub.ass")
        escaped = escape_ffmpeg_filter_path(raw)
        self.assertIn("\\'", escaped)
        self.assertIn("\\,", escaped)
        self.assertIn("\\[", escaped)
        self.assertIn("\\]", escaped)


class VerticalRenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self._orig_data = settings.data_dir
        self._orig_db = settings.db_path
        self._orig_clips = settings.clips_dir
        self._orig_thumbs = settings.thumbnails_dir
        object.__setattr__(settings, "data_dir", self.tmp_path)
        object.__setattr__(settings, "db_path", self.tmp_path / "test_render.sqlite3")
        object.__setattr__(settings, "clips_dir", self.tmp_path / "clips")
        object.__setattr__(settings, "thumbnails_dir", self.tmp_path / "thumbnails")
        settings.clips_dir.mkdir(parents=True, exist_ok=True)
        settings.thumbnails_dir.mkdir(parents=True, exist_ok=True)
        database.init_db()

    def tearDown(self) -> None:
        object.__setattr__(settings, "data_dir", self._orig_data)
        object.__setattr__(settings, "db_path", self._orig_db)
        object.__setattr__(settings, "clips_dir", self._orig_clips)
        object.__setattr__(settings, "thumbnails_dir", self._orig_thumbs)
        self._tmp.cleanup()

    def test_database_job_stores_clip_id_and_metadata(self) -> None:
        vid = database.create_video(
            source_type="local",
            title="Render DB Test",
        )
        clip_rows = database.replace_video_clips(
            vid["id"],
            [
                {
                    "title": "Top Takeaway",
                    "hook_text": "Sunna mat bhoolna",
                    "description": "Podcast clip",
                    "hashtags": ["#podcast"],
                    "start_seconds": 0.0,
                    "end_seconds": 4.0,
                    "duration_seconds": 4.0,
                    "engagement_score": 88.5,
                }
            ],
            analysis_engine="test_signals",
            content_style="talking_head",
            language_mode="hinglish",
        )
        clip_id = clip_rows[0]["id"]
        job = database.create_job(
            vid["id"],
            "render_clip",
            stage="Queued for 9:16 Export",
            clip_id=clip_id,
            metadata={"layout": "blur_fit", "burn_subtitles": True},
        )
        self.assertEqual(job["clip_id"], clip_id)
        self.assertEqual(job["metadata"]["layout"], "blur_fit")
        fetched = database.get_job(job["id"])
        assert fetched is not None
        self.assertEqual(fetched["clip_id"], clip_id)
        self.assertEqual(fetched["metadata"]["burn_subtitles"], True)

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"),
        "ffmpeg/ffprobe required for real 1080x1920 render test",
    )
    def test_real_ffmpeg_render_smart_crop_and_blur_fit_and_cleanup(self) -> None:
        source_mp4 = self.tmp_path / "source_landscape.mp4"

        # Generate a 3-second landscape MP4 with color bars + sine audio
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=3:size=320x180:rate=24",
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

        for layout in ("smart_crop", "blur_fit"):
            clip = {
                "id": f"clip_{layout}",
                "start_seconds": 0.0,
                "end_seconds": 2.0,
                "hook_text": "Watch this key moment",
                "transcript_excerpt": "Ye clip sach mein kaafi engaging hai bhai log",
            }
            progress_events: list[float] = []
            result = render_clip_to_vertical_mp4(
                source_path=source_mp4,
                clip=clip,
                layout=layout,
                burn_subtitles=True,
                include_hook=True,
                dynamic_zoom=True,
                hardware_mode="cpu",
                has_audio=True,
                on_progress=lambda pct, _stage: progress_events.append(pct),
            )
            out_file = Path(result["file_path"])
            self.assertTrue(out_file.is_file())
            self.assertGreater(result["file_size_bytes"], 1000)
            self.assertEqual(result["resolution"], "1080x1920")
            self.assertEqual(result["encoder_used"], "libx264")
            self.assertEqual(result["render_layout"], layout)
            self.assertTrue(result["subtitle_path"] and Path(result["subtitle_path"]).is_file())
            self.assertTrue(result["thumbnail_path"] and Path(result["thumbnail_path"]).is_file())
            self.assertGreater(len(progress_events), 0)

            meta = probe_video(out_file)
            self.assertEqual(meta["width"], 1080)
            self.assertEqual(meta["height"], 1920)
            self.assertTrue(meta["has_audio"])

            remove_clip_artifacts(
                {
                    "id": clip["id"],
                    "file_path": result["file_path"],
                    "subtitle_path": result["subtitle_path"],
                    "thumbnail_path": result["thumbnail_path"],
                }
            )
            self.assertFalse(out_file.exists())
            self.assertFalse(Path(result["subtitle_path"]).exists())
            self.assertFalse(Path(result["thumbnail_path"]).exists())
            self.assertFalse((settings.clips_dir / f"{clip['id']}.ass").exists())

    def test_write_clip_subtitles_skips_when_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = write_clip_subtitles(
                output_dir=Path(tmp),
                clip_id="no_subs",
                transcript_excerpt="Some words here",
                duration_seconds=5.0,
                hook_text="Hook here",
                burn_subtitles=False,
                include_hook=False,
            )
            self.assertIsNone(res["srt_path"])
            self.assertIsNone(res["ass_path"])
            self.assertEqual(res["cue_count"], 0)
            self.assertFalse(res["has_hook"])


if __name__ == "__main__":
    unittest.main()
