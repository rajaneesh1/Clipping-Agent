"""Phase 3 AI Highlight Detection Pipeline.

Combines:
1. Pure-Python audio energy, reaction-spike & pause-boundary analysis
2. Memory-safe FFmpeg scdet visual scene-change detection
3. Optional local faster-whisper transcription (CUDA / Hinglish mix)
4. Optional local Ollama ranking & metadata copy generation (default: llama3.2:3b)
5. Greedy Non-Maximum Suppression (NMS) to prevent duplicate/overlapping clips
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any, Callable

from .audio_energy_service import analyze_wav_chunk, summarize_window_audio
from .hook_service import suggest_hooks_from_transcript
from .ollama_service import is_ollama_reachable, score_candidates_with_ollama
from .scene_motion_service import detect_scene_changes, summarize_window_scenes
from .whisper_service import is_whisper_installed, transcribe_chunks


# Weight profiles tuned per content style
STYLE_WEIGHTS: dict[str, dict[str, float]] = {
    "talking_head": {
        "speech_cadence": 0.34,
        "reaction_energy": 0.30,
        "pause_boundary": 0.22,
        "visual_dynamics": 0.14,
    },
    "gaming": {
        "speech_cadence": 0.15,
        "reaction_energy": 0.42,
        "pause_boundary": 0.08,
        "visual_dynamics": 0.35,
    },
    "livestream": {
        "speech_cadence": 0.22,
        "reaction_energy": 0.45,
        "pause_boundary": 0.13,
        "visual_dynamics": 0.20,
    },
    "balanced": {
        "speech_cadence": 0.25,
        "reaction_energy": 0.35,
        "pause_boundary": 0.15,
        "visual_dynamics": 0.25,
    },
}


def _collect_window_transcript(
    segments: list[dict[str, Any]],
    start_seconds: float,
    end_seconds: float,
) -> str:
    parts = [
        seg["text"]
        for seg in segments
        if seg["end_seconds"] > start_seconds and seg["start_seconds"] < end_seconds
    ]
    return " ".join(parts).strip()


def _collect_window_words(
    segments: list[dict[str, Any]],
    start_seconds: float,
    end_seconds: float,
) -> list[dict[str, Any]]:
    """Collect word-level timestamps within [start_seconds, end_seconds], normalized relative to clip start."""
    duration = max(0.0, end_seconds - start_seconds)
    words: list[dict[str, Any]] = []
    for seg in segments:
        if seg["end_seconds"] <= start_seconds or seg["start_seconds"] >= end_seconds:
            continue
        for w in seg.get("words") or []:
            token = str(w.get("word") or "").strip()
            if not token:
                continue
            try:
                raw_start = float(w["start"])
                raw_end = float(w["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if raw_end <= start_seconds or raw_start >= end_seconds:
                continue
            rel_start = round(max(0.0, raw_start - start_seconds), 3)
            rel_end = round(min(duration, raw_end - start_seconds), 3)
            if rel_end > rel_start:
                words.append({"word": token, "start": rel_start, "end": rel_end})
    words.sort(key=lambda item: (item["start"], item["end"]))
    return words[:600]


def _build_candidate_windows(
    duration_seconds: float,
    target_duration: int,
    max_candidates: int = 45,
) -> list[tuple[float, float]]:
    """Slide windows across the video while keeping candidate count bounded for fast 3B LLM scoring."""
    dur = max(1.0, float(duration_seconds))
    clip_len = min(float(target_duration), dur)
    if dur <= clip_len * 1.15:
        return [(0.0, round(dur, 2))]

    usable_span = dur - clip_len
    min_stride = max(5.0, clip_len * 0.45)
    stride = max(min_stride, usable_span / max(1, max_candidates - 1))

    windows: list[tuple[float, float]] = []
    pos = 0.0
    while pos + clip_len <= dur + 0.01 and len(windows) < max_candidates:
        start = round(min(pos, usable_span), 2)
        end = round(min(dur, start + clip_len), 2)
        if not windows or start - windows[-1][0] >= 1.0:
            windows.append((start, end))
        pos += stride
    return windows


def _compute_signal_score(
    audio_summary: dict[str, Any],
    visual_summary: dict[str, Any],
    transcript_excerpt: str,
    content_style: str,
) -> dict[str, float]:
    weights = STYLE_WEIGHTS.get(content_style, STYLE_WEIGHTS["talking_head"])

    # Speech cadence favors steady talking (~45–90% active speech) on talking-head podcasts
    sr = float(audio_summary.get("speech_ratio", 0.0))
    if sr <= 0.0:
        speech_cadence = 25.0 if not transcript_excerpt else 60.0
    elif sr < 0.25:
        speech_cadence = sr * 180.0
    elif sr <= 0.92:
        speech_cadence = 60.0 + ((sr - 0.25) / 0.67) * 35.0
    else:
        speech_cadence = 88.0

    reaction_energy = min(
        100.0,
        float(audio_summary.get("avg_energy", 0.0)) * 0.62
        + float(audio_summary.get("peak_energy", 0.0)) * 0.28
        + min(int(audio_summary.get("spike_count", 0)), 5) * 6.0,
    )

    boundary_bonus = 35.0
    if audio_summary.get("clean_start"):
        boundary_bonus += 35.0
    if audio_summary.get("clean_end"):
        boundary_bonus += 30.0

    visual_dynamics = float(visual_summary.get("visual_score", 15.0))

    blended = (
        speech_cadence * weights["speech_cadence"]
        + reaction_energy * weights["reaction_energy"]
        + boundary_bonus * weights["pause_boundary"]
        + visual_dynamics * weights["visual_dynamics"]
    )
    return {
        "hook_strength": round(min(100.0, speech_cadence * 0.55 + boundary_bonus * 0.45), 1),
        "payoff_clarity": round(min(100.0, speech_cadence * 0.65 + (18.0 if transcript_excerpt else 8.0)), 1),
        "reaction_energy": round(min(100.0, reaction_energy), 1),
        "visual_dynamics": round(min(100.0, visual_dynamics), 1),
        "signal_total": round(min(100.0, blended), 1),
    }


def suppress_overlapping_candidates(
    ranked: list[dict[str, Any]],
    max_clips: int = 15,
    min_gap_seconds: float = 3.0,
) -> list[dict[str, Any]]:
    """Greedy NMS preventing duplicate or overlapping highlight segments."""
    ordered = sorted(ranked, key=lambda c: float(c.get("engagement_score", 0.0)), reverse=True)
    selected: list[dict[str, Any]] = []

    for candidate in ordered:
        c_start = float(candidate["start_seconds"])
        c_end = float(candidate["end_seconds"])
        overlaps = False
        for existing in selected:
            e_start = float(existing["start_seconds"])
            e_end = float(existing["end_seconds"])
            if c_start < (e_end + min_gap_seconds) and c_end > (e_start - min_gap_seconds):
                overlaps = True
                break
        if not overlaps:
            selected.append(candidate)
            if len(selected) >= max_clips:
                break

    return selected


def filter_engaging_clips(
    selected: list[dict[str, Any]],
    *,
    ollama_used: bool = False,
    min_llm_score: float = 62.0,
    min_signal_floor: float = 55.0,
    relative_ratio: float = 0.78,
) -> list[dict[str, Any]]:
    """Keep only high-engagement clips from a human viewer perspective, sorted in video sequence order."""
    if not selected:
        return []
    ranked = sorted(selected, key=lambda c: float(c.get("engagement_score", 0.0)), reverse=True)
    top_score = float(ranked[0].get("engagement_score", 0.0))

    if ollama_used:
        kept = [
            c
            for c in ranked
            if float(c.get("engagement_score", 0.0)) >= min_llm_score
            and float((c.get("score_breakdown") or {}).get("hook_strength", c.get("engagement_score", 0.0))) >= 55.0
        ]
    else:
        floor = max(min_signal_floor, top_score * relative_ratio)
        kept = [c for c in ranked if float(c.get("engagement_score", 0.0)) >= floor]

    if not kept:
        kept = [ranked[0]]

    # Present clips strictly in chronological sequence matching the source video
    kept.sort(key=lambda c: (float(c["start_seconds"]), float(c["end_seconds"])))
    return kept


def _fallback_reason(audio: dict[str, Any], visual: dict[str, Any], content_style: str) -> str:
    notes: list[str] = []
    spikes = int(audio.get("spike_count", 0))
    cuts = int(visual.get("cut_count", 0))
    if spikes > 0:
        notes.append(f"{spikes} vocal energy surge{'s' if spikes != 1 else ''}")
    if audio.get("clean_start") and audio.get("clean_end"):
        notes.append("clean pause-aligned start & end")
    elif float(audio.get("speech_ratio", 0.0)) >= 0.5:
        notes.append("steady speech density")
    if cuts > 0:
        notes.append(f"{cuts} scene cut{'s' if cuts != 1 else ''}")
    if not notes:
        return f"Top-scoring {content_style.replace('_', ' ')} window across audio and visual signals."
    return "Detected " + ", ".join(notes) + "."


def run_highlight_detection(
    *,
    video: dict[str, Any],
    settings_dict: dict[str, Any],
    on_progress: Callable[[float, str, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Execute complete Phase 3 analysis on a prepared video."""
    duration = float(video.get("duration_seconds") or 0.0)
    if duration <= 0:
        raise RuntimeError("Video duration is missing. Re-run Phase 2 video inspection first.")

    target_duration = int(video.get("target_clip_duration") or settings_dict.get("default_clip_duration") or 30)
    max_clips = max(5, min(20, int(settings_dict.get("max_clips_per_video") or 15)))
    content_style = str(settings_dict.get("content_style") or "talking_head")
    hardware_mode = str(settings_dict.get("hardware_mode") or "nvidia_cuda")
    whisper_model = str(settings_dict.get("whisper_model") or "small")
    whisper_compute = str(settings_dict.get("whisper_compute_type") or "int8_float16")
    language_mode = str(settings_dict.get("whisper_language") or "en")
    ollama_url = str(settings_dict.get("ollama_base_url") or "http://127.0.0.1:11434")
    ollama_model = str(settings_dict.get("ollama_model") or "llama3.2:3b")

    chunks = list(video.get("chunks_manifest") or [])
    file_path = Path(video["file_path"]) if video.get("file_path") else None

    if on_progress:
        on_progress(10.0, "Analyzing Audio Energy", "Measuring vocal loudness, reaction spikes, and pause boundaries...")

    audio_bins: list[dict[str, Any]] = []
    for chunk in chunks:
        if should_cancel and should_cancel():
            raise InterruptedError("Analysis cancelled by user.")
        wav_str = chunk.get("audio_path")
        if chunk.get("audio_ready") and wav_str and Path(wav_str).is_file():
            offset = float(chunk.get("start_seconds") or 0.0)
            audio_bins.extend(analyze_wav_chunk(Path(wav_str), offset_seconds=offset))

    if on_progress:
        on_progress(28.0, "Scanning Scene Changes", "Detecting visual cuts and pacing via FFmpeg scdet...")

    scene_events: list[dict[str, float]] = []
    if file_path and file_path.is_file():
        # Scan in 30-min segments so even 4+ hour videos stay bounded
        segment_len = 1800.0
        total_segments = max(1, math.ceil(duration / segment_len))
        for seg_idx in range(min(total_segments, 12)):
            if should_cancel and should_cancel():
                raise InterruptedError("Analysis cancelled by user.")
            offset = seg_idx * segment_len
            seg_dur = min(segment_len, duration - offset)
            if seg_dur <= 0:
                break
            scene_events.extend(
                detect_scene_changes(
                    file_path,
                    duration_seconds=seg_dur,
                    start_offset=offset,
                    max_scan_seconds=segment_len,
                )
            )

    transcript_segments: list[dict[str, Any]] = []
    whisper_info: dict[str, Any] = {"used": False, "reason": "faster-whisper not installed"}
    has_ready_audio_chunks = any(
        c.get("audio_ready") and c.get("audio_path") and Path(str(c.get("audio_path"))).is_file()
        for c in chunks
    )

    if not is_whisper_installed():
        whisper_info = {
            "used": False,
            "reason": "faster-whisper is not installed in Python environment. Run 'pip install faster-whisper' inside .venv.",
        }
        print(f"[ClipAgent WARN] {whisper_info['reason']}", file=sys.stderr, flush=True)
    elif not has_ready_audio_chunks:
        whisper_info = {
            "used": False,
            "reason": "Audio chunk WAV files are missing. Re-run audio preparation before analyzing.",
        }
        print(f"[ClipAgent WARN] {whisper_info['reason']}", file=sys.stderr, flush=True)
    else:
        lang_stage_label = (
            "Transcribing Speech (English)"
            if language_mode == "en"
            else f"Transcribing Speech ({language_mode.capitalize()})"
        )
        if on_progress:
            on_progress(
                42.0,
                lang_stage_label,
                f"Running faster-whisper '{whisper_model}' ({hardware_mode}) chunk-by-chunk...",
            )

        def _whisper_progress(done: int, total: int, msg: str) -> None:
            pct = 42.0 + (done / max(1, total)) * 30.0
            if on_progress:
                on_progress(round(pct, 1), lang_stage_label, msg)

        tx_result = transcribe_chunks(
            chunks,
            model_size=whisper_model,
            hardware_mode=hardware_mode,
            compute_type=whisper_compute,
            language_mode=language_mode,
            on_progress=_whisper_progress,
            should_cancel=should_cancel,
        )
        transcript_segments = tx_result["segments"]
        whisper_info = {
            "used": True,
            "device": tx_result["device_used"],
            "model": tx_result["model_size"],
            "compute_type": tx_result["compute_type"],
            "detected_languages": tx_result["detected_languages"],
            "segment_count": len(transcript_segments),
            "fallback_warning": tx_result.get("fallback_warning"),
            "vad_retry_chunks": tx_result.get("vad_retry_chunks", 0),
        }
        if not transcript_segments:
            print(
                "[ClipAgent WARN] faster-whisper completed with 0 transcript segments. Render pipeline will retry per clip.",
                file=sys.stderr,
                flush=True,
            )

    if on_progress:
        on_progress(75.0, "Scoring Candidate Clips", "Building non-overlapping windows and ranking engagement signals...")

    windows = _build_candidate_windows(duration, target_duration=target_duration, max_candidates=45)
    candidates: list[dict[str, Any]] = []

    for idx, (w_start, w_end) in enumerate(windows):
        audio_sum = summarize_window_audio(audio_bins, w_start, w_end)
        visual_sum = summarize_window_scenes(scene_events, w_start, w_end)
        excerpt = _collect_window_transcript(transcript_segments, w_start, w_end)
        window_words = _collect_window_words(transcript_segments, w_start, w_end)
        if not excerpt and window_words:
            excerpt = " ".join(w["word"] for w in window_words)
        sig_scores = _compute_signal_score(audio_sum, visual_sum, excerpt, content_style)
        candidates.append(
            {
                "window_index": idx,
                "start_seconds": w_start,
                "end_seconds": w_end,
                "duration_seconds": round(w_end - w_start, 2),
                "audio": audio_sum,
                "visual": visual_sum,
                "transcript_excerpt": excerpt[:4000],
                "transcript_words": window_words,
                "scores": sig_scores,
                "engagement_score": sig_scores["signal_total"],
            }
        )

    # Pre-filter top ~25 windows before sending to local Ollama llama3.2:3b
    candidates_for_llm = sorted(candidates, key=lambda c: c["engagement_score"], reverse=True)[:25]
    ollama_used = False
    llm_scores: dict[int, dict[str, Any]] = {}

    if is_ollama_reachable(ollama_url):
        if on_progress:
            on_progress(
                84.0,
                f"Ranking with Ollama ({ollama_model})",
                "Scoring talking-head hooks, payoffs, and generating titles/hashtags locally...",
            )
        llm_scores = score_candidates_with_ollama(
            candidates_for_llm,
            video_title=str(video.get("title") or "Source Video"),
            model=ollama_model,
            base_url=ollama_url,
            content_style=content_style,
            language_mode=language_mode,
        )
        ollama_used = len(llm_scores) > 0

    for cand in candidates_for_llm:
        idx = cand["window_index"]
        sig = cand["scores"]
        llm = llm_scores.get(idx)
        if llm:
            # Blend real audio/visual signal score (35%) with Ollama semantic score (65%)
            final_score = round(min(100.0, sig["signal_total"] * 0.35 + llm["engagement_score"] * 0.65), 1)
            llm_hook_pool = [llm["hook_text"], *(llm.get("hook_options") or [])]
            grounded_hooks = suggest_hooks_from_transcript(
                cand["transcript_excerpt"],
                llm_hooks=[h for h in llm_hook_pool if h],
                max_options=3,
            )
            cand["engagement_score"] = final_score
            cand["title"] = llm["title"] or f"Highlight {idx + 1}"
            cand["hook_options"] = grounded_hooks
            cand["hook_text"] = grounded_hooks[0] if grounded_hooks else None
            cand["description"] = llm["description"] or None
            cand["hashtags"] = llm["hashtags"]
            cand["reason"] = llm["reason"] or _fallback_reason(cand["audio"], cand["visual"], content_style)
            cand["score_breakdown"] = {
                "hook_strength": round(llm["hook_strength"], 1),
                "payoff_clarity": round(llm["payoff_clarity"], 1),
                "reaction_energy": sig["reaction_energy"],
                "visual_dynamics": sig["visual_dynamics"],
                "signal_base": sig["signal_total"],
                "llm_score": round(llm["engagement_score"], 1),
            }
        else:
            start_min = int(cand["start_seconds"] // 60)
            start_sec = int(cand["start_seconds"] % 60)
            grounded_hooks = suggest_hooks_from_transcript(cand["transcript_excerpt"], max_options=3)
            cand["title"] = f"{video.get('title', 'Clip')[:38]} — {start_min:02d}:{start_sec:02d}"
            cand["hook_options"] = grounded_hooks
            cand["hook_text"] = grounded_hooks[0] if grounded_hooks else None
            cand["description"] = (
                cand["transcript_excerpt"][:220]
                if cand["transcript_excerpt"]
                else "Ranked using real audio energy spikes, pause alignment, and visual scene changes."
            )
            cand["hashtags"] = (
                ["#shorts", "#podcast", "#hinglish"]
                if language_mode == "hinglish"
                else ["#shorts", "#reels", "#clips"]
            )
            cand["reason"] = _fallback_reason(cand["audio"], cand["visual"], content_style)
            cand["score_breakdown"] = {
                "hook_strength": sig["hook_strength"],
                "payoff_clarity": sig["payoff_clarity"],
                "reaction_energy": sig["reaction_energy"],
                "visual_dynamics": sig["visual_dynamics"],
                "signal_base": sig["signal_total"],
                "llm_score": None,
            }

    if on_progress:
        on_progress(95.0, "Selecting Best Clips", "Filtering for highest-engagement moments and sorting in video order...")

    selected_raw = suppress_overlapping_candidates(candidates_for_llm, max_clips=max_clips, min_gap_seconds=2.5)
    selected = filter_engaging_clips(selected_raw, ollama_used=ollama_used)

    engine_parts: list[str] = ["audio-energy", "scdet-scenes"]
    if whisper_info["used"]:
        engine_parts.append(f"faster-whisper ({whisper_info['device']})")
    if ollama_used:
        engine_parts.append(f"ollama ({ollama_model})")
    engine_label = " + ".join(engine_parts)

    return {
        "clips": selected,
        "engine_label": engine_label,
        "content_style": content_style,
        "language_mode": language_mode,
        "whisper": whisper_info,
        "ollama_used": ollama_used,
        "ollama_model": ollama_model if ollama_used else None,
        "transcript_segments": transcript_segments,
        "audio_bins_count": len(audio_bins),
        "scene_events_count": len(scene_events),
    }
