"""Pure-Python audio energy, reaction-spike, and speech-cadence analyzer.

Operates on 16 kHz mono PCM WAV chunks produced in Phase 2 using only Python's
standard library (wave, array, math) so RAM usage stays flat on 4+ hour videos
and zero extra packages are required.
"""

from __future__ import annotations

import array
import math
import statistics
import wave
from pathlib import Path
from typing import Any


def analyze_wav_chunk(
    wav_path: Path,
    offset_seconds: float = 0.0,
    window_seconds: float = 1.0,
) -> list[dict[str, Any]]:
    """Compute per-second RMS loudness, dBFS, speech activity, and surge spikes."""
    if not wav_path.is_file():
        return []

    results: list[dict[str, Any]] = []
    with wave.open(str(wav_path), "rb") as wf:
        sample_rate = wf.getframerate()
        channels = wf.getnchannels()
        sample_width = wf.getsampwidth()
        if sample_width != 2 or sample_rate <= 0:
            return []

        frames_per_window = max(1, int(sample_rate * window_seconds))
        idx = 0
        raw_energies: list[float] = []

        while True:
            raw = wf.readframes(frames_per_window)
            if not raw:
                break
            samples = array.array("h")
            samples.frombytes(raw)
            if not samples:
                break

            step = channels if channels > 1 else 1
            count = len(samples) // step
            if count == 0:
                break

            sum_sq = 0.0
            peak = 0
            for i in range(0, count * step, step):
                s = samples[i]
                sum_sq += s * s
                abs_s = abs(s)
                if abs_s > peak:
                    peak = abs_s

            rms = math.sqrt(sum_sq / count) / 32768.0
            peak_norm = peak / 32768.0
            dbfs = 20.0 * math.log10(max(rms, 1e-6))
            raw_energies.append(rms)

            results.append(
                {
                    "start_seconds": round(offset_seconds + idx * window_seconds, 2),
                    "end_seconds": round(offset_seconds + (idx + 1) * window_seconds, 2),
                    "rms": round(rms, 5),
                    "peak": round(peak_norm, 4),
                    "dbfs": round(dbfs, 2),
                    "is_pause": rms < 0.014,
                    "is_reaction_spike": False,
                    "energy_score": 0.0,
                }
            )
            idx += 1

    if not raw_energies:
        return []

    mean_e = statistics.fmean(raw_energies)
    std_e = statistics.pstdev(raw_energies) if len(raw_energies) > 1 else 0.0
    max_e = max(raw_energies) or 1e-5
    spike_threshold = mean_e + max(std_e * 1.45, 0.03)

    for item in results:
        rms = item["rms"]
        norm = min(1.0, rms / max_e)
        z = (rms - mean_e) / max(std_e, 1e-4)
        is_spike = rms >= spike_threshold and rms >= 0.045
        item["is_reaction_spike"] = is_spike
        # Blended energy score 0..100 favoring clear vocal dynamics and spikes
        score = (norm * 55.0) + (max(0.0, min(z, 3.0)) / 3.0) * 35.0 + (10.0 if is_spike else 0.0)
        item["energy_score"] = round(min(100.0, score), 1)

    return results


def summarize_window_audio(
    bins: list[dict[str, Any]],
    start_seconds: float,
    end_seconds: float,
) -> dict[str, Any]:
    """Summarize audio energy, reaction spikes, and pause alignment for a candidate clip."""
    window = [b for b in bins if b["end_seconds"] > start_seconds and b["start_seconds"] < end_seconds]
    if not window:
        return {
            "avg_energy": 0.0,
            "peak_energy": 0.0,
            "spike_count": 0,
            "speech_ratio": 0.0,
            "clean_start": False,
            "clean_end": False,
        }

    avg_e = statistics.fmean(b["energy_score"] for b in window)
    peak_e = max(b["energy_score"] for b in window)
    spike_count = sum(1 for b in window if b["is_reaction_spike"])
    active = sum(1 for b in window if not b["is_pause"])
    speech_ratio = active / len(window)

    # For talking head & podcasts: clean opening/closing near quiet pauses
    before = [b for b in bins if start_seconds - 2.0 <= b["start_seconds"] < start_seconds]
    after = [b for b in bins if end_seconds <= b["start_seconds"] < end_seconds + 2.0]
    clean_start = any(b["is_pause"] for b in before) or window[0]["is_pause"]
    clean_end = any(b["is_pause"] for b in after) or window[-1]["is_pause"]

    return {
        "avg_energy": round(avg_e, 1),
        "peak_energy": round(peak_e, 1),
        "spike_count": spike_count,
        "speech_ratio": round(speech_ratio, 3),
        "clean_start": clean_start,
        "clean_end": clean_end,
    }
