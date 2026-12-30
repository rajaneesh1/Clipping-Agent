"""Local faster-whisper transcription service optimized for NVIDIA GPU and Hinglish.

Follows user hardware preference:
- NVIDIA GPU (`nvidia_cuda`) uses CUDA with `int8_float16` (recommended for 4-6 GB VRAM
  Acer Nitro V15 GPUs) or `float16`.
- Properly unloads the Whisper model and clears CUDA cache before Ollama runs so
  both models never compete for VRAM simultaneously.
- Supports Hindi + English (Hinglish) code-switching via bilingual initial prompt.
"""

from __future__ import annotations

import gc
import importlib.util
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable


HINGLISH_PROMPT = (
    "Yeh ek Hindi aur English Hinglish podcast ya commentary conversation hai. "
    "Transcribe Hindi and English naturally as spoken, keeping English tech and everyday words in English."
)


def resolve_whisper_task_params(language_mode: str) -> tuple[str | None, str, str | None]:
    """Return (language, task, initial_prompt) for faster-whisper.

    Using task='translate' when language_mode='en' guarantees English subtitles
    even when the source audio is Hindi, Hinglish, or another language.
    """
    mode = (language_mode or "en").strip().lower()
    if mode == "en":
        return None, "translate", None
    if mode == "hi":
        return "hi", "transcribe", None
    if mode == "hinglish":
        return None, "transcribe", HINGLISH_PROMPT
    return None, "transcribe", None


class WhisperUnavailableError(RuntimeError):
    """Raised when faster-whisper is not installed."""


def is_whisper_installed() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def _clear_cuda_memory() -> None:
    gc.collect()
    try:
        import torch  # type: ignore

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _load_whisper_model(
    model_size: str,
    hardware_mode: str,
    compute_type: str,
) -> tuple[Any, str, str, str | None]:
    """Initialize WhisperModel with automatic CUDA -> CPU int8 fallback.

    Returns (model, device_used, compute_type_used, fallback_warning).
    """
    if not is_whisper_installed():
        raise WhisperUnavailableError(
            "faster-whisper is not installed. Run 'pip install faster-whisper' inside your Windows .venv."
        )

    from faster_whisper import WhisperModel  # type: ignore

    device = "cuda" if hardware_mode == "nvidia_cuda" else "cpu"
    effective_compute = compute_type if device == "cuda" else "int8"

    if hardware_mode == "auto":
        try:
            import ctranslate2  # type: ignore

            if ctranslate2.get_cuda_device_count() > 0:
                device = "cuda"
                effective_compute = compute_type
            else:
                device = "cpu"
                effective_compute = "int8"
        except Exception:
            device = "cpu"
            effective_compute = "int8"

    fallback_warning: str | None = None
    try:
        model = WhisperModel(model_size, device=device, compute_type=effective_compute)
        return model, device, effective_compute, None
    except Exception as exc:
        if device == "cuda":
            fallback_warning = (
                f"CUDA init failed ({effective_compute}): {exc}. Falling back to CPU int8 for transcription."
            )
            print(f"[ClipAgent WARN] {fallback_warning}", file=sys.stderr, flush=True)
            try:
                model = WhisperModel(model_size, device="cpu", compute_type="int8")
                return model, "cpu", "int8", fallback_warning
            except Exception as cpu_exc:
                raise RuntimeError(
                    f"Could not initialize faster-whisper on CUDA ({exc}) or CPU int8 ({cpu_exc})."
                ) from cpu_exc
        raise RuntimeError(f"Could not load faster-whisper model '{model_size}': {exc}") from exc


def _transcribe_single_wav(
    model: Any,
    wav_path: Path,
    *,
    offset: float,
    lang_arg: str | None,
    task_arg: str,
    initial_prompt: str | None,
    should_cancel: Callable[[], bool] | None = None,
) -> tuple[list[dict[str, Any]], set[str], bool]:
    """Transcribe a single 16 kHz mono WAV file, retrying once with vad_filter=False if empty.

    Returns (segments, detected_languages, retried_without_vad).
    """
    detected_languages: set[str] = set()
    retried_without_vad = False

    def _run(use_vad: bool) -> list[dict[str, Any]]:
        kwargs: dict[str, Any] = {
            "language": lang_arg,
            "task": task_arg,
            "initial_prompt": initial_prompt,
            "vad_filter": use_vad,
            "word_timestamps": True,
        }
        if use_vad:
            kwargs["vad_parameters"] = {"min_silence_duration_ms": 450}
        segments_iter, info = model.transcribe(str(wav_path), **kwargs)
        if getattr(info, "language", None):
            detected_languages.add(str(info.language))

        found: list[dict[str, Any]] = []
        for seg in segments_iter:
            if should_cancel and should_cancel():
                raise InterruptedError("Transcription cancelled by user.")
            text = (seg.text or "").strip()
            if not text:
                continue
            words: list[dict[str, Any]] = []
            for w in (getattr(seg, "words", None) or []):
                token = str(getattr(w, "word", "") or "").strip()
                w_start = round(offset + float(w.start), 3)
                w_end = round(offset + float(w.end), 3)
                if token and w_end > w_start:
                    words.append({"word": token, "start": w_start, "end": w_end})
            found.append(
                {
                    "start_seconds": round(offset + float(seg.start), 2),
                    "end_seconds": round(offset + float(seg.end), 2),
                    "text": text,
                    "words": words,
                }
            )
        return found

    segments = _run(use_vad=True)
    if not segments:
        # Quiet dialogue, car cabin noise, or music beds can cause Silero VAD to drop speech.
        print(
            f"[ClipAgent WARN] VAD returned 0 segments for {wav_path.name}; retrying without VAD filter.",
            file=sys.stderr,
            flush=True,
        )
        retried_without_vad = True
        segments = _run(use_vad=False)

    return segments, detected_languages, retried_without_vad


