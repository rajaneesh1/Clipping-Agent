"""Configuration for ClipAgent AI local backend.

Tuned for Windows local execution (Acer Nitro V15: CPU + optional NVIDIA GPU).
Uses zero paid APIs and keeps all data local under ./data.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent


def _env_int(name: str, default: int, min_val: int = 1, max_val: int = 100000) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(min_val, min(max_val, value))


def _env_list(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from environment variables."""

    app_name: str = "ClipAgent AI"
    api_host: str = os.getenv("CLIPAGENT_HOST", "127.0.0.1")
    api_port: int = _env_int("CLIPAGENT_PORT", 8000, 1, 65535)

    # Storage paths (all confined strictly inside data_dir)
    data_dir: Path = Path(os.getenv("CLIPAGENT_DATA_DIR", str(BASE_DIR / "data"))).resolve()
    db_path: Path = field(init=False)
    uploads_dir: Path = field(init=False)
    downloads_dir: Path = field(init=False)
    thumbnails_dir: Path = field(init=False)
    chunks_dir: Path = field(init=False)
    clips_dir: Path = field(init=False)
    sfx_dir: Path = field(init=False)

    # Video ingest & chunking limits (supports 4+ hour videos safely)
    max_upload_bytes: int = _env_int("CLIPAGENT_MAX_UPLOAD_MB", 12288, 10, 51200) * 1024 * 1024  # 12 GB default
    max_video_duration_seconds: int = _env_int("CLIPAGENT_MAX_DURATION_SEC", 21600, 60, 86400)  # 6 hours default
    default_chunk_minutes: int = _env_int("CLIPAGENT_CHUNK_MINUTES", 15, 2, 60)
    min_free_disk_bytes: int = _env_int("CLIPAGENT_MIN_FREE_DISK_MB", 2048, 256, 102400) * 1024 * 1024  # 2 GB
    ffmpeg_threads: int = _env_int("CLIPAGENT_FFMPEG_THREADS", 0, 0, 32)  # 0 = auto

    # Local AI / Tool endpoints (Phase 3+ ready, free open-source only)
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "llama3.2:3b")

    # Hardware mode: "auto", "cpu", "nvidia_cuda"
    hardware_mode: str = os.getenv("CLIPAGENT_HARDWARE_MODE", "nvidia_cuda")

    # Allowed browser origins for local dev
    cors_origins: list[str] = field(
        default_factory=lambda: _env_list(
            "CLIPAGENT_CORS_ORIGINS",
            [
                "http://localhost:3000",
                "http://127.0.0.1:3000",
                "http://localhost:5173",
                "http://127.0.0.1:5173",
            ],
        )
    )

    allowed_video_extensions: tuple[str, ...] = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")
    allowed_sfx_extensions: tuple[str, ...] = (".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac")
    max_sfx_bytes: int = 25 * 1024 * 1024  # 25 MB per licensed SFX file
    allowed_clip_durations: tuple[int, ...] = (15, 30, 45, 60)

    def __post_init__(self) -> None:
        object.__setattr__(self, "db_path", self.data_dir / "clipagent.db")
        object.__setattr__(self, "uploads_dir", self.data_dir / "uploads")
        object.__setattr__(self, "downloads_dir", self.data_dir / "downloads")
        object.__setattr__(self, "thumbnails_dir", self.data_dir / "thumbnails")
        object.__setattr__(self, "chunks_dir", self.data_dir / "chunks")
        object.__setattr__(self, "clips_dir", self.data_dir / "clips")
        object.__setattr__(self, "sfx_dir", self.data_dir / "sfx")

    def ensure_directories(self) -> None:
        for directory in (
            self.data_dir,
            self.uploads_dir,
            self.downloads_dir,
            self.thumbnails_dir,
            self.chunks_dir,
            self.clips_dir,
            self.sfx_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


settings = Settings()
