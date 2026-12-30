"""Tests for Feature 5: clean watermark-free export, post-render ffprobe verification, and 2-min -> 30s clip flow."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend.config import settings
from backend.services.ffprobe_service import extract_audio_chunks, probe_video
from backend.services.highlight_pipeline import run_highlight_detection
from backend.services.render_service import render_clip_to_vertical_mp4, verify_rendered_clip


class CleanExportPolicyAndValidationTests(unittest.TestCase):
    def test_no_watermark_removal_or_app_watermark_in_renderers(self) -> None:
        render_py = Path("backend/services/render_service.py").read_text(encoding="utf-8").lower()
        server_ts = Path("server.ts").read_text(encoding="utf-8").lower()
        for forbidden in ("delogo", "removelogo", "clipagent watermark", "made with clipagent"):
            self.assertNotIn(forbidden, render_py)
            self.assertNotIn(forbidden, server_ts)

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"),
        "ffmpeg/ffprobe required for clean export verification tests",
    )
    def test_verify_rendered_clip_rejects_wrong_resolution_and_missing_audio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_mp4 = Path(tmp) / "bad_320x180_noaudio.mp4"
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
                    "color=c=black:s=320x180:d=1:r=24",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-pix_fmt",
                    "yuv420p",
                    str(bad_mp4),
                ],
                check=True,
                shell=False,
            )
            with self.assertRaises(RuntimeError) as ctx:
                verify_rendered_clip(bad_mp4, expect_audio=True)
            msg = str(ctx.exception)
            self.assertIn("expected 1080x1920, got 320x180", msg)
            self.assertIn("no audio stream", msg)

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"),
        "ffmpeg/ffprobe required for 2-minute to 30-second export test",
    )
    def test_two_minute_video_produces_verified_30s_clip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            orig = (settings.data_dir, settings.chunks_dir, settings.clips_dir, settings.thumbnails_dir)
            object.__setattr__(settings, "data_dir", tmp_path)
            object.__setattr__(settings, "chunks_dir", tmp_path / "chunks")
            object.__setattr__(settings, "clips_dir", tmp_path / "clips")
            object.__setattr__(settings, "thumbnails_dir", tmp_path / "thumbs")
            for p in (settings.chunks_dir, settings.clips_dir, settings.thumbnails_dir):
                p.mkdir(parents=True, exist_ok=True)
            try:
                src = tmp_path / "sample_120s.mp4"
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
                        "testsrc=duration=120:size=640x360:rate=24",
                        "-f",
                        "lavfi",
                        "-i",
                        "sine=frequency=440:duration=120",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "ultrafast",
                        "-g",
                        "48",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "64k",
                        "-shortest",
                        str(src),
                    ],
                    check=True,
                    shell=False,
                )

                probe = probe_video(src)
                self.assertAlmostEqual(float(probe["duration_seconds"] or 0.0), 120.0, delta=1.0)
                manifest = extract_audio_chunks(
                    file_path=src,
                    video_id="vid_f5_120s",
                    duration_seconds=probe["duration_seconds"],
                    has_audio=bool(probe["has_audio"]),
                    chunk_minutes=15,
                )
                analysis = run_highlight_detection(
                    video={
                        "id": "vid_f5_120s",
                        "title": "Two Minute Sample",
                        "file_path": str(src),
                        "duration_seconds": probe["duration_seconds"],
                        "target_clip_duration": 30,
                        "chunks_manifest": manifest,
                    },
                    settings_dict={
                        "default_clip_duration": 30,
                        "max_clips_per_video": 5,
                        "content_style": "talking_head",
                        "hardware_mode": "cpu",
                        "ollama_base_url": "http://127.0.0.1:1",  # unreachable -> fast fallback
                    },
                )
                self.assertGreaterEqual(len(analysis["clips"]), 1)
                top = analysis["clips"][0]
                self.assertAlmostEqual(float(top["duration_seconds"]), 30.0, delta=1.0)

                rendered = render_clip_to_vertical_mp4(
                    source_path=src,
                    clip={
                        "id": "clip_f5_30s",
                        "start_seconds": top["start_seconds"],
                        "end_seconds": top["end_seconds"],
                        "transcript_excerpt": "Testing clean thirty second vertical clip export",
                        "hook_text": "Clean 30s test",
                    },
                    layout="smart_crop",
                    crop_x_override=0.5,
                    burn_subtitles=True,
                    include_hook=True,
                    dynamic_zoom=True,
                    hardware_mode="cpu",
                    has_audio=True,
                )
                out = Path(rendered["file_path"])
                self.assertTrue(rendered["ffprobe_verified"])
                self.assertEqual(rendered["resolution"], "1080x1920")
                self.assertEqual(rendered["video_codec"], "h264")
                self.assertEqual(rendered["audio_codec"], "aac")
                self.assertAlmostEqual(float(rendered["verified_duration_seconds"]), 30.0, delta=0.5)

                # Confirm clean full decode with zero FFmpeg errors
                decode = subprocess.run(
                    ["ffmpeg", "-nostdin", "-v", "error", "-i", str(out), "-f", "null", "-"],
                    capture_output=True,
                    text=True,
                    check=True,
                    shell=False,
                )
                self.assertEqual(decode.stderr.strip(), "")
                print(
                    f"\n[Feature5] 120s -> 30s clip verified: "
                    f"range={top['start_seconds']}..{top['end_seconds']}s, "
                    f"dur={rendered['verified_duration_seconds']}s, "
                    f"res={rendered['resolution']}, vcodec={rendered['video_codec']}, "
                    f"acodec={rendered['audio_codec']}, size={rendered['file_size_bytes']} bytes, "
                    f"decode_errors=0"
                )
            finally:
                for k, v in zip(("data_dir", "chunks_dir", "clips_dir", "thumbnails_dir"), orig):
                    object.__setattr__(settings, k, v)


if __name__ == "__main__":
    unittest.main()