def transcribe_chunks(
    chunks: list[dict[str, Any]],
    *,
    model_size: str = "small",
    hardware_mode: str = "nvidia_cuda",
    compute_type: str = "int8_float16",
    language_mode: str = "en",
    on_progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Transcribe ready 16 kHz WAV chunks into timestamped segments.

    Returns dict containing `segments` (list), `detected_languages` (list),
    `device_used` (str), and `model_size` (str).
    """
    model, device, effective_compute, fallback_warning = _load_whisper_model(
        model_size=model_size,
        hardware_mode=hardware_mode,
        compute_type=compute_type,
    )

    lang_arg, task_arg, initial_prompt = resolve_whisper_task_params(language_mode)

    all_segments: list[dict[str, Any]] = []
    detected_languages: set[str] = set()
    ready_chunks = [c for c in chunks if c.get("audio_ready") and c.get("audio_path")]
    total = len(ready_chunks)
    retried_count = 0

    try:
        for idx, chunk in enumerate(ready_chunks):
            if should_cancel and should_cancel():
                raise InterruptedError("Transcription cancelled by user.")

            wav_path = Path(chunk["audio_path"])
            if not wav_path.is_file():
                continue

            offset = float(chunk.get("start_seconds") or 0.0)
            segs, langs, retried = _transcribe_single_wav(
                model,
                wav_path,
                offset=offset,
                lang_arg=lang_arg,
                task_arg=task_arg,
                initial_prompt=initial_prompt,
                should_cancel=should_cancel,
            )
            if retried:
                retried_count += 1
            detected_languages.update(langs)
            all_segments.extend(segs)

            if on_progress:
                on_progress(idx + 1, total, f"Transcribed chunk {idx + 1} of {total} on {device.upper()}")
    finally:
        # Release Whisper VRAM immediately so Ollama llama3.2:3b can use the GPU cleanly
        del model
        _clear_cuda_memory()

    return {
        "segments": all_segments,
        "detected_languages": sorted(detected_languages),
        "device_used": device,
        "compute_type": effective_compute,
        "model_size": model_size,
        "language_mode": language_mode,
        "task_used": task_arg,
        "fallback_warning": fallback_warning,
        "vad_retry_chunks": retried_count,
    }


def extract_clip_wav_window(
    source_path: Path,
    start_seconds: float,
    duration_seconds: float,
    out_wav: Path,
) -> bool:
    """Extract a clean 16 kHz mono PCM WAV for a single clip window using FFmpeg."""
    if not shutil.which("ffmpeg") or not source_path.is_file():
        return False
    cmd = [
        "ffmpeg",
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, start_seconds):.2f}",
        "-t",
        f"{max(0.4, duration_seconds):.2f}",
        "-i",
        str(source_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(out_wav),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, shell=False)
    return proc.returncode == 0 and out_wav.is_file() and out_wav.stat().st_size > 44


def transcribe_clip_audio_window(
    source_path: Path,
    start_seconds: float,
    duration_seconds: float,
    *,
    model_size: str = "small",
    hardware_mode: str = "nvidia_cuda",
    compute_type: str = "int8_float16",
    language_mode: str = "en",
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """On-demand audio extraction + faster-whisper transcription for one clip window.

    Used automatically by the render pipeline when a clip is missing transcript text
    (e.g., created before faster-whisper was ready or after audio chunk cleanup).
    Returns clip-relative `transcript_excerpt` and `transcript_words`.
    """
    if not is_whisper_installed():
        raise WhisperUnavailableError(
            "faster-whisper is not installed. Run 'pip install faster-whisper' inside your Windows .venv."
        )

    tmp_dir = Path(tempfile.mkdtemp(prefix="clipagent_tx_"))
    wav_path = tmp_dir / "clip_window.wav"
    try:
        ok = extract_clip_wav_window(source_path, start_seconds, duration_seconds, wav_path)
        if not ok:
            raise RuntimeError(
                f"Failed to extract 16 kHz audio window from {source_path.name} ({start_seconds:.2f}s..{start_seconds + duration_seconds:.2f}s)."
            )

        model, device, effective_compute, fallback_warning = _load_whisper_model(
            model_size=model_size,
            hardware_mode=hardware_mode,
            compute_type=compute_type,
        )
        lang_arg, task_arg, initial_prompt = resolve_whisper_task_params(language_mode)
        try:
            segs, langs, retried = _transcribe_single_wav(
                model,
                wav_path,
                offset=0.0,
                lang_arg=lang_arg,
                task_arg=task_arg,
                initial_prompt=initial_prompt,
                should_cancel=should_cancel,
            )
        finally:
            del model
            _clear_cuda_memory()

        excerpt = " ".join(s["text"] for s in segs if s.get("text")).strip()
        words: list[dict[str, Any]] = []
        for s in segs:
            for w in s.get("words") or []:
                ws = max(0.0, float(w.get("start", 0.0)))
                we = min(duration_seconds, float(w.get("end", ws)))
                token = str(w.get("word") or "").strip()
                if token and we > ws:
                    words.append({"word": token, "start": round(ws, 3), "end": round(we, 3)})
        words.sort(key=lambda item: (item["start"], item["end"]))
        if not excerpt and words:
            excerpt = " ".join(w["word"] for w in words).strip()

        return {
            "transcript_excerpt": excerpt[:4000],
            "transcript_words": words[:600],
            "segment_count": len(segs),
            "detected_languages": sorted(langs),
            "device_used": device,
            "compute_type": effective_compute,
            "model_size": model_size,
            "task_used": task_arg,
            "fallback_warning": fallback_warning,
            "retried_without_vad": retried,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

