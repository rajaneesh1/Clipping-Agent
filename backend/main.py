"""ClipAgent AI — Local FastAPI application entry point.

Run locally on Windows via:
    uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import settings
from .database import init_db, recover_interrupted_jobs
from .routers import clips, jobs, publishing, sfx, system, videos


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.ensure_directories()
    init_db()
    recover_interrupted_jobs()
    yield


app = FastAPI(
    title="ClipAgent AI Local API",
    description="Free, locally hosted AI video clipping & publishing backend.",
    version="0.5.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Range"],
)

app.include_router(system.router)
app.include_router(videos.router)
app.include_router(jobs.router)
app.include_router(clips.router)
app.include_router(sfx.router)
app.include_router(publishing.router)
app.include_router(publishing.callback_router)
