"""Unit and real-FFmpeg tests for Feature 3: 0-2s text hook overlay & 3 transcript-grounded suggestions."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend import database
from backend.config import settings
from backend.services.hook_service import is_hook_grounded, suggest_hooks_from_transcript
from backend.services.render_service import render_clip_to_vertical_mp4


def _top_zone_bright_pixels(path: Path, timestamp_sec: float) -> int:
    """Count bright hook-overlay pixels in the top 600px of a 1080x1920 frame (scaled 270x480)."""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{timestamp_sec:.2f}",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            "scale=270:480,format=gray",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
        shell=False,
    )
    top_bytes = proc.stdout[: 270 * 150]  # top 600px on 1920px height
    return sum(1 for px in top_bytes if px > 180)


class HookSuggestionTests(unittest.TestCase):
    def test_returns_three_grounded_hooks_from_transcript(self) -> None:
        transcript = (
            "The biggest mistake creators make is ignoring the first two seconds. "
            "Why do viewers swipe away so fast? "
            "Keep your habit simple and focus on one clear lesson every single day."
        )
        hooks = suggest_hooks_from_transcript(transcript, max_options=3)
        print(f"\n[Feature3] suggested hooks (EN): {hooks}")
        self.assertEqual(len(hooks), 3)
        self.assertEqual(len({h.lower() for h in hooks}), 3)
        for h in hooks:
            self.assertTrue(is_hook_grounded(h, transcript), f"Hook not grounded: {h}")

    def test_rejects_fabricated_llm_hook_not_in_transcript(self) -> None:
        transcript = "Aaj hum baat karenge sleep routine aur daily study focus ki asli galti ke baare mein."
        fake_llm = ["I won ten million dollars in Dubai", "Secret crypto trick for instant wealth"]
        hooks = suggest_hooks_from_transcript(transcript, llm_hooks=fake_llm, max_options=3)
        for fake in fake_llm:
            self.assertFalse(is_hook_grounded(fake, transcript))
            self.assertNotIn(fake, hooks)
        self.assertGreaterEqual(len(hooks), 1)
        for h in hooks:
            self.assertTrue(is_hook_grounded(h, transcript), f"Hook not grounded: {h}")

    def test_empty_transcript_returns_empty_list(self) -> None:
        self.assertEqual(suggest_hooks_from_transcript("", max_options=3), [])
        self.assertEqual(suggest_hooks_from_transcript("   ", max_options=3), [])

    def test_sqlite_persists_hook_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orig_data, orig_db = settings.data_dir, settings.db_path
            object.__setattr__(settings, "data_dir", Path(tmp))
            object.__setattr__(settings, "db_path", Path(tmp) / "hook_test.sqlite3")
            try:
                database.init_db()
                vid = database.create_video(source_type="local", title="Hook Test")
                options = ["One clear habit", "Why viewers swipe away", "Focus on the lesson"]
                clips = database.replace_video_clips(
                    vid["id"],
                    [
                        {
                            "title": "Hook clip",
                            "hook_text": options[0],
                            "hook_options": options,
                            "start_seconds": 0.0,
                            "end_seconds": 5.0,
                            "duration_seconds": 5.0,
                            "engagement_score": 82.0,
                            "transcript_excerpt": "Focus on one clear habit every day.",
                        }
                    ],
                    analysis_engine="test",
                    content_style="talking_head",
                    language_mode="hinglish",
                )
                self.assertEqual(clips[0]["hook_options"], options)
                self.assertEqual(clips[0]["hook_text"], options[0])
                updated = database.update_clip(clips[0]["id"], hook_text="Custom user hook")
                assert updated is not None
                self.assertEqual(updated["hook_text"], "Custom user hook")
                self.assertEqual(updated["hook_options"], options)
            finally:
                object.__setattr__(settings, "data_dir", orig_data)
                object.__setattr__(settings, "db_path", orig_db)

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"),
        "ffmpeg/ffprobe required for 0-2s hook render verification",
    )
    def test_real_ffmpeg_hook_visible_0_to_2s_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            orig = (settings.data_dir, settings.clips_dir, settings.thumbnails_dir)
            object.__setattr__(settings, "data_dir", tmp_path)
            object.__setattr__(settings, "clips_dir", tmp_path / "clips")
            object.__setattr__(settings, "thumbnails_dir", tmp_path / "thumbs")
            settings.clips_dir.mkdir(parents=True, exist_ok=True)
            settings.thumbnails_dir.mkdir(parents=True, exist_ok=True)
            try:
                src = tmp_path / "hook_src.mp4"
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
                        "color=c=black:s=640x360:d=4:r=24",
                        "-f",
                        "lavfi",
                        "-i",
                        "sine=frequency=440:duration=4",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "ultrafast",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "aac",
                        "-shortest",
                        str(src),
                    ],
                    check=True,
                    shell=False,
                )
                res = render_clip_to_vertical_mp4(
                    source_path=src,
                    clip={
                        "id": "f3_hook_2s",
                        "start_seconds": 0.0,
                        "end_seconds": 4.0,
                        "hook_text": "BIGGEST MISTAKE HERE",
                        "transcript_excerpt": "",
                    },
                    layout="smart_crop",
                    crop_x_override=0.5,
                    burn_subtitles=False,
                    include_hook=True,
                    dynamic_zoom=False,
                    hardware_mode="cpu",
                    has_audio=True,
                )
                out = Path(res["file_path"])
                px_05 = _top_zone_bright_pixels(out, 0.5)
                px_18 = _top_zone_bright_pixels(out, 1.8)
                px_24 = _top_zone_bright_pixels(out, 2.4)
                print(
                    f"[Feature3] hook bright_px t=0.5s:{px_05}, t=1.8s:{px_18}, t=2.4s:{px_24}, "
                    f"ffprobe={res['resolution']} {res['video_codec']}/{res['audio_codec']}"
                )
                self.assertTrue(res["ffprobe_verified"])
                self.assertGreater(px_05, 250)
                self.assertGreater(px_18, 250)
                self.assertEqual(px_24, 0)
            finally:
                for k, v in zip(("data_dir", "clips_dir", "thumbnails_dir"), orig):
                    object.__setattr__(settings, k, v)


if __name__ == "__main__":
    unittest.main()
