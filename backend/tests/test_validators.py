"""Automated unit tests for ClipAgent AI validators and path safety."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend.validators import (
    ValidationError,
    resolve_confined_path,
    sanitize_filename,
    validate_clip_duration,
    validate_video_extension,
    validate_youtube_url,
)


class ValidatorTests(unittest.TestCase):
    def test_valid_youtube_urls(self) -> None:
        cases = [
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://youtu.be/dQw4w9WgXcQ?t=42",
            "https://youtube.com/shorts/dQw4w9WgXcQ",
            "https://m.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1234",
            "https://www.youtube.com/live/dQw4w9WgXcQ",
        ]
        for raw in cases:
            canonical, vid = validate_youtube_url(raw)
            self.assertEqual(vid, "dQw4w9WgXcQ")
            self.assertEqual(canonical, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_rejects_non_youtube_and_unsafe_urls(self) -> None:
        bad_urls = [
            "",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "http://127.0.0.1:8000/watch?v=dQw4w9WgXcQ",
            "http://localhost/watch?v=dQw4w9WgXcQ",
            "https://evil-example.com/watch?v=dQw4w9WgXcQ",
            "https://user:pass@youtube.com/watch?v=dQw4w9WgXcQ",
            "https://www.youtube.com/watch?v=short",
        ]
        for raw in bad_urls:
            with self.subTest(raw=raw):
                with self.assertRaises(ValidationError):
                    validate_youtube_url(raw)

    def test_sanitize_filename_handles_traversal_and_windows_reserved(self) -> None:
        self.assertEqual(sanitize_filename("../../evil/clip name!.mp4"), "clip_name_.mp4")
        self.assertTrue(sanitize_filename("CON.mp4").startswith("clip_"))
        self.assertEqual(validate_video_extension("recording.MP4"), ".mp4")
        with self.assertRaises(ValidationError):
            validate_video_extension("malware.exe")

    def test_resolve_confined_path_blocks_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "storage"
            base.mkdir()
            safe = resolve_confined_path(base, base / "video.mp4")
            self.assertTrue(safe.name == "video.mp4")
            with self.assertRaises(ValidationError):
                resolve_confined_path(base, base / ".." / "secret.txt")
            with self.assertRaises(ValidationError):
                resolve_confined_path(base, base)

    def test_validate_clip_duration(self) -> None:
        for dur in (15, 30, 45, 60):
            self.assertEqual(validate_clip_duration(dur), dur)
        with self.assertRaises(ValidationError):
            validate_clip_duration(25)


if __name__ == "__main__":
    unittest.main()
