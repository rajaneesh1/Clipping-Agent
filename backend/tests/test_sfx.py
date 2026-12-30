"""Tests for Feature 4: local licensed sound effects validation, CRUD, placement, and sidechain ducking."""

from __future__ import annotations

import array
import json
import math
import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

from backend.config import settings
from backend.database import (
    create_sfx_asset,
    create_video,
    delete_sfx_asset,
    get_clip,
    get_sfx_asset,
    init_db,
    list_sfx_assets,
    replace_video_clips,
    update_clip,
)
from backend.services.render_service import render_clip_to_vertical_mp4
from backend.validators import ValidationError, validate_sfx_extension


def _wav_rms(wav_path: Path, start_sec: float, end_sec: float) -> float:
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        i0 = max(0, int(start_sec * sr))
        i1 = max(i0 + 1, int(end_sec * sr))
        wf.setpos(min(i0, wf.getnframes()))
        raw = wf.readframes(i1 - i0)
    samples = array.array("h")
    samples.frombytes(raw)
    if not samples:
        return 0.0
    total_sq = sum(float(s) * float(s) for s in samples[:: max(1, ch)])
    count = max(1, len(samples[:: max(1, ch)]))
    return math.sqrt(total_sq / count)


def _extract_wav(media_path: Path, out_wav: Path, af: str | None = None) -> None:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(media_path)]
    if af:
        cmd.extend(["-af", af])
    cmd.extend(["-ac", "1", "-ar", "16000", "-f", "wav", str(out_wav)])
    subprocess.run(cmd, check=True, shell=False)


class SoundEffectsValidationAndCrudTests(unittest.TestCase):
    def test_validate_sfx_extension(self) -> None:
        for ext in (".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac"):
            self.assertEqual(validate_sfx_extension(f"whoosh{ext}"), ext)
        for bad in ("script.exe", "video.mp4", "notes.txt", "noext"):
            with self.assertRaises(ValidationError):
                validate_sfx_extension(bad)

    def test_sqlite_sfx_crud_and_clip_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            orig_db = settings.db_path
            orig_data = settings.data_dir
            object.__setattr__(settings, "data_dir", tmp_path)
            object.__setattr__(settings, "db_path", tmp_path / "test_sfx.db")
            try:
                init_db()
                sfx_file = tmp_path / "sfx_test01.wav"
                sfx_file.write_bytes(b"RIFF")
                created = create_sfx_asset(
                    asset_id="sfx_test01",
                    name="Whoosh Hit",
                    original_filename="whoosh_hit.wav",
                    file_path=str(sfx_file),
                    duration_seconds=1.2,
                    file_size_bytes=4,
                )
                self.assertEqual(created["id"], "sfx_test01")
                self.assertEqual(len(list_sfx_assets()), 1)
                self.assertIsNotNone(get_sfx_asset("sfx_test01"))

                create_video(
                    video_id="vid_sfx_01",
                    source_type="local",
                    title="SFX Clip Source",
                    target_clip_duration=30,
                )
                created_clips = replace_video_clips(
                    "vid_sfx_01",
                    [
                        {
                            "title": "Test Clip",
                            "start_seconds": 0.0,
                            "end_seconds": 4.0,
                            "duration_seconds": 4.0,
                            "engagement_score": 80,
                            "transcript_excerpt": "hello world",
                        }
                    ],
                    analysis_engine="signal_fallback",
                    content_style="talking_head",
                    language_mode="en",
                )
                clip_id = created_clips[0]["id"]
                placed = [{"asset_id": "sfx_test01", "name": "Whoosh Hit", "start_seconds": 1.5, "volume": 0.65}]
                updated = update_clip(clip_id, sound_effects_json=json.dumps(placed))
                self.assertIsNotNone(updated)
                reloaded = get_clip(clip_id)
                self.assertIsNotNone(reloaded)
                self.assertEqual(reloaded["sound_effects"], placed)

                self.assertTrue(delete_sfx_asset("sfx_test01"))
                self.assertIsNone(get_sfx_asset("sfx_test01"))
                self.assertEqual(list_sfx_assets(), [])
            finally:
                object.__setattr__(settings, "db_path", orig_db)
                object.__setattr__(settings, "data_dir", orig_data)


