"""Smart 9:16 crop tracking with smooth panning, face detection, motion fallback, and manual override.

Uses only free local tools:
- If OpenCV (`cv2`) is installed: detects largest frontal face via Haar cascade per sampled frame,
  falling back to horizontal motion-energy centroid when no face is visible.
- If OpenCV is not installed: uses FFmpeg rawvideo grayscale sampling (pure Python stdlib, zero
  extra dependencies) to compute the horizontal motion-energy centroid across time.
- Applies exponential smoothing + max pan-speed clamping so the crop window glides smoothly.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

SAMPLE_W = 96
SAMPLE_H = 54


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def smooth_crop_keyframes(
    raw_samples: list[tuple[float, float]],
    *,
    alpha: float = 0.28,
    max_speed_per_sec: float = 0.22,
    max_keyframes: int = 10,
) -> list[dict[str, float]]:
    """Smooth raw (t, x_norm) samples with EMA + velocity clamp and decimate cleanly."""
    if not raw_samples:
        return [{"t": 0.0, "x_norm": 0.5}]

    ordered = sorted(((float(t), _clamp01(x)) for t, x in raw_samples), key=lambda p: p[0])
    smoothed: list[tuple[float, float]] = []
    cur_x = ordered[0][1]
    prev_t = ordered[0][0]
    smoothed.append((prev_t, cur_x))

    for t, target_x in ordered[1:]:
        dt = max(0.05, t - prev_t)
        ema_x = cur_x + alpha * (target_x - cur_x)
        max_delta = max_speed_per_sec * dt
        step = max(-max_delta, min(max_delta, ema_x - cur_x))
        cur_x = _clamp01(cur_x + step)
        smoothed.append((t, cur_x))
        prev_t = t

    if len(smoothed) <= max_keyframes:
        return [{"t": round(t, 2), "x_norm": round(x, 4)} for t, x in smoothed]

    # Evenly decimate while always preserving first and last keyframe
    last_idx = len(smoothed) - 1
    indices = sorted({round(i * last_idx / (max_keyframes - 1)) for i in range(max_keyframes)})
    return [{"t": round(smoothed[i][0], 2), "x_norm": round(smoothed[i][1], 4)} for i in indices]


def _motion_centroid_from_gray(prev: bytes, curr: bytes, width: int, height: int) -> float | None:
    """Compute horizontal centroid of frame-difference motion energy (0.0=left .. 1.0=right)."""
    if len(prev) != len(curr) or len(curr) != width * height:
        return None
    weighted_sum = 0.0
    total_energy = 0.0
    for y in range(height):
        row_off = y * width
        for x in range(width):
            diff = abs(curr[row_off + x] - prev[row_off + x])
            # Ignore faint compression noise
            if diff >= 14:
                e = float(diff)
                weighted_sum += e * x
                total_energy += e
    # Require meaningful motion across the frame before shifting the crop
    min_energy = width * height * 0.45
    if total_energy < min_energy:
        return None
    return _clamp01((weighted_sum / total_energy) / max(1, width - 1))


def _sample_with_opencv(
    source_path: Path,
    start_seconds: float,
    duration_seconds: float,
    sample_fps: float,
) -> dict[str, Any] | None:
    """Detect faces (with motion centroid fallback) using OpenCV Haar cascade if installed."""
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
    except ImportError:
        return None

    cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    face_cascade = cv2.CascadeClassifier(str(cascade_path)) if cascade_path.is_file() else None
    if face_cascade is not None and face_cascade.empty():
        face_cascade = None

    cap = cv2.VideoCapture(str(source_path))
    if not cap.isOpened():
        return None

    samples: list[tuple[float, float]] = []
    face_hits = 0
    motion_hits = 0
    prev_small = None

    try:
        step_sec = 1.0 / max(0.5, sample_fps)
        max_samples = min(60, max(2, int(duration_seconds / step_sec) + 1))
        for i in range(max_samples):
            rel_t = min(duration_seconds, i * step_sec)
            cap.set(cv2.CAP_PROP_POS_MSEC, (start_seconds + rel_t) * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue

            h, w = frame.shape[:2]
            if w <= 0 or h <= 0:
                continue

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            chosen_x: float | None = None

            if face_cascade is not None:
                faces = face_cascade.detectMultiScale(
                    gray,
                    scaleFactor=1.15,
                    minNeighbors=5,
                    minSize=(max(28, w // 20), max(28, h // 20)),
                )
                if len(faces) > 0:
                    fx, _fy, fw, _fh = max(faces, key=lambda rect: rect[2] * rect[3])
                    chosen_x = _clamp01((float(fx) + float(fw) * 0.5) / float(w))
                    face_hits += 1

            small = cv2.resize(gray, (SAMPLE_W, SAMPLE_H))
            if chosen_x is None and prev_small is not None:
                diff = cv2.absdiff(small, prev_small)
                mask = diff >= 14
                if int(mask.sum()) >= 8:
                    weights = diff.astype("float32") * mask
                    total = float(weights.sum())
                    if total >= SAMPLE_W * SAMPLE_H * 0.45:
                        xs = np.arange(SAMPLE_W, dtype="float32")
                        col_sums = weights.sum(axis=0)
                        chosen_x = _clamp01(float((col_sums * xs).sum() / total) / max(1, SAMPLE_W - 1))
                        motion_hits += 1
            prev_small = small

            if chosen_x is not None:
                samples.append((rel_t, chosen_x))
    finally:
        cap.release()

    if not samples:
        return {"mode_used": "center_fallback", "keyframes": [{"t": 0.0, "x_norm": 0.5}], "face_hits": 0, "motion_hits": 0}

    mode = "face_track" if face_hits > 0 else "motion_track"
    # Prepend initial sample at t=0.0 if first hit occurred later
    if samples[0][0] > 0.0:
        samples.insert(0, (0.0, samples[0][1]))
    keyframes = smooth_crop_keyframes(samples)
    return {
        "mode_used": mode,
        "keyframes": keyframes,
        "face_hits": face_hits,
        "motion_hits": motion_hits,
    }


def _sample_motion_with_ffmpeg(
    source_path: Path,
    start_seconds: float,
    duration_seconds: float,
    sample_fps: float = 2.0,
) -> dict[str, Any]:
    """Pure-stdlib FFmpeg motion-centroid tracking fallback when OpenCV is not installed."""
    if not shutil.which("ffmpeg"):
        return {"mode_used": "center_fallback", "keyframes": [{"t": 0.0, "x_norm": 0.5}], "face_hits": 0, "motion_hits": 0}

    fps = max(0.5, min(3.0, float(sample_fps)))
    if duration_seconds > 45.0:
        fps = 1.0

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start_seconds:.2f}",
        "-t",
        f"{duration_seconds:.2f}",
        "-i",
        str(source_path),
        "-vf",
        f"fps={fps:.2f},scale={SAMPLE_W}:{SAMPLE_H},format=gray",
        "-an",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=45, shell=False)
    except Exception:
        return {"mode_used": "center_fallback", "keyframes": [{"t": 0.0, "x_norm": 0.5}], "face_hits": 0, "motion_hits": 0}

    if proc.returncode != 0 or not proc.stdout:
        return {"mode_used": "center_fallback", "keyframes": [{"t": 0.0, "x_norm": 0.5}], "face_hits": 0, "motion_hits": 0}

    frame_size = SAMPLE_W * SAMPLE_H
    raw = proc.stdout
    num_frames = len(raw) // frame_size
    if num_frames < 2:
        return {"mode_used": "center_fallback", "keyframes": [{"t": 0.0, "x_norm": 0.5}], "face_hits": 0, "motion_hits": 0}

    samples: list[tuple[float, float]] = []
    prev_frame = raw[0:frame_size]
    for i in range(1, num_frames):
        curr_frame = raw[i * frame_size : (i + 1) * frame_size]
        cx = _motion_centroid_from_gray(prev_frame, curr_frame, SAMPLE_W, SAMPLE_H)
        if cx is not None:
            samples.append((i / fps, cx))
        prev_frame = curr_frame

    if not samples:
        return {"mode_used": "center_fallback", "keyframes": [{"t": 0.0, "x_norm": 0.5}], "face_hits": 0, "motion_hits": 0}

    if samples[0][0] > 0.0:
        samples.insert(0, (0.0, samples[0][1]))
    keyframes = smooth_crop_keyframes(samples)
    return {
        "mode_used": "motion_track",
        "keyframes": keyframes,
        "face_hits": 0,
        "motion_hits": len(samples),
    }


def detect_crop_keyframes(
    source_path: Path,
    start_seconds: float,
    duration_seconds: float,
    *,
    sample_fps: float = 2.0,
) -> dict[str, Any]:
    """Return smoothed crop X keyframes (0.0=left .. 1.0=right) for a clip window."""
    if not source_path.is_file() or duration_seconds <= 0.2:
        return {"mode_used": "center_fallback", "keyframes": [{"t": 0.0, "x_norm": 0.5}], "face_hits": 0, "motion_hits": 0}

    cv_result = _sample_with_opencv(source_path, start_seconds, duration_seconds, sample_fps)
    if cv_result is not None:
        return cv_result
    return _sample_motion_with_ffmpeg(source_path, start_seconds, duration_seconds, sample_fps)


def build_crop_x_expression(
    keyframes: list[dict[str, float]] | None = None,
    *,
    manual_crop_x: float | None = None,
) -> str:
    """Build a safe, clamped FFmpeg `crop` x expression for smooth 9:16 horizontal tracking."""
    if manual_crop_x is not None:
        ratio = _clamp01(manual_crop_x)
        return f"clip((iw-ow)*{ratio:.4f},0,iw-ow)"

    if not keyframes:
        return "clip((iw-ow)*0.5000,0,iw-ow)"

    kfs = sorted(
        [{"t": float(k["t"]), "x_norm": _clamp01(float(k["x_norm"]))} for k in keyframes],
        key=lambda k: k["t"],
    )
    if len(kfs) == 1:
        return f"clip((iw-ow)*{kfs[0]['x_norm']:.4f},0,iw-ow)"

    # If movement is negligible (<2%), use a clean static expression
    xs = [k["x_norm"] for k in kfs]
    if max(xs) - min(xs) < 0.02:
        avg = sum(xs) / len(xs)
        return f"clip((iw-ow)*{avg:.4f},0,iw-ow)"

    # Build nested piecewise-linear FFmpeg expression (right-to-left)
    expr = f"{kfs[-1]['x_norm']:.4f}"
    for i in range(len(kfs) - 2, -1, -1):
        t0, x0 = kfs[i]["t"], kfs[i]["x_norm"]
        t1, x1 = kfs[i + 1]["t"], kfs[i + 1]["x_norm"]
        dt = max(0.05, t1 - t0)
        slope = (x1 - x0) / dt
        seg_expr = f"{x0:.4f}+({slope:.5f})*(t-{t0:.2f})"
        expr = f"if(lt(t,{t1:.2f}),{seg_expr},{expr})"

    return f"clip((iw-ow)*({expr}),0,iw-ow)"
