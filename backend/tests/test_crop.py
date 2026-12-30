"""Unit and real-FFmpeg integration tests for Feature 1: smart 9:16 crop tracking & manual override."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend.config import settings
from backend.services.crop_service import (
    build_crop_x_expression,
    detect_crop_keyframes,
    smooth_crop_keyframes,
)
from backend.services.render_service import render_clip_to_vertical_mp4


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


def _mean_frame_luma(path: Path, timestamp_sec: float = 0.5) -> float:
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
            "scale=64:64,format=gray",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
        shell=False,
    )
    raw = proc.stdout
    return sum(raw) / max(1, len(raw))


class CropMathTests(unittest.TestCase):
    def test_smooth_crop_keyframes_clamps_speed_and_decimates(self) -> None:
        raw = [(float(i) * 0.5, 0.0 if i < 2 else 1.0) for i in range(25)]
        smoothed = smooth_crop_keyframes(raw, alpha=0.28, max_speed_per_sec=0.22, max_keyframes=10)
        self.assertLessEqual(len(smoothed), 10)
        self.assertEqual(smoothed[0]["t"], 0.0)
        self.assertAlmostEqual(smoothed[0]["x_norm"], 0.0, places=4)
        self.assertGreater(smoothed[-1]["x_norm"], 0.5)
        for prev, curr in zip(smoothed, smoothed[1:]):
            dt = max(0.05, curr["t"] - prev["t"])
            speed = abs(curr["x_norm"] - prev["x_norm"]) / dt
            self.assertLessEqual(speed, 0.225)

    def test_build_crop_x_expression_modes(self) -> None:
        self.assertEqual(build_crop_x_expression(manual_crop_x=0.0), "clip((iw-ow)*0.0000,0,iw-ow)")
        self.assertEqual(build_crop_x_expression(manual_crop_x=0.5), "clip((iw-ow)*0.5000,0,iw-ow)")
        self.assertEqual(build_crop_x_expression(manual_crop_x=1.25), "clip((iw-ow)*1.0000,0,iw-ow)")
        self.assertEqual(
            build_crop_x_expression([{"t": 0.0, "x_norm": 0.3}]),
            "clip((iw-ow)*0.3000,0,iw-ow)",
        )
        # Negligible change collapses to static average
        self.assertEqual(
            build_crop_x_expression([{"t": 0.0, "x_norm": 0.40}, {"t": 2.0, "x_norm": 0.41}]),
            "clip((iw-ow)*0.4050,0,iw-ow)",
        )
        # Significant movement creates piecewise-linear if(lt(t,...)) expression
        expr = build_crop_x_expression([
            {"t": 0.0, "x_norm": 0.10},
            {"t": 2.0, "x_norm": 0.50},
            {"t": 4.0, "x_norm": 0.90},
        ])
        self.assertIn("if(lt(t,", expr)
        self.assertTrue(expr.startswith("clip((iw-ow)*("))
        self.assertTrue(expr.endswith("),0,iw-ow)"))


@unittest.skipUnless(
    shutil.which("ffmpeg") and shutil.which("ffprobe"),
    "ffmpeg/ffprobe required for Feature 1 real crop integration tests",
)
class CropIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self._orig_data = settings.data_dir
        self._orig_clips = settings.clips_dir
        self._orig_thumbs = settings.thumbnails_dir
        object.__setattr__(settings, "data_dir", self.tmp_path)
        object.__setattr__(settings, "clips_dir", self.tmp_path / "clips")
        object.__setattr__(settings, "thumbnails_dir", self.tmp_path / "thumbnails")
        settings.clips_dir.mkdir(parents=True, exist_ok=True)
        settings.thumbnails_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        object.__setattr__(settings, "data_dir", self._orig_data)
        object.__setattr__(settings, "clips_dir", self._orig_clips)
        object.__setattr__(settings, "thumbnails_dir", self._orig_thumbs)
        self._tmp.cleanup()

    def test_motion_tracking_follows_moving_box_left_to_right_and_renders(self) -> None:
        src = self.tmp_path / "moving_box.mp4"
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
                "color=c=white:s=90x180:d=4:r=24",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=4",
                "-filter_complex",
                "[0:v][1:v]overlay=x='40+120*t':y=90:shortest=1[v]",
                "-map",
                "[v]",
                "-map",
                "2:a",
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

        track = detect_crop_keyframes(src, 0.0, 4.0)
        kfs = track["keyframes"]
        print(f"\n[Feature1] detect_crop_keyframes -> mode={track['mode_used']}, motion_hits={track['motion_hits']}, keyframes={kfs}")
        self.assertEqual(track["mode_used"], "motion_track")
        self.assertGreaterEqual(len(kfs), 2)
        self.assertGreater(kfs[-1]["x_norm"], kfs[0]["x_norm"] + 0.15)

        res_auto = render_clip_to_vertical_mp4(
            source_path=src,
            clip={"id": "f1_auto_motion", "start_seconds": 0.0, "end_seconds": 4.0, "transcript_excerpt": ""},
            layout="smart_crop",
            crop_x_override=None,
            burn_subtitles=False,
            include_hook=False,
            dynamic_zoom=False,
            hardware_mode="cpu",
            has_audio=True,
        )
        info_auto = _ffprobe_streams(Path(res_auto["file_path"]))
        print(f"[Feature1] auto_motion render -> mode={res_auto['tracking_mode']}, kfs={res_auto['crop_keyframes_count']}, ffprobe={info_auto}")
        self.assertEqual(res_auto["tracking_mode"], "motion_track")
        self.assertEqual((info_auto["width"], info_auto["height"], info_auto["vcodec"], info_auto["acodec"]), (1080, 1920, "h264", "aac"))

        res_blur = render_clip_to_vertical_mp4(
            source_path=src,
            clip={"id": "f1_blur_fit", "start_seconds": 0.0, "end_seconds": 4.0, "transcript_excerpt": ""},
            layout="blur_fit",
            burn_subtitles=False,
            include_hook=False,
            dynamic_zoom=False,
            hardware_mode="cpu",
            has_audio=True,
        )
        info_blur = _ffprobe_streams(Path(res_blur["file_path"]))
        print(f"[Feature1] blur_fit render -> mode={res_blur['tracking_mode']}, ffprobe={info_blur}")
        self.assertEqual(res_blur["tracking_mode"], "blur_fit")
        self.assertEqual((info_blur["width"], info_blur["height"], info_blur["vcodec"], info_blur["acodec"]), (1080, 1920, "h264", "aac"))

    def test_manual_crop_override_shifts_horizontal_frame(self) -> None:
        src = self.tmp_path / "split_luma.mp4"
        # Left half white, right half dark grey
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
                "color=c=0x111111:s=640x360:d=2:r=24",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=523:duration=2",
                "-vf",
                "drawbox=x=0:y=0:w=220:h=360:color=white:t=fill",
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

        res_left = render_clip_to_vertical_mp4(
            source_path=src,
            clip={"id": "f1_manual_left", "start_seconds": 0.0, "end_seconds": 2.0, "transcript_excerpt": ""},
            layout="smart_crop",
            crop_x_override=0.05,
            burn_subtitles=False,
            include_hook=False,
            dynamic_zoom=False,
            hardware_mode="cpu",
            has_audio=True,
        )
        res_right = render_clip_to_vertical_mp4(
            source_path=src,
            clip={"id": "f1_manual_right", "start_seconds": 0.0, "end_seconds": 2.0, "transcript_excerpt": ""},
            layout="smart_crop",
            crop_x_override=0.95,
            burn_subtitles=False,
            include_hook=False,
            dynamic_zoom=False,
            hardware_mode="cpu",
            has_audio=True,
        )

        info_l = _ffprobe_streams(Path(res_left["file_path"]))
        info_r = _ffprobe_streams(Path(res_right["file_path"]))
        luma_l = _mean_frame_luma(Path(res_left["file_path"]), 0.5)
        luma_r = _mean_frame_luma(Path(res_right["file_path"]), 0.5)
        print(f"[Feature1] manual_left -> mode={res_left['tracking_mode']}, luma={luma_l:.1f}, ffprobe={info_l}")
        print(f"[Feature1] manual_right -> mode={res_right['tracking_mode']}, luma={luma_r:.1f}, ffprobe={info_r}")

        self.assertEqual(res_left["tracking_mode"], "manual_override")
        self.assertEqual(res_right["tracking_mode"], "manual_override")
        self.assertEqual((info_l["width"], info_l["height"], info_l["vcodec"], info_l["acodec"]), (1080, 1920, "h264", "aac"))
        self.assertEqual((info_r["width"], info_r["height"], info_r["vcodec"], info_r["acodec"]), (1080, 1920, "h264", "aac"))
        self.assertGreater(luma_l - luma_r, 120.0)


if __name__ == "__main__":
    unittest.main()
