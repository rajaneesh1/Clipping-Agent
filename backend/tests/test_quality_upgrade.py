"""Tests for ClipAgent editing quality upgrades: black-border crop, dead-air trim, BT.709, active-speaker smoothing, and 6-check validator."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.config import Settings
from backend.database import init_db
from backend.services.crop_service import smooth_crop_keyframes
from backend.services.quality_validator import (
    detect_black_borders,
    detect_leading_trailing_dead_air,
    validate_exported_clip,
)
from backend.services.render_service import render_clip_to_vertical_mp4


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg/FFprobe required")
class QualityUpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        test_settings = Settings(data_dir=self.tmp_dir / "data")
        self._patches = [
            patch("backend.config.settings", test_settings),
            patch("backend.database.settings", test_settings),
            patch("backend.services.render_service.settings", test_settings),
        ]
        for p in self._patches:
            p.start()
        test_settings.ensure_directories()
        init_db()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def _make_letterboxed_source(self, path: Path) -> None:
        """Create a 640x360 video with 60px top and bottom solid black bars and audio."""
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=640x240:rate=30:duration=2.5",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
            "-vf", "pad=640:360:0:60:black",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            "-c:a", "aac", "-shortest",
            str(path),
        ]
        subprocess.run(cmd, check=True, shell=False)

    def _make_dead_air_source(self, path: Path) -> None:
        """Create a 5.0s video with 1.2s leading silence, 2.6s tone, 1.2s trailing silence."""
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=5.0",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=1.2",
            "-f", "lavfi", "-i", "sine=frequency=520:duration=2.6:sample_rate=48000",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=1.2",
            "-filter_complex", "[1:a][2:a][3:a]concat=n=3:v=0:a=1[aout]",
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            "-c:a", "aac", "-shortest",
            str(path),
        ]
        subprocess.run(cmd, check=True, shell=False)

    def test_black_borders_detected_removed_bt709_and_validated(self) -> None:
        src = self.tmp_dir / "letterbox.mp4"
        self._make_letterboxed_source(src)

        borders = detect_black_borders(src, start_seconds=0.0, duration_seconds=2.5)
        self.assertTrue(borders["has_borders"])
        self.assertIsNotNone(borders["crop_filter"])
        self.assertGreaterEqual(borders["border_px"], 100)

        rendered = render_clip_to_vertical_mp4(
            source_path=src,
            clip={
                "id": "clip_quality_01",
                "start_seconds": 0.0,
                "end_seconds": 2.5,
                "transcript_excerpt": "Clear English test caption for validation",
                "hook_text": "Watch this test",
            },
            layout="smart_crop",
            crop_x_override=0.5,
            burn_subtitles=True,
            include_hook=True,
            dynamic_zoom=False,
            hardware_mode="cpu",
            has_audio=True,
            trim_dead_air=False,
            language_mode="en",
        )

        self.assertTrue(rendered["black_bars_trimmed"])
        self.assertEqual(rendered["resolution"], "1080x1920")
        qr = rendered["quality_report"]
        check_map = {c["key"]: c["status"] for c in qr["checks"]}
        self.assertEqual(
            set(check_map.keys()),
            {
                "subject_visibility",
                "aspect_ratio",
                "speech_transcription",
                "subtitle_presence",
                "opening_hook",
                "black_borders",
                "audio_sync",
                "campaign_compliance",
            },
        )
        self.assertEqual(check_map["aspect_ratio"], "pass")
        self.assertEqual(check_map["speech_transcription"], "pass")
        self.assertEqual(check_map["subtitle_presence"], "pass")
        self.assertEqual(check_map["opening_hook"], "pass")
        self.assertEqual(check_map["black_borders"], "pass")
        self.assertEqual(check_map["audio_sync"], "pass")
        self.assertEqual(check_map["campaign_compliance"], "pass")
        self.assertEqual(check_map["subject_visibility"], "pass")
        self.assertTrue(qr["passed"])
        self.assertFalse(qr["needs_manual_review"])

        # Verify explicit BT.709 color tags on exported stream
        probe = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", rendered["file_path"]],
            capture_output=True, text=True, check=True, shell=False,
        )
        streams = json.loads(probe.stdout)["streams"]
        vstream = next(s for s in streams if s["codec_type"] == "video")
        self.assertEqual(vstream.get("color_space"), "bt709")
        self.assertEqual(vstream.get("color_primaries"), "bt709")
        self.assertEqual(vstream.get("color_transfer"), "bt709")

    def test_dead_air_trimmed_leading_and_trailing(self) -> None:
        src = self.tmp_dir / "deadair.mp4"
        self._make_dead_air_source(src)

        trimmed = detect_leading_trailing_dead_air(src, 0.0, 5.0)
        self.assertGreaterEqual(trimmed["trimmed_leading"], 0.8)
        self.assertGreaterEqual(trimmed["trimmed_trailing"], 0.8)
        self.assertGreaterEqual(trimmed["trimmed_duration"], 2.4)
        self.assertLessEqual(trimmed["trimmed_duration"], 3.4)

    def test_validator_flags_missing_subtitles_and_devanagari(self) -> None:
        src = self.tmp_dir / "clean_src.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=size=1080x1920:rate=30:duration=1.5",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-shortest",
                str(src),
            ],
            check=True,
            shell=False,
        )
        meta = {
            "width": 1080,
            "height": 1920,
            "video_codec": "h264",
            "audio_codec": "aac",
            "has_audio": True,
            "duration_seconds": 1.5,
        }

        missing_subs = validate_exported_clip(
            src,
            meta=meta,
            expect_audio=True,
            tracking_mode="face_track",
            face_detected_ratio=0.8,
            burn_subtitles=True,
            cue_count=0,
            transcript_excerpt="",
            language_mode="en",
        )
        self.assertFalse(missing_subs["passed"])
        self.assertTrue(missing_subs["needs_manual_review"])
        self.assertIn("subtitle_presence", missing_subs["flagged_checks"])

        valid_srt = self.tmp_dir / "valid.srt"
        valid_srt.write_text(
            "1\n00:00:00,050 --> 00:00:00,750\nHello friends today\n\n"
            "2\n00:00:00,750 --> 00:00:01,450\nwe will talk\n",
            encoding="utf-8",
        )

        hindi_warn = validate_exported_clip(
            src,
            meta=meta,
            expect_audio=True,
            tracking_mode="face_track",
            face_detected_ratio=0.8,
            burn_subtitles=True,
            include_hook=True,
            has_hook=True,
            hook_text="Namaste dosto",
            cue_count=2,
            srt_path=valid_srt,
            transcript_excerpt="नमस्ते दोस्तों आज हम बात करेंगे",
            language_mode="en",
        )
        sub_check = next(c for c in hindi_warn["checks"] if c["key"] == "subtitle_presence")
        self.assertEqual(sub_check["status"], "warn")
        self.assertTrue(hindi_warn["needs_manual_review"])

        clean_pass = validate_exported_clip(
            src,
            meta=meta,
            expect_audio=True,
            tracking_mode="face_track",
            face_detected_ratio=0.8,
            burn_subtitles=True,
            include_hook=True,
            has_hook=True,
            hook_text="Hello friends today",
            cue_count=2,
            srt_path=valid_srt,
            transcript_excerpt="Hello friends today we will talk",
            language_mode="en",
        )
        self.assertTrue(clean_pass["passed"])
        self.assertFalse(clean_pass["needs_manual_review"])

    def test_smooth_crop_deadzone_and_responsive_pan(self) -> None:
        # Micro jitter within deadzone should stay locked flat
        jitter = [(0.0, 0.50), (0.25, 0.515), (0.5, 0.49), (0.75, 0.51), (1.0, 0.50)]
        smoothed_jitter = smooth_crop_keyframes(jitter)
        xs = [k["x_norm"] for k in smoothed_jitter]
        self.assertEqual(max(xs) - min(xs), 0.0)

        # Large speaker move should follow smoothly and reach substantially past 0.45 within 2s
        pan = [(i * 0.25, 0.20 if i == 0 else 0.80) for i in range(9)]
        smoothed_pan = smooth_crop_keyframes(pan)
        self.assertGreater(smoothed_pan[-1]["x_norm"], 0.65)
        self.assertLessEqual(smoothed_pan[-1]["x_norm"], 0.80)


if __name__ == "__main__":
    unittest.main()
