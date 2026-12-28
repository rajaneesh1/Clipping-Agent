"""System hardware & local toolchain capability detector.

Tailored for Acer Nitro V15 (CPU + optional NVIDIA GPU/NVENC/CUDA).
"""

from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import subprocess
from typing import Any

import httpx

from ..config import settings
from .storage_service import get_disk_usage_bytes


def _run_version(cmd: list[str], timeout: float = 5.0) -> str | None:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        if proc.returncode == 0:
            line = (proc.stdout or proc.stderr or "").strip().splitlines()
            return line[0][:120] if line else "installed"
    except Exception:
        return None
    return None


def _detect_nvidia_gpu() -> dict[str, Any]:
    if not shutil.which("nvidia-smi"):
        return {"available": False, "name": None, "vram_mb": None, "driver": None}
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5.0,
            shell=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            first = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first.split(",")]
            return {
                "available": True,
                "name": parts[0] if len(parts) > 0 else "NVIDIA GPU",
                "vram_mb": int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None,
                "driver": parts[2] if len(parts) > 2 else None,
            }
    except Exception:
        pass
    return {"available": False, "name": None, "vram_mb": None, "driver": None}


def _detect_memory_gb() -> float | None:
    try:
        import psutil  # type: ignore

        return round(psutil.virtual_memory().total / (1024**3), 1)
    except Exception:
        pass
    if hasattr(os, "sysconf"):
        try:
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            return round((pages * page_size) / (1024**3), 1)
        except Exception:
            pass
    return None


def _detect_ollama() -> dict[str, Any]:
    try:
        with httpx.Client(timeout=2.0) as client:
            resp = client.get(f"{settings.ollama_base_url}/api/tags")
            if resp.status_code == 200:
                data = resp.json()
                models = [m.get("name", "") for m in data.get("models", []) if isinstance(m, dict)]
                return {"reachable": True, "url": settings.ollama_base_url, "models": models[:20]}
    except Exception:
        pass
    return {"reachable": False, "url": settings.ollama_base_url, "models": []}


def _detect_nvenc() -> bool:
    if not shutil.which("ffmpeg"):
        return False
    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=5.0,
            shell=False,
        )
        return "h264_nvenc" in (proc.stdout or "")
    except Exception:
        return False


def get_system_capabilities() -> dict[str, Any]:
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    ytdlp_bin = shutil.which("yt-dlp")
    ytdlp_module = importlib.util.find_spec("yt_dlp") is not None
    whisper_module = importlib.util.find_spec("faster_whisper") is not None

    gpu = _detect_nvidia_gpu()
    nvenc = _detect_nvenc() if gpu["available"] else False
    ollama = _detect_ollama()
    disk = get_disk_usage_bytes()

    return {
        "runtime": "python-fastapi",
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "cpu_cores": os.cpu_count() or 1,
        "memory_gb": _detect_memory_gb(),
        "gpu": gpu,
        "nvenc_available": nvenc,
        "disk": disk,
        "tools": {
            "ffmpeg": {
                "available": bool(ffmpeg_bin),
                "version": _run_version(["ffmpeg", "-version"]) if ffmpeg_bin else None,
            },
            "ffprobe": {
                "available": bool(ffprobe_bin),
                "version": _run_version(["ffprobe", "-version"]) if ffprobe_bin else None,
            },
            "yt_dlp": {
                "available": bool(ytdlp_bin) or ytdlp_module,
                "version": _run_version(["yt-dlp", "--version"]) if ytdlp_bin else ("module installed" if ytdlp_module else None),
            },
            "faster_whisper": {
                "available": whisper_module,
                "version": "installed" if whisper_module else None,
            },
            "ollama": ollama,
        },
        "recommended_mode": "nvidia_cuda" if gpu["available"] else "cpu",
        "phases": {
            "phase_1_foundation": "ready",
            "phase_2_ingest_chunking": "ready" if (ffmpeg_bin and ffprobe_bin) else "missing_ffmpeg",
            "phase_3_ai_highlights": "ready" if (whisper_module and ollama["reachable"]) else "signal_only",
            "phase_4_auto_editing": "ready" if ffmpeg_bin else "missing_ffmpeg",
            "phase_5_publishing": (
                "ready"
                if (
                    (os.getenv("YOUTUBE_CLIENT_ID") and os.getenv("YOUTUBE_CLIENT_SECRET"))
                    or (os.getenv("INSTAGRAM_APP_ID") and os.getenv("INSTAGRAM_APP_SECRET"))
                )
                else "awaiting_oauth_keys"
            ),
        },
    }
