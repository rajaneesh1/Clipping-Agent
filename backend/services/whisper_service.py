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

    try:
        model = WhisperModel(model_size, device=device, compute_type=effective_compute)
    except Exception as exc:
        if hardware_mode == "nvidia_cuda":
            raise RuntimeError(
                f"Could not initialize faster-whisper on NVIDIA CUDA ({effective_compute}). "
                f"Ensure NVIDIA drivers and CUDA 12/cuDNN libraries are installed, or switch Hardware Mode to Auto/CPU. Details: {exc}"
            ) from exc
        raise RuntimeError(f"Could not load faster-whisper model '{model_size}': {exc}") from exc

    lang_arg, task_arg, initial_prompt = resolve_whisper_task_params(language_mode)

    all_segments: list[dict[str, Any]] = []
    detected_languages: set[str] = set()
    ready_chunks = [c for c in chunks if c.get("audio_ready") and c.get("audio_path")]
    total = len(ready_chunks)

    try:
        for idx, chunk in enumerate(ready_chunks):
            if should_cancel and should_cancel():
                raise InterruptedError("Transcription cancelled by user.")

            wav_path = Path(chunk["audio_path"])
            if not wav_path.is_file():
                continue

            offset = float(chunk.get("start_seconds") or 0.0)
            segments_iter, info = model.transcribe(
                str(wav_path),
                language=lang_arg,
                task=task_arg,
                initial_prompt=initial_prompt,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 450},
                word_timestamps=True,
            )

            if getattr(info, "language", None):
                detected_languages.add(str(info.language))

            for seg in segments_iter:
                if should_cancel and should_cancel():
                    raise InterruptedError("Transcription cancelled by user.")
                text = (seg.text or "").strip()
                if not text:
                    continue
                words = []
                for w in (getattr(seg, "words", None) or []):
                    token = str(getattr(w, "word", "") or "").strip()
                    w_start = round(offset + float(w.start), 3)
                    w_end = round(offset + float(w.end), 3)
                    if token and w_end > w_start:
                        words.append({"word": token, "start": w_start, "end": w_end})
                all_segments.append(
                    {
                        "start_seconds": round(offset + float(seg.start), 2),
                        "end_seconds": round(offset + float(seg.end), 2),
                        "text": text,
                        "words": words,
                    }
                )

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
    }
