"""Strict end-to-end tests for mandatory subtitles, opening hooks, auto-repair, and frame visibility."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from backend import config as config_mod
from backend import database as db_mod
from backend.services import render_service, whisper_service
from backend.services.quality_validator import detect_speech_presence, verify_burned_overlay_in_mp4
from backend.services.subtitle_service import check_hook_subtitle_separation, validate_srt_file


def _make_spoken_source_video(out_path: Path, spoken_text: str, *, width: int = 1280, height: int = 720) -> None:
    """Create a real H.264/AAC video with actual synthesized English speech (FFmpeg libflite)."""
    cmd = [
        "ffmpeg",
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c=#243b55:s={width}x{height}:r=30:d=5",
        "-f",
        "lavfi",
        "-i",
        f"flite=text='{spoken_text}':voice=rms",
        "-shortest",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-ar",
        "48000",
        str(out_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, shell=False)
    if proc.returncode != 0 or not out_path.is_file():
        raise RuntimeError(f"Failed to synthesize spoken test video: {proc.stderr[-300:]}")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg/FFprobe required")
class MandatorySubtitlesAndHooksTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="clipagent_mandatory_"))
        self.src_mp4 = self.tmp_dir / "spoken_source.mp4"
        self.spoken_text = "Never ignore your audio levels. Clean English subtitles keep every viewer watching."
        _make_spoken_source_video(self.src_mp4, self.spoken_text)

        self.patched_settings = config_mod.Settings(data_dir=self.tmp_dir / "data")
        self.patches = [
            mock.patch.object(config_mod, "settings", self.patched_settings),
            mock.patch.object(db_mod, "settings", self.patched_settings),
            mock.patch.object(render_service, "settings", self.patched_settings),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_real_spoken_video_exports_visible_subtitles_and_auto_hook(self) -> None:
        """Clip with real English speech + transcript (empty hook) auto-repairs hook and burns visible text."""
        speech = detect_speech_presence(self.src_mp4, 0.0, 4.5)
        self.assertTrue(speech["has_audio_activity"], f"Expected active speech in flite video: {speech}")

        clip = {
            "id": "clip_mandatory_ok",
            "start_seconds": 0.0,
            "end_seconds": 4.5,
            "transcript_excerpt": self.spoken_text,
            "transcript_words": [],
            "hook_text": None,  # Intentionally empty -> must auto-repair from transcript!
        }

        res = render_service.render_clip_to_vertical_mp4(
            source_path=self.src_mp4,
            clip=clip,
            layout="smart_crop",
            burn_subtitles=True,
            include_hook=True,
            dynamic_zoom=False,
            hardware_mode="cpu",
            has_audio=True,
            trim_dead_air=False,
            language_mode="en",
            require_subtitles_and_hook=True,
        )

        out_mp4 = Path(res["file_path"])
        srt_path = Path(res["subtitle_path"])
        self.assertTrue(out_mp4.is_file())
        self.assertTrue(srt_path.is_file())
        self.assertEqual(res["resolution"], "1080x1920")
        self.assertEqual(res["video_codec"], "h264")
        self.assertEqual(res["audio_codec"], "aac")
        self.assertGreater(res["cue_count"], 0)
        self.assertTrue(res["has_hook"])
        self.assertTrue(res["repaired_hook_text"], "Expected missing hook_text to be auto-repaired from transcript")

        # Validate SRT strictly
        srt_check = validate_srt_file(srt_path, res["verified_duration_seconds"])
        self.assertTrue(srt_check["valid"], f"SRT invalid: {srt_check}")

        # Verify REAL pixel visibility inside the decoded MP4 frames (VLC subtitles OFF simulation)
        overlay = res["overlay_verification"]
        self.assertTrue(overlay["subtitle_visible"], f"Subtitles NOT visible in rendered MP4 frame: {overlay}")
        self.assertGreater(overlay["subtitle_bright_pixels"], 500, f"Too few white subtitle pixels: {overlay}")
        self.assertTrue(overlay["hook_visible"], f"Opening hook NOT visible in rendered MP4 frame: {overlay}")
        self.assertGreater(overlay["hook_bright_pixels"], 500, f"Too few white hook pixels: {overlay}")

        # Confirm zero fatal failures in quality report
        qr = res["quality_report"]
        self.assertTrue(qr["passed"], f"Quality report failed: {qr}")
        statuses = {c["key"]: c["status"] for c in qr["checks"]}
        self.assertEqual(statuses.get("speech_transcription"), "pass")
        self.assertEqual(statuses.get("subtitle_presence"), "pass")
        self.assertEqual(statuses.get("opening_hook"), "pass")
        self.assertEqual(statuses.get("aspect_ratio"), "pass")
        self.assertEqual(statuses.get("audio_sync"), "pass")

    def test_speech_clip_without_transcript_strictly_fails_when_whisper_missing(self) -> None:
        """Must NEVER silently export a subtitle-free MP4 when speech exists and faster-whisper is missing."""
        clip = {
            "id": "clip_mandatory_fail",
            "start_seconds": 0.0,
            "end_seconds": 4.5,
            "transcript_excerpt": "",
            "transcript_words": [],
            "hook_text": None,
        }
        with mock.patch.object(render_service, "is_whisper_installed", return_value=False):
            with self.assertRaises(RuntimeError) as ctx:
                render_service.render_clip_to_vertical_mp4(
                    source_path=self.src_mp4,
                    clip=clip,
                    layout="smart_crop",
                    burn_subtitles=True,
                    include_hook=True,
                    dynamic_zoom=False,
                    hardware_mode="cpu",
                    has_audio=True,
                    trim_dead_air=False,
                    require_subtitles_and_hook=True,
                )
        msg = str(ctx.exception)
        self.assertIn("Mandatory subtitle validation FAILED", msg)
        self.assertIn("faster-whisper", msg)
        self.assertFalse((self.patched_settings.clips_dir / "clip_mandatory_fail.mp4").exists())

    def test_cuda_failure_falls_back_to_cpu_and_vad_empty_retries(self) -> None:
        """Unit test CUDA->CPU int8 fallback and VAD-off retry when VAD returns 0 segments."""
        calls: list[dict[str, object]] = []

        class FakeSeg:
            start = 0.2
            end = 1.8
            text = "Hello world from CPU fallback."
            words = [
                types.SimpleNamespace(word="Hello", start=0.2, end=0.7),
                types.SimpleNamespace(word="world", start=0.7, end=1.2),
            ]

        class FakeModel:
            def __init__(self, model_size: str, device: str, compute_type: str) -> None:
                calls.append({"init": (model_size, device, compute_type)})
                if device == "cuda":
                    raise RuntimeError("libcudnn_ops_infer64_8.dll not found")

            def transcribe(self, path: str, **kwargs: object):
                calls.append({"vad_filter": kwargs.get("vad_filter"), "task": kwargs.get("task")})
                if kwargs.get("vad_filter"):
                    return iter([]), types.SimpleNamespace(language="en")
                return iter([FakeSeg()]), types.SimpleNamespace(language="en")

        fake_fw = types.SimpleNamespace(WhisperModel=FakeModel)
        with (
            mock.patch.dict(sys.modules, {"faster_whisper": fake_fw}),
            mock.patch.object(whisper_service, "is_whisper_installed", return_value=True),
        ):
            tx = whisper_service.transcribe_clip_audio_window(
                self.src_mp4,
                0.0,
                3.0,
                model_size="small",
                hardware_mode="nvidia_cuda",
                compute_type="int8_float16",
                language_mode="en",
            )

        self.assertEqual(tx["device_used"], "cpu")
        self.assertEqual(tx["compute_type"], "int8")
        self.assertIsNotNone(tx["fallback_warning"])
        self.assertTrue(tx["retried_without_vad"])
        self.assertEqual(tx["task_used"], "translate")
        self.assertIn("Hello world from CPU fallback", tx["transcript_excerpt"])
        # Verified CUDA was tried first, then CPU, and VAD=True was tried before VAD=False
        self.assertEqual(calls[0]["init"], ("small", "cuda", "int8_float16"))
        self.assertEqual(calls[1]["init"], ("small", "cpu", "int8"))
        self.assertEqual(calls[2]["vad_filter"], True)
        self.assertEqual(calls[3]["vad_filter"], False)

    def test_auto_repair_transcribes_window_when_clip_transcript_empty(self) -> None:
        """Render pipeline auto-extracts audio + transcribes when transcript is empty and Whisper works."""
        fake_tx = {
            "transcript_excerpt": self.spoken_text,
            "transcript_words": [
                {"word": "Never", "start": 0.1, "end": 0.5},
                {"word": "ignore", "start": 0.5, "end": 0.9},
                {"word": "audio", "start": 0.9, "end": 1.4},
                {"word": "levels.", "start": 1.4, "end": 1.9},
            ],
            "segment_count": 1,
            "detected_languages": ["en"],
            "device_used": "cpu",
            "compute_type": "int8",
            "model_size": "small",
            "task_used": "translate",
            "fallback_warning": None,
            "retried_without_vad": False,
        }
        clip = {
            "id": "clip_autorepair_tx",
            "start_seconds": 0.0,
            "end_seconds": 4.5,
            "transcript_excerpt": "",
            "transcript_words": [],
            "hook_text": None,
        }
        with (
            mock.patch.object(render_service, "is_whisper_installed", return_value=True),
            mock.patch.object(render_service, "transcribe_clip_audio_window", return_value=fake_tx) as tx_mock,
        ):
            res = render_service.render_clip_to_vertical_mp4(
                source_path=self.src_mp4,
                clip=clip,
                layout="smart_crop",
                burn_subtitles=True,
                include_hook=True,
                dynamic_zoom=False,
                hardware_mode="cpu",
                has_audio=True,
                trim_dead_air=False,
                require_subtitles_and_hook=True,
            )

        tx_mock.assert_called_once()
        self.assertEqual(res["repaired_transcript_excerpt"], self.spoken_text)
        self.assertTrue(res["repaired_hook_text"])
        self.assertTrue(res["overlay_verification"]["subtitle_visible"])
        self.assertTrue(res["overlay_verification"]["hook_visible"])

    def test_validate_srt_rejects_broken_files_and_hook_band_never_overlaps(self) -> None:
        bad_empty = self.tmp_dir / "empty.srt"
        bad_empty.write_text("", encoding="utf-8")
        self.assertFalse(validate_srt_file(bad_empty, 5.0)["valid"])

        bad_order = self.tmp_dir / "bad_order.srt"
        bad_order.write_text(
            "1\n00:00:02,000 --> 00:00:01,000\nWrong order\n",
            encoding="utf-8",
        )
        self.assertFalse(validate_srt_file(bad_order, 5.0)["valid"])

        bad_over = self.tmp_dir / "over.srt"
        bad_over.write_text(
            "1\n00:00:01,000 --> 00:00:12,000\nPast clip end\n",
            encoding="utf-8",
        )
        self.assertFalse(validate_srt_file(bad_over, 4.0)["valid"])

        good = self.tmp_dir / "good.srt"
        good.write_text(
            "1\n00:00:00,100 --> 00:00:01,800\nHello world\n\n"
            "2\n00:00:01,800 --> 00:00:03,600\nSubtitles work\n",
            encoding="utf-8",
        )
        check = validate_srt_file(good, 4.0)
        self.assertTrue(check["valid"])
        self.assertEqual(check["cue_count"], 2)

        sep = check_hook_subtitle_separation(1920)
        self.assertFalse(sep["overlaps"], f"Hook and subtitle bands overlap: {sep}")
        self.assertGreater(sep["gap_px"], 400)

    def test_overlay_pixel_detector_catches_missing_text_in_clean_mp4(self) -> None:
        """Negative control: an un-subtitled MP4 MUST fail verify_burned_overlay_in_mp4."""
        clean_vertical = self.tmp_dir / "clean_no_text.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                "0",
                "-t",
                "3",
                "-i",
                str(self.src_mp4),
                "-vf",
                "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-an",
                str(clean_vertical),
            ],
            check=True,
            shell=False,
        )
        res = verify_burned_overlay_in_mp4(
            clean_vertical,
            source_path=self.src_mp4,
            source_start_seconds=0.0,
            baseline_filter="scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1",
            check_subtitle=True,
            subtitle_sample_time=1.0,
            check_hook=True,
            hook_sample_time=0.6,
        )
        self.assertFalse(res["subtitle_visible"], f"Clean MP4 falsely passed subtitle check: {res}")
        self.assertFalse(res["hook_visible"], f"Clean MP4 falsely passed hook check: {res}")


if __name__ == "__main__":
    unittest.main()
