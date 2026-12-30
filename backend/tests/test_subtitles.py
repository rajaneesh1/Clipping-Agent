"""Unit and real-FFmpeg integration tests for Feature 2: word-level safe-area subtitles & editability."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend import database
from backend.config import settings
from backend.services.highlight_pipeline import _collect_window_words
from backend.services.render_service import render_clip_to_vertical_mp4
from backend.services.subtitle_service import (
    CAPTION_FONT_SIZE,
    SAFE_MARGIN_BOTTOM,
    SAFE_MARGIN_LEFT,
    SAFE_MARGIN_RIGHT,
    build_ass_content,
    build_caption_cues,
    build_srt_content,
)


def _ffprobe_streams(path: Path) -> dict[str, object]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )
    info: dict[str, object] = {"vcodec": None, "acodec": None, "width": 0, "height": 0}
    for line in proc.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2 and parts[1] == "video":
            info["vcodec"] = parts[0]
            if len(parts) >= 4:
                info["width"] = int(parts[2])
                info["height"] = int(parts[3])
        elif len(parts) >= 2 and parts[1] == "audio":
            info["acodec"] = parts[0]
    return info


def _bright_pixel_rows(path: Path, timestamp_sec: float) -> tuple[int, list[int]]:
    """Return count and y-coordinates of bright subtitle pixels on a 270x480 grayscale frame."""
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
    raw = proc.stdout
    ys = []
    for y in range(480):
        row = raw[y * 270 : (y + 1) * 270]
        if any(px > 180 for px in row):
            ys.append(y * 4)  # scale back to 1920px height
    bright_count = sum(1 for px in raw if px > 180)
    return bright_count, ys


class WordLevelSubtitleTests(unittest.TestCase):
    def test_collect_window_words_normalizes_clip_relative_times(self) -> None:
        segments = [
            {
                "start_seconds": 8.0,
                "end_seconds": 14.0,
                "text": "skip this hello world clip",
                "words": [
                    {"word": "skip", "start": 8.0, "end": 8.5},
                    {"word": "this", "start": 8.6, "end": 9.2},
                    {"word": "hello", "start": 10.5, "end": 11.0},
                    {"word": "world", "start": 11.1, "end": 11.8},
                    {"word": "clip", "start": 12.2, "end": 13.5},
                ],
            }
        ]
        words = _collect_window_words(segments, start_seconds=10.0, end_seconds=13.0)
        self.assertEqual([w["word"] for w in words], ["hello", "world", "clip"])
        self.assertEqual(words[0]["start"], 0.5)
        self.assertEqual(words[0]["end"], 1.0)
        self.assertEqual(words[2]["end"], 3.0)

    def test_build_caption_cues_preserves_word_timestamps_on_spelling_edit(self) -> None:
        raw_words = [
            {"word": "bhai", "start": 1.0, "end": 1.4},
            {"word": "ye", "start": 1.45, "end": 1.7},
            {"word": "clip", "start": 1.8, "end": 2.3},
            {"word": "mast", "start": 2.4, "end": 2.9},
        ]
        cues, mode = build_caption_cues("Bhai yeh clip MAST", duration_seconds=4.0, word_timestamps=raw_words)
        self.assertEqual(mode, "word_timestamps")
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0]["start"], 1.0)
        self.assertEqual(cues[0]["end"], 2.9)
        self.assertEqual(cues[0]["text"], "Bhai yeh clip MAST")
        self.assertEqual([w["word"] for w in cues[0]["words"]], ["Bhai", "yeh", "clip", "MAST"])

        ass = build_ass_content(cues, duration_seconds=4.0)
        self.assertIn(f",{CAPTION_FONT_SIZE},", ass)
        self.assertIn(f",{SAFE_MARGIN_LEFT},{SAFE_MARGIN_RIGHT},{SAFE_MARGIN_BOTTOM},1", ass)
        self.assertIn(r"{\c&H0000E5FF&}Bhai{\c&H00FFFFFF&}", ass)
        self.assertIn("Dialogue: 1,0:00:01.00,0:00:01.45,Caption", ass)

        srt = build_srt_content(cues)
        self.assertIn("00:00:01,000 --> 00:00:02,900", srt)

    def test_build_caption_cues_keeps_spoken_span_when_word_count_changes(self) -> None:
        raw_words = [
            {"word": "one", "start": 1.2, "end": 1.8},
            {"word": "two", "start": 2.0, "end": 2.8},
        ]
        cues, mode = build_caption_cues("Edited longer subtitle sentence here", duration_seconds=5.0, word_timestamps=raw_words)
        self.assertEqual(mode, "estimated")
        self.assertAlmostEqual(cues[0]["start"], 1.2, places=2)
        self.assertAlmostEqual(cues[-1]["end"], 2.8, places=2)

    def test_build_caption_cues_clears_when_text_emptied(self) -> None:
        raw_words = [{"word": "hi", "start": 0.5, "end": 1.0}]
        cues, mode = build_caption_cues("   ", duration_seconds=3.0, word_timestamps=raw_words)
        self.assertEqual(cues, [])
        self.assertEqual(mode, "none")

    def test_sqlite_persists_and_updates_transcript_words(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orig_data, orig_db = settings.data_dir, settings.db_path
            object.__setattr__(settings, "data_dir", Path(tmp))
            object.__setattr__(settings, "db_path", Path(tmp) / "sub_test.sqlite3")
            try:
                database.init_db()
                vid = database.create_video(source_type="local", title="Sub Test")
                words = [{"word": "Namaste", "start": 0.2, "end": 0.8}, {"word": "doston", "start": 0.9, "end": 1.5}]
                clips = database.replace_video_clips(
                    vid["id"],
                    [
                        {
                            "title": "Intro",
                            "start_seconds": 0.0,
                            "end_seconds": 3.0,
                            "duration_seconds": 3.0,
                            "engagement_score": 80.0,
                            "transcript_excerpt": "Namaste doston",
                            "transcript_words": words,
                        }
                    ],
                    analysis_engine="test",
                    content_style="talking_head",
                    language_mode="hinglish",
                )
                self.assertEqual(clips[0]["transcript_words"], words)
                updated = database.update_clip(clips[0]["id"], transcript_excerpt="Namaste Dosto")
                assert updated is not None
                self.assertEqual(updated["transcript_excerpt"], "Namaste Dosto")
                self.assertEqual(updated["transcript_words"], words)
            finally:
                object.__setattr__(settings, "data_dir", orig_data)
                object.__setattr__(settings, "db_path", orig_db)

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"),
        "ffmpeg/ffprobe required for real subtitle burn-in test",
    )
    def test_real_ffmpeg_burns_word_synced_safe_area_subtitles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            orig = (settings.data_dir, settings.clips_dir, settings.thumbnails_dir)
            object.__setattr__(settings, "data_dir", tmp_path)
            object.__setattr__(settings, "clips_dir", tmp_path / "clips")
            object.__setattr__(settings, "thumbnails_dir", tmp_path / "thumbs")
            settings.clips_dir.mkdir(parents=True, exist_ok=True)
            settings.thumbnails_dir.mkdir(parents=True, exist_ok=True)
            try:
                src = tmp_path / "black_src.mp4"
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

                # Words start at t=1.2s, so t=0.4s MUST be completely dark (no captions yet)
                words = [
                    {"word": "HELLO", "start": 1.2, "end": 2.0},
                    {"word": "SHORTS", "start": 2.0, "end": 3.0},
                ]
                res = render_clip_to_vertical_mp4(
                    source_path=src,
                    clip={
                        "id": "f2_word_subs",
                        "start_seconds": 0.0,
                        "end_seconds": 4.0,
                        "transcript_excerpt": "HELLO SHORTS",
                        "transcript_words": words,
                    },
                    layout="smart_crop",
                    crop_x_override=0.5,
                    burn_subtitles=True,
                    include_hook=False,
                    dynamic_zoom=False,
                    hardware_mode="cpu",
                    has_audio=True,
                )
                out = Path(res["file_path"])
                info = _ffprobe_streams(out)
                self.assertEqual(res["subtitle_timing_mode"], "word_timestamps")
                self.assertEqual((info["width"], info["height"], info["vcodec"], info["acodec"]), (1080, 1920, "h264", "aac"))

                cnt_before, _ = _bright_pixel_rows(out, 0.4)
                cnt_during, ys_during = _bright_pixel_rows(out, 1.5)
                cnt_after, _ = _bright_pixel_rows(out, 3.6)
                print(
                    f"\n[Feature2] timing_mode={res['subtitle_timing_mode']}, "
                    f"bright_px t=0.4s:{cnt_before}, t=1.5s:{cnt_during}, t=3.6s:{cnt_after}, "
                    f"y_range=({min(ys_during) if ys_during else -1}..{max(ys_during) if ys_during else -1}), "
                    f"ffprobe={info}"
                )
                self.assertEqual(cnt_before, 0)
                self.assertGreater(cnt_during, 200)
                self.assertEqual(cnt_after, 0)
                # Safe bottom zone: captions must stay above bottom 320px (y <= 1600 on 1920px height)
                self.assertLessEqual(max(ys_during), 1600)
                self.assertGreaterEqual(min(ys_during), 1100)
            finally:
                for k, v in zip(("data_dir", "clips_dir", "thumbnails_dir"), orig):
                    object.__setattr__(settings, k, v)


if __name__ == "__main__":
    unittest.main()
