"""Memory-safe visual scene-change detection using FFmpeg scdet filter.

Never loads raw uncompressed video frames into Python RAM, keeping 4+ hour
recordings safe on laptops like the Acer Nitro V15.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any


SCENE_TIME_RE = re.compile(r"lavfi\.scd\.time:\s*(\d+(?:\.\d+)?)")
SCENE_SCORE_RE = re.compile(r"lavfi\.scd\.score:\s*(\d+(?:\.\d+)?)")


def detect_scene_changes(
    video_path: Path,
    duration_seconds: float | None = None,
    threshold: float = 10.0,
    max_scan_seconds: float = 1800.0,
    start_offset: float = 0.0,
) -> list[dict[str, float]]:
    """Run FFmpeg scdet filter to collect scene-change timestamps and scores."""
    if not shutil.which("ffmpeg") or not video_path.is_file():
        return []

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "info"]
    if start_offset > 0:
        cmd.extend(["-ss", f"{start_offset:.2f}"])
    if duration_seconds is not None:
        scan_len = min(duration_seconds, max_scan_seconds)
        if scan_len > 0:
            cmd.extend(["-t", f"{scan_len:.2f}"])
    else:
        cmd.extend(["-t", f"{max_scan_seconds:.2f}"])

    # Downscale to 160px wide for ultra-fast CPU scene detection
    vf = f"scale=160:-2,scdet=threshold={threshold:.1f},metadata=print"
    cmd.extend(["-i", str(video_path), "-vf", vf, "-an", "-f", "null", "-"])

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300, shell=False)
    except Exception:
        return []

    output = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    events: list[dict[str, float]] = []
    pending_time: float | None = None

    for line in output.splitlines():
        t_match = SCENE_TIME_RE.search(line)
        if t_match:
            pending_time = float(t_match.group(1))
            continue
        s_match = SCENE_SCORE_RE.search(line)
        if s_match and pending_time is not None:
            score = float(s_match.group(1))
            events.append(
                {
                    "time_seconds": round(start_offset + pending_time, 2),
                    "score": round(min(100.0, score), 1),
                }
            )
            pending_time = None

    return events


def summarize_window_scenes(
    scene_events: list[dict[str, float]],
    start_seconds: float,
    end_seconds: float,
) -> dict[str, Any]:
    """Compute scene-cut count and visual dynamics score (0..100) for a window."""
    in_window = [e for e in scene_events if start_seconds <= e["time_seconds"] < end_seconds]
    if not in_window:
        return {"cut_count": 0, "visual_score": 15.0}

    duration = max(1.0, end_seconds - start_seconds)
    cuts_per_min = (len(in_window) / duration) * 60.0
    avg_strength = sum(e["score"] for e in in_window) / len(in_window)
    # Talking head videos typically have moderate cuts; cap smoothly at 100
    score = min(100.0, 20.0 + (min(cuts_per_min, 20.0) / 20.0) * 55.0 + min(avg_strength, 40.0) * 0.6)
    return {
        "cut_count": len(in_window),
        "visual_score": round(score, 1),
    }
