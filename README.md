# ClipAgent AI

**ClipAgent AI** is a free, open-source, locally hosted AI video clipping workbench built as an alternative to OpusClip, Vizard AI, and Klap. It runs locally on Windows (optimized for laptops like the **Acer Nitro V15** with CPU + optional NVIDIA GPU acceleration), requires **zero paid APIs**, and processes 4+ hour recordings in memory-safe chunks.

---

## Development Status

| Phase | Scope | Status |
| :--- | :--- | :--- |
| **Phase 1** | React dashboard, FastAPI backend, SQLite database, hardware diagnostics, settings | **Implemented** |
| **Phase 2** | YouTube URL validation & `yt-dlp` retrieval, local video upload, FFprobe stream inspection, FFmpeg thumbnail extraction, memory-safe 16 kHz audio chunking (4+ hr ready), HTTP Range video preview player, processing queue with retry & cancel | **Implemented** |
| **Phase 3** | Talking-head/podcast highlight detection: audio energy & reaction spikes, pause-boundary scoring, FFmpeg `scdet` scene changes, local `faster-whisper` (NVIDIA CUDA + Hindi/English Hinglish mix), local Ollama (`llama3.2:3b`), NMS de-duplication (default 15 clips), clip segment preview & metadata editor | **Implemented** |
| **Phase 4** | Automatic watermark-free 9:16 (1080×1920) FFmpeg rendering (`smart_crop` & `blur_fit`), `.srt`/`.ass` subtitles with safe margins, 3s opening hooks, subtle dynamic zoom, EBU R128 loudness normalization, `h264_nvenc` GPU encoding with `libx264` fallback, batch rendering, vertical preview player, MP4 & SRT downloads | **Implemented** |
| **Phase 5** | Official YouTube Data API v3 (Shorts) & Instagram Graph API (Reels) OAuth 2.0 popup flows, CSRF-protected callbacks, review/automatic modes, explicit first-upload approval gate, schedule CRUD, auto-proposed slots, and monthly publishing calendar | **Implemented** |
| **Phase 6** | End-to-end testing & Acer Nitro V15 optimization: storage usage breakdown, one-click temp WAV chunk & `.tmp.mp4` cleanup, crash-safe interrupted-job recovery, streaming YouTube uploads, FFmpeg `-nostdin` & muxing-queue hardening, and full Phase 2→6 integration tests | **Implemented** |

---

## AI Studio Preview vs. Local Windows Execution

- **Inside the AI Studio preview environment**: The Node/Express bridge (`server.ts`) runs the React dashboard with **real FFmpeg/FFprobe processing**. You can upload local videos to extract metadata, render JPEG thumbnails, split 16 kHz mono WAV audio chunks, stream playback with HTTP Range requests, track job progress/retry/cancel, and persist settings. Public YouTube metadata inspection works via `youtube.com/oembed`.
- **Full YouTube downloading & 4+ hour multi-GB processing**: Run the included local Python **FastAPI + SQLite + `yt-dlp`** backend on Windows (instructions below). When `FASTAPI_BACKEND_URL=http://127.0.0.1:8000` is set, the frontend transparently talks to FastAPI.

---

## Architecture

```text
ClipAgentAI/
├── backend/
│   ├── main.py                     # FastAPI entry point & CORS config
│   ├── config.py                   # Environment config tuned for Acer Nitro V15
│   ├── database.py                 # SQLite (WAL mode, FK, parameterized queries)
│   ├── validators.py               # YouTube URL allowlist, filename & path guards
│   ├── requirements.txt            # Open-source Python packages (no paid SDKs)
│   ├── setup_windows.ps1           # One-step Windows PowerShell installer
│   ├── run_windows.ps1             # Launches FastAPI + React together on Windows
│   ├── routers/
│   │   ├── system.py               # /api/health, /api/system/capabilities, /api/settings
│   │   ├── videos.py               # /api/videos/* (inspect, youtube ingest, upload, stream)
│   │   ├── jobs.py                 # /api/jobs/* (history, SSE progress, retry, cancel)
│   │   ├── clips.py                # /api/clips/* (Phase 3–4 schema-backed endpoints)
│   │   └── publishing.py           # /api/publishing/overview (Phase 5 ready)
│   ├── services/
│   │   ├── ffprobe_service.py      # Metadata, JPEG thumbnails, 16 kHz WAV chunking
│   │   ├── subtitle_service.py     # .srt & 1080×1920 .ass captions + 3s opening hooks
│   │   ├── render_service.py       # 9:16 FFmpeg export (smart_crop/blur_fit, NVENC/x264)
│   │   ├── publishing_service.py   # Official YouTube/Instagram OAuth, upload & schedule logic
│   │   ├── ytdlp_service.py        # Safe argv-only yt-dlp inspection & retrieval
│   │   ├── job_manager.py          # Background worker queue, retry/cancel, SSE
│   │   ├── storage_service.py      # Disk-space checks & confined file cleanup
│   │   └── system_service.py       # CPU, RAM, NVIDIA GPU/NVENC, Ollama probe
│   └── tests/
│       ├── test_validators.py      # URL allowlist & path safety tests
│       ├── test_pipeline.py        # SQLite CRUD & real FFmpeg/FFprobe tests
│       ├── test_highlights.py      # Highlight detection & NMS tests
│       ├── test_render.py          # Subtitles, escaping & 1080×1920 render tests
│       ├── test_publishing.py      # OAuth state, approval gates & schedule CRUD tests
│       └── test_e2e_phase6.py      # Full Phase 2→6 pipeline, cleanup & recovery E2E test
├── server/
│   └── oauthHelpers.ts             # Browser-bound OAuth CSRF state & callback HTML helpers
├── server.ts                       # Preview Node/Express bridge + optional FastAPI proxy
├── src/                            # React + TypeScript + Tailwind v4 dashboard
└── README.md
```