@unittest.skipUnless(
    shutil.which("ffmpeg") and shutil.which("ffprobe"),
    "ffmpeg/ffprobe required for SFX audio mixing tests",
)
class SoundEffectsRenderTests(unittest.TestCase):
    def test_delayed_sfx_is_audible_on_silent_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            orig = (settings.data_dir, settings.clips_dir, settings.thumbnails_dir)
            object.__setattr__(settings, "data_dir", tmp_path)
            object.__setattr__(settings, "clips_dir", tmp_path / "clips")
            object.__setattr__(settings, "thumbnails_dir", tmp_path / "thumbs")
            try:
                src = tmp_path / "silent_4s.mp4"
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=navy:s=640x360:d=4:r=24",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                        str(src),
                    ],
                    check=True,
                    shell=False,
                )
                sfx = tmp_path / "chime_1000hz.wav"
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "sine=frequency=1000:duration=1.2",
                        str(sfx),
                    ],
                    check=True,
                    shell=False,
                )
                rendered = render_clip_to_vertical_mp4(
                    source_path=src,
                    clip={"id": "clip_sfx_delay", "start_seconds": 0.0, "end_seconds": 4.0},
                    layout="smart_crop",
                    crop_x_override=0.5,
                    burn_subtitles=False,
                    include_hook=False,
                    dynamic_zoom=False,
                    hardware_mode="cpu",
                    has_audio=False,
                    sound_effects=[{"file_path": str(sfx), "start_seconds": 1.5, "volume": 0.8, "name": "Chime"}],
                )
                self.assertEqual(rendered["resolution"], "1080x1920")
                self.assertEqual(rendered["video_codec"], "h264")
                self.assertEqual(rendered["audio_codec"], "aac")
                self.assertEqual(rendered["sfx_count"], 1)

                out_wav = tmp_path / "out_delay.wav"
                _extract_wav(Path(rendered["file_path"]), out_wav)
                rms_before = _wav_rms(out_wav, 0.2, 1.1)
                rms_during = _wav_rms(out_wav, 1.6, 2.5)
                self.assertLess(rms_before, 50.0)
                self.assertGreater(rms_during, 1500.0)
                print(
                    f"\n[Feature4] delayed SFX on silent video: "
                    f"rms_before={rms_before:.1f}, rms_during={rms_during:.1f}, "
                    f"res={rendered['resolution']}, codec={rendered['video_codec']}/{rendered['audio_codec']}"
                )
            finally:
                for k, v in zip(("data_dir", "clips_dir", "thumbnails_dir"), orig):
                    object.__setattr__(settings, k, v)

    def test_sfx_ducks_under_speech_audio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            orig = (settings.data_dir, settings.clips_dir, settings.thumbnails_dir)
            object.__setattr__(settings, "data_dir", tmp_path)
            object.__setattr__(settings, "clips_dir", tmp_path / "clips")
            object.__setattr__(settings, "thumbnails_dir", tmp_path / "thumbs")
            try:
                # Speech-like 440 Hz tone from 0..1.5s, silence from 1.5..3.6s
                src = tmp_path / "speech_gap.mp4"
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=black:s=640x360:d=3.6:r=24",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
                        "-filter_complex", "[1:a]volume=0.8,apad=whole_dur=3.6,atrim=0:3.6[a]",
                        "-map", "0:v", "-map", "[a]",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "128k",
                        str(src),
                    ],
                    check=True,
                    shell=False,
                )
                # Continuous 2400 Hz SFX across the full clip so ducking during 0..1.5s is measurable
                sfx = tmp_path / "sfx_2400hz.wav"
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "sine=frequency=2400:duration=3.6",
                        str(sfx),
                    ],
                    check=True,
                    shell=False,
                )
                rendered = render_clip_to_vertical_mp4(
                    source_path=src,
                    clip={"id": "clip_sfx_duck", "start_seconds": 0.0, "end_seconds": 3.6},
                    layout="smart_crop",
                    crop_x_override=0.5,
                    burn_subtitles=False,
                    include_hook=False,
                    dynamic_zoom=False,
                    hardware_mode="cpu",
                    has_audio=True,
                    sound_effects=[{"file_path": str(sfx), "start_seconds": 0.0, "volume": 0.8, "name": "Bed"}],
                )
                self.assertEqual(rendered["resolution"], "1080x1920")
                self.assertEqual(rendered["video_codec"], "h264")
                self.assertEqual(rendered["audio_codec"], "aac")
                self.assertEqual(rendered["sfx_count"], 1)

                decode = subprocess.run(
                    ["ffmpeg", "-nostdin", "-v", "error", "-i", rendered["file_path"], "-f", "null", "-"],
                    capture_output=True,
                    text=True,
                    check=True,
                    shell=False,
                )
                self.assertEqual(decode.stderr.strip(), "")

                band_wav = tmp_path / "sfx_band.wav"
                _extract_wav(
                    Path(rendered["file_path"]),
                    band_wav,
                    af="bandpass=f=2400:width_type=h:w=250",
                )
                rms_under_speech = _wav_rms(band_wav, 0.3, 1.3)
                rms_in_silence = _wav_rms(band_wav, 2.1, 3.2)
                self.assertGreater(rms_in_silence, rms_under_speech * 1.8)
                print(
                    f"\n[Feature4] sidechain ducking verified: "
                    f"sfx_rms_under_speech={rms_under_speech:.1f}, sfx_rms_in_silence={rms_in_silence:.1f}, "
                    f"ratio={rms_in_silence / max(1.0, rms_under_speech):.2f}x, decode_errors=0"
                )
            finally:
                for k, v in zip(("data_dir", "clips_dir", "thumbnails_dir"), orig):
                    object.__setattr__(settings, k, v)

    def test_missing_sfx_file_raises_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            orig = (settings.data_dir, settings.clips_dir, settings.thumbnails_dir)
            object.__setattr__(settings, "data_dir", tmp_path)
            object.__setattr__(settings, "clips_dir", tmp_path / "clips")
            object.__setattr__(settings, "thumbnails_dir", tmp_path / "thumbs")
            try:
                src = tmp_path / "tiny.mp4"
                src.write_bytes(b"placeholder")
                with self.assertRaises(FileNotFoundError) as ctx:
                    render_clip_to_vertical_mp4(
                        source_path=src,
                        clip={"id": "clip_missing_sfx", "start_seconds": 0.0, "end_seconds": 2.0},
                        sound_effects=[
                            {"file_path": str(tmp_path / "nope.wav"), "start_seconds": 0.0, "volume": 0.5, "name": "Nope"}
                        ],
                    )
                self.assertIn("Nope", str(ctx.exception))
            finally:
                for k, v in zip(("data_dir", "clips_dir", "thumbnails_dir"), orig):
                    object.__setattr__(settings, k, v)


if __name__ == "__main__":
    unittest.main()