---

## Windows Setup Instructions (Acer Nitro V15)

### Prerequisites
1. **Python 3.11+** (check **Add Python to PATH** during install).
2. **Node.js 20+ LTS**.
3. **FFmpeg & FFprobe** (`winget install Gyan.FFmpeg`).
4. **Optional NVIDIA GPU**: Keep your GeForce driver updated so `nvidia-smi` and `h264_nvenc` are detected automatically.
5. **Optional for full Phase 3 AI copy & Hinglish transcription**:
   - Install `faster-whisper` inside `.venv` (`.\.venv\Scripts\pip.exe install faster-whisper`). Uses NVIDIA CUDA (`int8_float16`) to fit comfortably inside 4 GB VRAM laptops.
   - Install [Ollama](https://ollama.com/download/windows) and pull the default lightweight ranker: `ollama pull llama3.2:3b`.

### Automated Setup (PowerShell)
```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\backend\setup_windows.ps1
```

### Start ClipAgent AI Locally
```powershell
.\backend\run_windows.ps1
```
- Backend API & interactive docs: `http://127.0.0.1:8000/docs`
- Web dashboard: `http://localhost:3000`

### Manual Start (Alternative)
Terminal 1 (FastAPI backend):
```powershell
.\.venv\Scripts\Activate.ps1
uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```
Terminal 2 (React dashboard proxying to FastAPI):
```powershell
$env:FASTAPI_BACKEND_URL="http://127.0.0.1:8000"
npm run dev
```

---

## Acer Nitro V15 Optimization Tips

- **4 GB VRAM Profile (default)**: Keep `hardware_mode = nvidia_cuda`, `whisper_compute_type = int8_float16`, and `ollama_model = llama3.2:3b` in **System & Settings** so Whisper transcription and Ollama ranking fit comfortably without out-of-memory errors.
- **4+ Hour Long Videos**: Leave `chunk_minutes = 15` so FFmpeg extracts 16 kHz mono WAV chunks one window at a time with flat RAM usage. FFmpeg runs with `-nostdin` and `-max_muxing_queue_size 1024` for stable long-form seeks on Windows.
- **Hardware Encoding (`h264_nvenc`)**: ClipAgent AI probes `h264_nvenc` at runtime and automatically falls back to `libx264` (`veryfast`) if the NVIDIA driver or GPU session limit rejects NVENC.
- **Reclaim Disk Space Safely**: After generating and rendering clips, open **System & Settings → Local Storage & Temp Cleanup** and click **Clean Temp Chunks**. It deletes temporary WAV chunks and partial `.tmp.mp4` files while keeping your original videos and final 1080×1920 MP4 exports intact.
- **Crash-Safe Startup**: Restarting the backend automatically resets any orphaned `running`/`queued` jobs or `rendering` clips back to a retryable `failed` state.

---

## Security & Privacy Safeguards

- **No paid APIs or cloud storage**: All video files, thumbnails, audio chunks, and SQLite records remain locally under `./data`.
- **Safe command execution**: `yt-dlp`, `ffmpeg`, and `ffprobe` are always invoked with explicit argument arrays (`shell=False`).
- **Strict URL & path validation**: Only official YouTube hosts (`youtube.com`, `youtu.be`) are accepted; private/loopback addresses and non-HTTP(S) schemes are blocked; uploaded filenames are sanitized and all file reads/deletes are confined strictly inside `./data`.
- **Parameterized SQLite queries**: Every database query uses bound parameters.
- **Explicit publishing authorization**: Review mode and first-upload approval remain enabled by default.

---

## Automated Tests

Run the Python backend test suite (includes real FFmpeg/FFprobe processing tests when FFmpeg is installed):
```bash
python3 -m unittest discover -s backend/tests -v
```
Or with `pytest` inside the virtual environment:
```powershell
.\.venv\Scripts\pytest.exe backend\tests -v
```
