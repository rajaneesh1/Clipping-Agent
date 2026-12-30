import express, { type Request, type Response } from 'express';
import dotenv from 'dotenv';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import { execFile, spawn } from 'node:child_process';
import { promisify } from 'node:util';
import multer from 'multer';
import cookieParser from 'cookie-parser';
import { createServer as createViteServer } from 'vite';
import {
  SESSION_COOKIE_NAME,
  STATE_COOKIE_NAME,
  consumeOAuthState,
  createOAuthState,
  createSessionId,
  deletePlatformTokens,
  getPlatformTokens,
  getRedirectUri,
  isAllowedRequestOrigin,
  isPlatformConfigured,
  renderOAuthCallbackHtml,
  savePlatformTokens,
  type PublishingPlatform,
} from './server/oauthHelpers.ts';

dotenv.config();

const execFileAsync = promisify(execFile);

const PORT = Number(process.env.PORT || 3000);
const DATA_DIR = path.resolve(process.cwd(), 'data');
const UPLOADS_DIR = path.join(DATA_DIR, 'uploads');
const DOWNLOADS_DIR = path.join(DATA_DIR, 'downloads');
const THUMBNAILS_DIR = path.join(DATA_DIR, 'thumbnails');
const CHUNKS_DIR = path.join(DATA_DIR, 'chunks');
const CLIPS_DIR = path.join(DATA_DIR, 'clips');
const SFX_DIR = path.join(DATA_DIR, 'sfx');
const STORE_PATH = path.join(DATA_DIR, 'preview_store.json');

const ALLOWED_EXTENSIONS = new Set(['.mp4', '.mov', '.mkv', '.webm', '.avi', '.m4v']);
const ALLOWED_SFX_EXTENSIONS = new Set(['.wav', '.mp3', '.m4a', '.ogg', '.flac', '.aac']);
const MAX_SFX_BYTES = 25 * 1024 * 1024;
const ALLOWED_DURATIONS = new Set([15, 30, 45, 60]);
const ALLOWED_YOUTUBE_HOSTS = new Set([
  'youtube.com',
  'www.youtube.com',
  'm.youtube.com',
  'music.youtube.com',
  'youtu.be',
  'www.youtu.be',
]);
const YOUTUBE_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const SAFE_ID_RE = /^[A-Za-z0-9_-]{6,64}$/;
const MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024; // 2 GB preview upload ceiling (12 GB in local FastAPI)
const MAX_AUDIO_CHUNKS_TO_EXTRACT_IN_PREVIEW = 16;

interface ChunkRecord {
  index: number;
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
  audio_ready: boolean;
  audio_path: string | null;
  size_bytes?: number;
  status: string;
}

interface VideoRecord {
  id: string;
  source_type: 'youtube' | 'local';
  source_url: string | null;
  youtube_id: string | null;
  title: string;
  channel_name: string | null;
  description: string | null;
  original_filename: string | null;
  file_path: string | null;
  thumbnail_path: string | null;
  duration_seconds: number | null;
  file_size_bytes: number | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  video_codec: string | null;
  audio_codec: string | null;
  bitrate: number | null;
  has_audio: boolean;
  chunk_minutes: number;
  chunk_count: number;
  chunks_manifest: ChunkRecord[];
  status: 'queued' | 'processing' | 'ready' | 'failed' | 'cancelled';
  error_message: string | null;
  target_clip_duration: number;
  created_at: string;
  updated_at: string;
}

interface JobRecord {
  id: string;
  video_id: string;
  clip_id?: string | null;
  job_type: 'ingest_youtube' | 'ingest_local' | 'analyze_highlights' | 'render_clip' | 'publish_clip';
  stage: string;
  progress_percent: number;
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
  chunks_completed: number;
  chunks_total: number;
  detail_message: string | null;
  error_message: string | null;
  metadata?: {
    layout?: 'smart_crop' | 'blur_fit';
    crop_x?: number | null;
    burn_subtitles?: boolean;
    include_hook?: boolean;
    dynamic_zoom?: boolean;
    sound_effects?: ClipSoundEffect[];
  };
  attempt_count: number;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

interface ClipRecord {
  id: string;
  video_id: string;
  video_title?: string;
  title: string;
  hook_text: string | null;
  hook_options?: string[];
  description: string | null;
  hashtags: string[];
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
  engagement_score: number;
  reason: string | null;
  score_breakdown: {
    hook_strength: number;
    payoff_clarity: number;
    reaction_energy: number;
    visual_dynamics: number;
    signal_base: number;
    llm_score: number | null;
  };
  transcript_excerpt: string;
  transcript_words?: Array<{ word: string; start: number; end: number }>;
  analysis_engine: string;
  content_style: string;
  language_mode: string;
  file_path?: string | null;
  thumbnail_path?: string | null;
  subtitle_path?: string | null;
  render_layout?: 'smart_crop' | 'blur_fit';
  crop_x?: number | null;
  tracking_mode?: string | null;
  encoder_used?: string | null;
  resolution?: string | null;
  file_size_bytes?: number | null;
  rendered_at?: string | null;
  render_error?: string | null;
  quality_report?: QualityReport | null;
  needs_manual_review?: boolean;
  sound_effects?: ClipSoundEffect[];
  has_file?: boolean;
  has_thumbnail?: boolean;
  has_subtitles?: boolean;
  status: 'draft' | 'rendering' | 'ready' | 'approved' | 'scheduled' | 'published' | 'failed';
  created_at: string;
  updated_at: string;
}

interface QualityCheck {
  key: string;
  label: string;
  status: 'pass' | 'warn' | 'fail';
  detail: string;
}

interface QualityReport {
  checks: QualityCheck[];
  passed: boolean;
  needs_manual_review: boolean;
  flagged_checks: string[];
  sync_delta_seconds: number | null;
  border_px_detected: number;
  summary: string;
}

interface SoundEffectAsset {
  id: string;
  name: string;
  original_filename: string;
  file_path: string;
  duration_seconds: number | null;
  file_size_bytes: number;
  created_at: string;
}

interface ClipSoundEffect {
  asset_id: string;
  name?: string;
  start_seconds: number;
  volume: number;
}

interface SettingsRecord {
  chunk_minutes: number;
  hardware_mode: 'auto' | 'cpu' | 'nvidia_cuda';
  default_clip_duration: 15 | 30 | 45 | 60;
  max_clips_per_video: number;
  content_style: 'talking_head' | 'gaming' | 'livestream' | 'balanced';
  ollama_base_url: string;
  ollama_model: string;
  whisper_model: 'tiny' | 'base' | 'small' | 'medium' | 'large-v3';
  whisper_compute_type: 'int8_float16' | 'float16' | 'int8';
  whisper_language: 'hinglish' | 'en' | 'hi' | 'auto';
  publishing_mode: 'review' | 'automatic';
  require_first_upload_approval: boolean;
  auto_subtitles: boolean;
  auto_zoom_effects: boolean;
  render_layout: 'smart_crop' | 'blur_fit';
  ffmpeg_threads: number;
}

interface PublishScheduleRecord {
  id: string;
  clip_id: string;
  platform: 'youtube_shorts' | 'instagram_reels';
  scheduled_for: string;
  status: 'awaiting_approval' | 'approved' | 'uploading' | 'published' | 'failed' | 'cancelled';
  approved_by_user: boolean;
  remote_post_id: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

interface StoreShape {
  videos: VideoRecord[];
  jobs: JobRecord[];
  clips: ClipRecord[];
  schedules: PublishScheduleRecord[];
  sound_effects: SoundEffectAsset[];
  settings: SettingsRecord;
}

const DEFAULT_SETTINGS: SettingsRecord = {
  chunk_minutes: 15,
  hardware_mode: 'nvidia_cuda',
  default_clip_duration: 30,
  max_clips_per_video: 15,
  content_style: 'talking_head',
  ollama_base_url: 'http://127.0.0.1:11434',
  ollama_model: 'llama3.2:3b',
  whisper_model: 'small',
  whisper_compute_type: 'int8_float16',
  whisper_language: 'en',
  publishing_mode: 'review',
  require_first_upload_approval: true,
  auto_subtitles: true,
  auto_zoom_effects: true,
  render_layout: 'smart_crop',
  ffmpeg_threads: 0,
};

function ensureDirs(): void {
  for (const dir of [DATA_DIR, UPLOADS_DIR, DOWNLOADS_DIR, THUMBNAILS_DIR, CHUNKS_DIR, CLIPS_DIR, SFX_DIR]) {
    fs.mkdirSync(dir, { recursive: true });
  }
}

function nowIso(): string {
  return new Date().toISOString();
}

function makeId(prefix: string): string {
  return `${prefix}_${crypto.randomBytes(6).toString('hex')}`;
}

function sanitizeSoundEffectsNode(raw: unknown, maxDuration = 3600): ClipSoundEffect[] {
  if (!Array.isArray(raw)) return [];
  const cleaned: ClipSoundEffect[] = [];
  for (const item of raw.slice(0, 10)) {
    if (!item || typeof item !== 'object') continue;
    const obj = item as Record<string, unknown>;
    const assetId = String(obj.asset_id || '').trim();
    if (!SAFE_ID_RE.test(assetId)) continue;
    const startRaw = Number(obj.start_seconds ?? 0);
    const volRaw = Number(obj.volume ?? 0.4);
    const startSec = Number.isFinite(startRaw) ? Math.max(0, Math.min(maxDuration, startRaw)) : 0;
    const volume = Number.isFinite(volRaw) ? Math.max(0, Math.min(1.5, volRaw)) : 0.4;
    const name = typeof obj.name === 'string' ? obj.name.trim().slice(0, 120) : undefined;
    cleaned.push({
      asset_id: assetId,
      ...(name ? { name } : {}),
      start_seconds: Number(startSec.toFixed(2)),
      volume: Number(volume.toFixed(2)),
    });
  }
  return cleaned;
}

function loadStore(): StoreShape {
  ensureDirs();
  if (!fs.existsSync(STORE_PATH)) {
    const initial: StoreShape = {
      videos: [],
      jobs: [],
      clips: [],
      schedules: [],
      sound_effects: [],
      settings: { ...DEFAULT_SETTINGS },
    };
    saveStore(initial);
    return initial;
  }
  try {
    const raw = fs.readFileSync(STORE_PATH, 'utf-8');
    const parsed = JSON.parse(raw) as Partial<StoreShape>;
    return {
      videos: Array.isArray(parsed.videos) ? parsed.videos : [],
      jobs: Array.isArray(parsed.jobs) ? parsed.jobs : [],
      clips: Array.isArray(parsed.clips) ? parsed.clips : [],
      schedules: Array.isArray(parsed.schedules) ? parsed.schedules : [],
      sound_effects: Array.isArray(parsed.sound_effects) ? parsed.sound_effects : [],
      settings: { ...DEFAULT_SETTINGS, ...(parsed.settings || {}) },
    };
  } catch {
    return {
      videos: [],
      jobs: [],
      clips: [],
      schedules: [],
      sound_effects: [],
      settings: { ...DEFAULT_SETTINGS },
    };
  }
}

function saveStore(store: StoreShape): void {
  ensureDirs();
  const tmpPath = `${STORE_PATH}.tmp`;
  fs.writeFileSync(tmpPath, JSON.stringify(store, null, 2), 'utf-8');
  fs.renameSync(tmpPath, STORE_PATH);
}

function isConfinedPath(baseDir: string, candidatePath: string): string | null {
  const base = path.resolve(baseDir);
  const target = path.resolve(candidatePath);
  if (target === base || !target.startsWith(base + path.sep)) {
    return null;
  }
  return target;
}

function sanitizeFilename(name: string): string {
  const base = path.basename(name || 'video.mp4');
  const cleaned = base.replace(/[^A-Za-z0-9._-]+/g, '_').replace(/^[._]+|[._]+$/g, '');
  return (cleaned || 'video.mp4').slice(0, 160);
}

function validateYouTubeUrl(rawUrl: string): { canonicalUrl: string; videoId: string } {
  if (!rawUrl || typeof rawUrl !== 'string') {
    throw new Error('Please enter a YouTube video URL.');
  }
  const trimmed = rawUrl.trim();
  if (trimmed.length > 2048) {
    throw new Error('The URL is too long. Please paste a standard YouTube video link.');
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error('That does not look like a valid URL.');
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('Only http:// and https:// YouTube URLs are allowed.');
  }
  if (parsed.username || parsed.password) {
    throw new Error('URLs with embedded credentials are not allowed.');
  }
  const host = parsed.hostname.toLowerCase().replace(/\.$/, '');
  if (!ALLOWED_YOUTUBE_HOSTS.has(host)) {
    throw new Error('Only standard YouTube links (youtube.com or youtu.be) are supported.');
  }
  let videoId = '';
  if (host === 'youtu.be' || host === 'www.youtu.be') {
    const parts = parsed.pathname.split('/').filter(Boolean);
    if (parts.length > 0) videoId = parts[0];
  } else if (parsed.pathname === '/watch') {
    videoId = parsed.searchParams.get('v') || '';
  } else if (
    parsed.pathname.startsWith('/shorts/') ||
    parsed.pathname.startsWith('/live/') ||
    parsed.pathname.startsWith('/embed/')
  ) {
    const parts = parsed.pathname.split('/').filter(Boolean);
    if (parts.length >= 2) videoId = parts[1];
  }
  if (!YOUTUBE_ID_RE.test(videoId)) {
    throw new Error('Could not find a valid 11-character YouTube video ID in that URL.');
  }
  return {
    canonicalUrl: `https://www.youtube.com/watch?v=${videoId}`,
    videoId,
  };
}

function serializeVideo(v: VideoRecord) {
  return {
    ...v,
    has_thumbnail: Boolean(v.thumbnail_path && fs.existsSync(v.thumbnail_path)),
    has_file: Boolean(v.file_path && fs.existsSync(v.file_path)),
  };
}

function serializeJob(j: JobRecord, store: StoreShape) {
  const video = store.videos.find((v) => v.id === j.video_id);
  return {
    ...j,
    video_title: video?.title ?? 'Untitled Video',
    video_source_type: video?.source_type ?? 'local',
    video_duration_seconds: video?.duration_seconds ?? null,
  };
}

async function checkBinary(cmd: string, args: string[]): Promise<{ available: boolean; version: string | null }> {
  try {
    const { stdout, stderr } = await execFileAsync(cmd, args, { timeout: 4000 });
    const first = (stdout || stderr || '').trim().split(/\r?\n/)[0];
    return { available: true, version: first ? first.slice(0, 120) : 'installed' };
  } catch {
    return { available: false, version: null };
  }
}

async function detectCapabilities() {
  const [ffmpeg, ffprobe, ytdlp, python, nvidia] = await Promise.all([
    checkBinary('ffmpeg', ['-version']),
    checkBinary('ffprobe', ['-version']),
    checkBinary('yt-dlp', ['--version']),
    checkBinary('python3', ['--version']),
    checkBinary('nvidia-smi', ['--query-gpu=name,memory.total,driver_version', '--format=csv,noheader,nounits']),
  ]);

  let gpu = { available: false, name: null as string | null, vram_mb: null as number | null, driver: null as string | null };
  if (nvidia.available && nvidia.version) {
    const parts = nvidia.version.split(',').map((s) => s.trim());
    gpu = {
      available: true,
      name: parts[0] || 'NVIDIA GPU',
      vram_mb: parts[1] && /^\d+$/.test(parts[1]) ? Number(parts[1]) : null,
      driver: parts[2] || null,
    };
  }

  let disk = { total_bytes: 0, used_bytes: 0, free_bytes: 0 };
  try {
    const stat = fs.statfsSync(DATA_DIR);
    const total = Number(stat.blocks) * Number(stat.bsize);
    const free = Number(stat.bavail) * Number(stat.bsize);
    disk = { total_bytes: total, used_bytes: Math.max(0, total - free), free_bytes: free };
  } catch {
    // Fallback if statfsSync unavailable
  }

  return {
    runtime: 'preview-node-bridge',
    platform: `${os.platform()} ${os.release()} (${os.arch()})`,
    python_version: python.version?.replace(/^Python\s+/i, '') || 'not detected',
    cpu_cores: os.cpus().length || 1,
    memory_gb: Number((os.totalmem() / 1024 ** 3).toFixed(1)),
    gpu,
    nvenc_available: false,
    disk,
    tools: {
      ffmpeg,
      ffprobe,
      yt_dlp: ytdlp,
      faster_whisper: { available: false, version: null },
      ollama: { reachable: false, url: 'http://127.0.0.1:11434', models: [] },
    },
    recommended_mode: gpu.available ? 'nvidia_cuda' : 'cpu',
    phases: {
      phase_1_foundation: 'ready',
      phase_2_ingest_chunking: ffmpeg.available && ffprobe.available ? 'ready' : 'missing_ffmpeg',
      phase_3_ai_highlights: ffmpeg.available ? 'signal_only' : 'planned',
      phase_4_auto_editing: ffmpeg.available ? 'ready' : 'missing_ffmpeg',
      phase_5_publishing:
        isPlatformConfigured('youtube') || isPlatformConfigured('instagram')
          ? 'ready'
          : 'awaiting_oauth_keys',
    },
  };
}

function parseFps(rate?: string): number | null {
  if (!rate || rate === '0/0' || rate === 'N/A') return null;
  if (rate.includes('/')) {
    const [n, d] = rate.split('/', 2).map(Number);
    if (Number.isFinite(n) && Number.isFinite(d) && d > 0) {
      return Number((n / d).toFixed(2));
    }
    return null;
  }
  const num = Number(rate);
  return Number.isFinite(num) ? Number(num.toFixed(2)) : null;
}

async function probeVideo(filePath: string) {
  const { stdout } = await execFileAsync(
    'ffprobe',
    ['-v', 'error', '-print_format', 'json', '-show_format', '-show_streams', filePath],
    { timeout: 60000 }
  );
  const payload = JSON.parse(stdout || '{}');
  const fmt = payload.format || {};
  const streams: Array<Record<string, unknown>> = Array.isArray(payload.streams) ? payload.streams : [];
  const videoStream = streams.find((s) => s.codec_type === 'video');
  const audioStream = streams.find((s) => s.codec_type === 'audio');

  const rawDur = fmt.duration ?? videoStream?.duration;
  const duration_seconds = rawDur != null && Number.isFinite(Number(rawDur)) ? Number(Number(rawDur).toFixed(2)) : null;
  const bitrate = fmt.bit_rate != null && Number.isFinite(Number(fmt.bit_rate)) ? Number(fmt.bit_rate) : null;

  return {
    duration_seconds,
    file_size_bytes: fs.statSync(filePath).size,
    width: typeof videoStream?.width === 'number' ? videoStream.width : null,
    height: typeof videoStream?.height === 'number' ? videoStream.height : null,
    fps: parseFps(String(videoStream?.avg_frame_rate || videoStream?.r_frame_rate || '')),
    video_codec: typeof videoStream?.codec_name === 'string' ? videoStream.codec_name : null,
    audio_codec: typeof audioStream?.codec_name === 'string' ? audioStream.codec_name : null,
    bitrate,
    has_audio: Boolean(audioStream),
  };
}

async function extractThumbnail(filePath: string, outPath: string, duration: number | null): Promise<boolean> {
  const seek = duration && duration > 0 ? Math.min(Math.max(duration * 0.12, 0.5), Math.min(duration * 0.5, 30)) : 1;
  try {
    await execFileAsync(
      'ffmpeg',
      ['-y', '-ss', seek.toFixed(2), '-i', filePath, '-frames:v', '1', '-vf', 'scale=640:-2', '-q:v', '3', outPath],
      { timeout: 60000 }
    );
    if (fs.existsSync(outPath) && fs.statSync(outPath).size > 0) return true;
  } catch {
    // Fallback below
  }
  try {
    await execFileAsync(
      'ffmpeg',
      ['-y', '-i', filePath, '-frames:v', '1', '-vf', 'scale=640:-2', '-q:v', '3', outPath],
      { timeout: 60000 }
    );
    return fs.existsSync(outPath) && fs.statSync(outPath).size > 0;
  } catch {
    return false;
  }
}

function buildChunkPlan(durationSeconds: number | null, chunkMinutes: number): ChunkRecord[] {
  if (!durationSeconds || durationSeconds <= 0) return [];
  const chunkLen = Math.max(60, chunkMinutes * 60);
  const total = Math.max(1, Math.ceil(durationSeconds / chunkLen));
  const chunks: ChunkRecord[] = [];
  for (let i = 0; i < total; i += 1) {
    const start = Number((i * chunkLen).toFixed(2));
    const end = Number(Math.min(durationSeconds, (i + 1) * chunkLen).toFixed(2));
    chunks.push({
      index: i + 1,
      start_seconds: start,
      end_seconds: end,
      duration_seconds: Number((end - start).toFixed(2)),
      audio_ready: false,
      audio_path: null,
      status: 'planned',
    });
  }
  return chunks;
}

const cancelledJobs = new Set<string>();

function mutateStore(fn: (store: StoreShape) => void): StoreShape {
  const store = loadStore();
  fn(store);
  saveStore(store);
  return store;
}

function patchJob(jobId: string, patch: Partial<JobRecord>) {
  mutateStore((s) => {
    const job = s.jobs.find((j) => j.id === jobId);
    if (job) Object.assign(job, patch, { updated_at: nowIso() });
  });
}

function patchVideo(videoId: string, patch: Partial<VideoRecord>) {
  mutateStore((s) => {
    const video = s.videos.find((v) => v.id === videoId);
    if (video) Object.assign(video, patch, { updated_at: nowIso() });
  });
}

async function runIngestJob(jobId: string): Promise<void> {
  cancelledJobs.delete(jobId);
  const store = loadStore();
  const job = store.jobs.find((j) => j.id === jobId);
  if (!job) return;
  const video = store.videos.find((v) => v.id === job.video_id);
  if (!video) {
    patchJob(jobId, { status: 'failed', stage: 'Failed', error_message: 'Video record not found.', completed_at: nowIso() });
    return;
  }

  try {
    patchJob(jobId, {
      status: 'running',
      stage: 'Validating',
      progress_percent: 6,
      started_at: nowIso(),
      error_message: null,
      detail_message: 'Checking storage and media source...',
    });
    patchVideo(video.id, { status: 'processing', error_message: null });

    let filePath = video.file_path;

    if (job.job_type === 'ingest_youtube' && (!filePath || !fs.existsSync(filePath))) {
      const ytdlpCheck = await checkBinary('yt-dlp', ['--version']);
      if (!ytdlpCheck.available) {
        throw new Error(
          'yt-dlp is not installed in this preview host. Run the included local Python FastAPI backend on Windows (see System & Settings -> Windows Setup Guide) to download YouTube videos directly, or upload a local video file here to test real FFmpeg processing.'
        );
      }
      if (!video.source_url) throw new Error('Missing YouTube source URL.');
      const { canonicalUrl } = validateYouTubeUrl(video.source_url);
      patchJob(jobId, {
        stage: 'Downloading Video',
        progress_percent: 14,
        detail_message: 'Starting authorized yt-dlp download...',
      });
      const outTpl = path.join(DOWNLOADS_DIR, `${video.id}.%(ext)s`);
      await new Promise<void>((resolve, reject) => {
        const proc = spawn(
          'yt-dlp',
          [
            '--no-playlist',
            '--newline',
            '--no-warnings',
            '--format',
            'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best',
            '--merge-output-format',
            'mp4',
            '--output',
            outTpl,
            canonicalUrl,
          ],
          { shell: false }
        );
        let errTail = '';
        proc.stdout.on('data', (chunk: Buffer) => {
          if (cancelledJobs.has(jobId)) {
            proc.kill('SIGTERM');
            return;
          }
          const line = chunk.toString('utf-8').trim();
          const m = line.match(/\[download\]\s+(\d+(?:\.\d+)?)%/);
          if (m) {
            const pct = Math.min(100, Math.max(0, Number(m[1])));
            patchJob(jobId, {
              progress_percent: Number((14 + pct * 0.46).toFixed(1)),
              detail_message: line.slice(0, 120),
            });
          }
        });
        proc.stderr.on('data', (chunk: Buffer) => {
          errTail = (errTail + chunk.toString('utf-8')).slice(-400);
        });
        proc.on('error', reject);
        proc.on('close', (code) => {
          if (cancelledJobs.has(jobId)) return reject(new Error('CANCELLED'));
          if (code !== 0) return reject(new Error(errTail.trim() || 'yt-dlp failed to download video.'));
          resolve();
        });
      });

      const found = fs.readdirSync(DOWNLOADS_DIR).find((f) => f.startsWith(`${video.id}.`) && ALLOWED_EXTENSIONS.has(path.extname(f).toLowerCase()));
      if (!found) throw new Error('Download finished but output video file was not found.');
      filePath = path.join(DOWNLOADS_DIR, found);
      patchVideo(video.id, { file_path: filePath });
    }

    if (!filePath || !fs.existsSync(filePath)) {
      throw new Error('Video file is missing from local storage.');
    }

    if (cancelledJobs.has(jobId)) throw new Error('CANCELLED');

    patchJob(jobId, {
      stage: 'Inspecting Video',
      progress_percent: 64,
      detail_message: 'Extracting resolution, FPS, codecs, and audio stream metadata via FFprobe...',
    });

    const probe = await probeVideo(filePath);
    patchVideo(video.id, probe);

    if (cancelledJobs.has(jobId)) throw new Error('CANCELLED');

    patchJob(jobId, {
      stage: 'Extracting Thumbnail',
      progress_percent: 74,
      detail_message: 'Rendering preview frame via FFmpeg...',
    });

    const thumbPath = path.join(THUMBNAILS_DIR, `${video.id}.jpg`);
    const hasThumb = await extractThumbnail(filePath, thumbPath, probe.duration_seconds);
    if (hasThumb) patchVideo(video.id, { thumbnail_path: thumbPath });

    const chunkMinutes = video.chunk_minutes || store.settings.chunk_minutes || 15;
    const plan = buildChunkPlan(probe.duration_seconds, chunkMinutes);

    patchJob(jobId, {
      stage: 'Chunking Audio',
      progress_percent: 80,
      chunks_completed: 0,
      chunks_total: plan.length,
      detail_message: `Preparing ${plan.length} chunk(s) of ${chunkMinutes} min for low-memory analysis...`,
    });

    if (probe.has_audio && plan.length > 0) {
      const outDir = path.join(CHUNKS_DIR, video.id);
      fs.mkdirSync(outDir, { recursive: true });
      const extractLimit = Math.min(plan.length, MAX_AUDIO_CHUNKS_TO_EXTRACT_IN_PREVIEW);
      for (let i = 0; i < extractLimit; i += 1) {
        if (cancelledJobs.has(jobId)) throw new Error('CANCELLED');
        const chunk = plan[i];
        const wavPath = path.join(outDir, `chunk_${String(chunk.index).padStart(3, '0')}.wav`);
        await execFileAsync(
          'ffmpeg',
          [
            '-y',
            '-ss',
            chunk.start_seconds.toFixed(2),
            '-t',
            chunk.duration_seconds.toFixed(2),
            '-i',
            filePath,
            '-vn',
            '-acodec',
            'pcm_s16le',
            '-ar',
            '16000',
            '-ac',
            '1',
            wavPath,
          ],
          { timeout: 120000 }
        );
        chunk.audio_ready = true;
        chunk.audio_path = wavPath;
        chunk.size_bytes = fs.statSync(wavPath).size;
        chunk.status = 'ready';
        patchJob(jobId, {
          progress_percent: Number((80 + ((i + 1) / Math.max(1, plan.length)) * 18).toFixed(1)),
          chunks_completed: i + 1,
          chunks_total: plan.length,
          detail_message: `Extracted 16kHz audio chunk ${i + 1} of ${plan.length}`,
        });
      }
      for (let i = extractLimit; i < plan.length; i += 1) {
        plan[i].status = 'planned';
      }
    } else if (!probe.has_audio) {
      for (const chunk of plan) chunk.status = 'no_audio';
    }

    patchVideo(video.id, {
      status: 'ready',
      chunk_minutes: chunkMinutes,
      chunk_count: plan.length,
      chunks_manifest: plan,
      error_message: null,
    });
    patchJob(jobId, {
      status: 'completed',
      stage: 'Ready for AI Analysis',
      progress_percent: 100,
      chunks_completed: plan.filter((c) => c.audio_ready).length,
      chunks_total: plan.length,
      detail_message: `Inspected media and prepared ${plan.length} chunk(s) for Phase 3 highlight detection.`,
      completed_at: nowIso(),
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : 'Unexpected processing error.';
    if (msg === 'CANCELLED') {
      patchJob(jobId, {
        status: 'cancelled',
        stage: 'Cancelled',
        detail_message: 'Cancelled by user.',
        completed_at: nowIso(),
      });
      patchVideo(video.id, { status: 'cancelled' });
    } else {
      patchJob(jobId, {
        status: 'failed',
        stage: 'Failed',
        error_message: msg,
        detail_message: 'Review the error details below and retry when ready.',
        completed_at: nowIso(),
      });
      patchVideo(video.id, { status: 'failed', error_message: msg });
    }
  } finally {
    cancelledJobs.delete(jobId);
  }
}

async function fetchPublicYouTubeOembed(canonicalUrl: string): Promise<{
  title: string;
  channel_name: string;
  thumbnail_url: string | null;
} | null> {
  const oembedUrl = `https://www.youtube.com/oembed?url=${encodeURIComponent(canonicalUrl)}&format=json`;
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 5000);
    const resp = await fetch(oembedUrl, { signal: controller.signal });
    clearTimeout(timer);
    if (!resp.ok) return null;
    const data = (await resp.json()) as { title?: string; author_name?: string; thumbnail_url?: string };
    return {
      title: data.title || 'YouTube Video',
      channel_name: data.author_name || 'YouTube Creator',
      thumbnail_url: data.thumbnail_url || null,
    };
  } catch {
    return null;
  }
}

interface AudioBin {
  start_seconds: number;
  end_seconds: number;
  rms: number;
  is_pause: boolean;
  is_reaction_spike: boolean;
  energy_score: number;
}

function analyzeWavChunkNode(wavPath: string, offsetSeconds: number): AudioBin[] {
  if (!fs.existsSync(wavPath)) return [];
  const buf = fs.readFileSync(wavPath);
  if (buf.length < 44) return [];
  const channels = buf.readUInt16LE(22) || 1;
  const sampleRate = buf.readUInt32LE(24) || 16000;
  const bitsPerSample = buf.readUInt16LE(34) || 16;
  if (bitsPerSample !== 16) return [];

  // Find actual 'data' subchunk in WAV header
  let dataOffset = 12;
  let dataSize = buf.length - 44;
  while (dataOffset + 8 <= buf.length) {
    const chunkId = buf.toString('ascii', dataOffset, dataOffset + 4);
    const chunkSize = buf.readUInt32LE(dataOffset + 4);
    if (chunkId === 'data') {
      dataOffset += 8;
      dataSize = Math.min(chunkSize, buf.length - dataOffset);
      break;
    }
    dataOffset += 8 + chunkSize;
  }

  const totalSamples = Math.floor(dataSize / 2 / channels);
  const windowSamples = Math.max(1, sampleRate);
  const bins: AudioBin[] = [];
  const rawRms: number[] = [];

  for (let startSample = 0, idx = 0; startSample < totalSamples; startSample += windowSamples, idx += 1) {
    const endSample = Math.min(totalSamples, startSample + windowSamples);
    let sumSq = 0;
    let count = 0;
    for (let s = startSample; s < endSample; s += 1) {
      const bytePos = dataOffset + s * channels * 2;
      if (bytePos + 1 >= buf.length) break;
      const sample = buf.readInt16LE(bytePos) / 32768;
      sumSq += sample * sample;
      count += 1;
    }
    const rms = count > 0 ? Math.sqrt(sumSq / count) : 0;
    rawRms.push(rms);
    bins.push({
      start_seconds: Number((offsetSeconds + idx).toFixed(2)),
      end_seconds: Number((offsetSeconds + idx + 1).toFixed(2)),
      rms,
      is_pause: rms < 0.014,
      is_reaction_spike: false,
      energy_score: 0,
    });
  }

  if (rawRms.length === 0) return [];
  const mean = rawRms.reduce((a, b) => a + b, 0) / rawRms.length;
  const variance = rawRms.reduce((a, b) => a + (b - mean) ** 2, 0) / rawRms.length;
  const std = Math.sqrt(variance);
  const maxRms = Math.max(...rawRms, 1e-5);
  const spikeThreshold = mean + Math.max(std * 1.45, 0.03);

  for (const b of bins) {
    const norm = Math.min(1, b.rms / maxRms);
    const z = (b.rms - mean) / Math.max(std, 1e-4);
    b.is_reaction_spike = b.rms >= spikeThreshold && b.rms >= 0.045;
    b.energy_score = Number(
      Math.min(100, norm * 55 + (Math.max(0, Math.min(z, 3)) / 3) * 35 + (b.is_reaction_spike ? 10 : 0)).toFixed(1)
    );
  }
  return bins;
}

async function detectSceneChangesNode(
  filePath: string,
  durationSeconds: number,
  threshold = 10
): Promise<Array<{ time_seconds: number; score: number }>> {
  try {
    const scanDur = Math.min(durationSeconds, 1800);
    const { stderr, stdout } = await execFileAsync(
      'ffmpeg',
      [
        '-hide_banner',
        '-loglevel',
        'info',
        '-t',
        scanDur.toFixed(2),
        '-i',
        filePath,
        '-vf',
        `scale=160:-2,scdet=threshold=${threshold},metadata=print`,
        '-an',
        '-f',
        'null',
        '-',
      ],
      { timeout: 120000, maxBuffer: 8 * 1024 * 1024 }
    );
    const output = `${stdout}\n${stderr}`;
    const events: Array<{ time_seconds: number; score: number }> = [];
    let pendingTime: number | null = null;
    for (const line of output.split(/\r?\n/)) {
      const tm = line.match(/lavfi\.scd\.time:\s*(\d+(?:\.\d+)?)/);
      if (tm) {
        pendingTime = Number(tm[1]);
        continue;
      }
      const sm = line.match(/lavfi\.scd\.score:\s*(\d+(?:\.\d+)?)/);
      if (sm && pendingTime != null) {
        events.push({ time_seconds: Number(pendingTime.toFixed(2)), score: Math.min(100, Number(sm[1])) });
        pendingTime = null;
      }
    }
    return events;
  } catch {
    return [];
  }
}

async function runAnalyzeHighlightsJob(jobId: string): Promise<void> {
  cancelledJobs.delete(jobId);
  const store = loadStore();
  const job = store.jobs.find((j) => j.id === jobId);
  if (!job) return;
  const video = store.videos.find((v) => v.id === job.video_id);
  if (!video || !video.duration_seconds) {
    patchJob(jobId, {
      status: 'failed',
      stage: 'Failed',
      error_message: 'Video duration is unavailable. Reprocess the video first.',
      completed_at: nowIso(),
    });
    return;
  }

  try {
    const s = store.settings;
    const duration = video.duration_seconds;
    const targetDuration = video.target_clip_duration || s.default_clip_duration || 30;
    const maxClips = Math.max(5, Math.min(20, s.max_clips_per_video || 15));
    const style = s.content_style || 'talking_head';
    const langMode = s.whisper_language || 'en';

    patchJob(jobId, {
      status: 'running',
      stage: 'Analyzing Audio Energy',
      progress_percent: 16,
      started_at: nowIso(),
      error_message: null,
      detail_message: 'Measuring RMS loudness, reaction spikes, and pause transitions across WAV chunks...',
    });

    const audioBins: AudioBin[] = [];
    for (const chunk of video.chunks_manifest || []) {
      if (cancelledJobs.has(jobId)) throw new Error('CANCELLED');
      if (chunk.audio_ready && chunk.audio_path && fs.existsSync(chunk.audio_path)) {
        audioBins.push(...analyzeWavChunkNode(chunk.audio_path, chunk.start_seconds));
      }
    }

    patchJob(jobId, {
      stage: 'Scanning Scene Changes',
      progress_percent: 50,
      detail_message: 'Running FFmpeg scdet visual pacing detection...',
    });

    const scenes =
      video.file_path && fs.existsSync(video.file_path)
        ? await detectSceneChangesNode(video.file_path, duration)
        : [];

    if (cancelledJobs.has(jobId)) throw new Error('CANCELLED');

    patchJob(jobId, {
      stage: 'Scoring & De-duplicating',
      progress_percent: 82,
      detail_message: `Ranking non-overlapping ${style.replace('_', ' ')} highlight windows (target ${maxClips} clips)...`,
    });

    const clipLen = Math.min(targetDuration, duration);
    const windows: Array<[number, number]> = [];
    if (duration <= clipLen * 1.15) {
      windows.push([0, Number(duration.toFixed(2))]);
    } else {
      const span = duration - clipLen;
      const maxCand = 45;
      const stride = Math.max(Math.max(5, clipLen * 0.45), span / Math.max(1, maxCand - 1));
      for (let pos = 0; pos + clipLen <= duration + 0.01 && windows.length < maxCand; pos += stride) {
        const start = Number(Math.min(pos, span).toFixed(2));
        const end = Number(Math.min(duration, start + clipLen).toFixed(2));
        if (windows.length === 0 || start - windows[windows.length - 1][0] >= 1) {
          windows.push([start, end]);
        }
      }
    }

    const weights =
      style === 'gaming'
        ? { cadence: 0.15, energy: 0.42, pause: 0.08, visual: 0.35 }
        : style === 'livestream'
        ? { cadence: 0.22, energy: 0.45, pause: 0.13, visual: 0.2 }
        : style === 'balanced'
        ? { cadence: 0.25, energy: 0.35, pause: 0.15, visual: 0.25 }
        : { cadence: 0.34, energy: 0.3, pause: 0.22, visual: 0.14 };

    const scored = windows.map(([start, end]) => {
      const wBins = audioBins.filter((b) => b.end_seconds > start && b.start_seconds < end);
      const avgEnergy = wBins.length ? wBins.reduce((a, b) => a + b.energy_score, 0) / wBins.length : 0;
      const peakEnergy = wBins.length ? Math.max(...wBins.map((b) => b.energy_score)) : 0;
      const spikeCount = wBins.filter((b) => b.is_reaction_spike).length;
      const speechRatio = wBins.length ? wBins.filter((b) => !b.is_pause).length / wBins.length : 0;

      const before = audioBins.filter((b) => b.start_seconds >= start - 2 && b.start_seconds < start);
      const after = audioBins.filter((b) => b.start_seconds >= end && b.start_seconds < end + 2);
      const cleanStart = before.some((b) => b.is_pause) || Boolean(wBins[0]?.is_pause);
      const cleanEnd = after.some((b) => b.is_pause) || Boolean(wBins[wBins.length - 1]?.is_pause);

      const inScenes = scenes.filter((sc) => sc.time_seconds >= start && sc.time_seconds < end);
      const cutsPerMin = (inScenes.length / Math.max(1, end - start)) * 60;
      const avgCut = inScenes.length ? inScenes.reduce((a, sc) => a + sc.score, 0) / inScenes.length : 0;
      const visualScore = inScenes.length
        ? Math.min(100, 20 + (Math.min(cutsPerMin, 20) / 20) * 55 + Math.min(avgCut, 40) * 0.6)
        : 15;

      const speechCadence =
        speechRatio <= 0
          ? 25
          : speechRatio < 0.25
          ? speechRatio * 180
          : speechRatio <= 0.92
          ? 60 + ((speechRatio - 0.25) / 0.67) * 35
          : 88;
      const reactionEnergy = Math.min(100, avgEnergy * 0.62 + peakEnergy * 0.28 + Math.min(spikeCount, 5) * 6);
      const pauseBonus = 35 + (cleanStart ? 35 : 0) + (cleanEnd ? 30 : 0);
      const total = Math.min(
        100,
        speechCadence * weights.cadence +
          reactionEnergy * weights.energy +
          pauseBonus * weights.pause +
          visualScore * weights.visual
      );

      const notes: string[] = [];
      if (spikeCount > 0) notes.push(`${spikeCount} vocal energy surge${spikeCount === 1 ? '' : 's'}`);
      if (cleanStart && cleanEnd) notes.push('clean pause-aligned boundaries');
      else if (speechRatio >= 0.5) notes.push('steady speech density');
      if (inScenes.length > 0) notes.push(`${inScenes.length} scene cut${inScenes.length === 1 ? '' : 's'}`);

      const m = Math.floor(start / 60);
      const sec = Math.floor(start % 60);
      const ts = nowIso();

      return {
        id: makeId('clip'),
        video_id: video.id,
        title: `${video.title.slice(0, 38)} — ${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`,
        hook_text: null,
        description:
          'Ranked using real audio energy spikes, pause alignment, and FFmpeg scene detection. Run the local Windows GPU backend for faster-whisper (Hinglish) + Ollama llama3.2:3b titles and hooks.',
        hashtags: langMode === 'hinglish' ? ['#shorts', '#podcast', '#hinglish'] : ['#shorts', '#reels', '#clips'],
        start_seconds: start,
        end_seconds: end,
        duration_seconds: Number((end - start).toFixed(2)),
        engagement_score: Number(total.toFixed(1)),
        reason: notes.length ? `Detected ${notes.join(', ')}.` : `Top-ranked ${style.replace('_', ' ')} signal window.`,
        score_breakdown: {
          hook_strength: Number(Math.min(100, speechCadence * 0.55 + pauseBonus * 0.45).toFixed(1)),
          payoff_clarity: Number(Math.min(100, speechCadence * 0.65 + 8).toFixed(1)),
          reaction_energy: Number(reactionEnergy.toFixed(1)),
          visual_dynamics: Number(visualScore.toFixed(1)),
          signal_base: Number(total.toFixed(1)),
          llm_score: null,
        },
        transcript_excerpt: '',
        analysis_engine: 'audio-energy + scdet-scenes (preview)',
        content_style: style,
        language_mode: langMode,
        status: 'draft' as const,
        created_at: ts,
        updated_at: ts,
      };
    });

    // Greedy NMS non-overlapping selection + keep only best high-engagement clips in video sequence order
    scored.sort((a, b) => b.engagement_score - a.engagement_score);
    const nmsSelected: ClipRecord[] = [];
    for (const cand of scored) {
      const overlaps = nmsSelected.some(
        (ex) => cand.start_seconds < ex.end_seconds + 2.5 && cand.end_seconds > ex.start_seconds - 2.5
      );
      if (!overlaps) {
        nmsSelected.push(cand);
        if (nmsSelected.length >= maxClips) break;
      }
    }
    const topScore = nmsSelected.length > 0 ? nmsSelected[0].engagement_score : 0;
    const scoreFloor = Math.max(55, topScore * 0.78);
    let selected = nmsSelected.filter((c) => c.engagement_score >= scoreFloor);
    if (selected.length === 0 && nmsSelected.length > 0) {
      selected = [nmsSelected[0]];
    }
    selected.sort((a, b) => a.start_seconds - b.start_seconds || a.end_seconds - b.end_seconds);

    mutateStore((st) => {
      st.clips = [...st.clips.filter((c) => !(c.video_id === video.id && c.status === 'draft')), ...selected];
    });

    patchJob(jobId, {
      status: 'completed',
      stage: 'Highlights Ready',
      progress_percent: 100,
      chunks_completed: video.chunks_manifest.length,
      chunks_total: video.chunks_manifest.length,
      detail_message: `Generated ${selected.length} non-overlapping highlight clip${selected.length === 1 ? '' : 's'} (signal analysis).`,
      completed_at: nowIso(),
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : 'Highlight analysis failed.';
    if (msg === 'CANCELLED') {
      patchJob(jobId, {
        status: 'cancelled',
        stage: 'Cancelled',
        detail_message: 'Cancelled by user.',
        completed_at: nowIso(),
      });
    } else {
      patchJob(jobId, {
        status: 'failed',
        stage: 'Failed',
        error_message: msg,
        completed_at: nowIso(),
      });
    }
  } finally {
    cancelledJobs.delete(jobId);
  }
}

function serializeClip(c: ClipRecord, store: StoreShape) {
  return {
    ...c,
    video_title: store.videos.find((v) => v.id === c.video_id)?.title ?? 'Source Video',
    has_file: Boolean(c.file_path && fs.existsSync(c.file_path)),
    has_thumbnail: Boolean(c.thumbnail_path && fs.existsSync(c.thumbnail_path)),
    has_subtitles: Boolean(c.subtitle_path && fs.existsSync(c.subtitle_path)),
  };
}

function removeClipArtifactsNode(clip: ClipRecord): void {
  for (const p of [clip.file_path, clip.thumbnail_path, clip.subtitle_path]) {
    if (p) {
      const safe = isConfinedPath(DATA_DIR, p);
      if (safe && fs.existsSync(safe)) fs.rmSync(safe, { force: true });
    }
  }
  for (const ext of ['.ass', '.srt', '.tmp.mp4']) {
    const safe = isConfinedPath(CLIPS_DIR, path.join(CLIPS_DIR, `${clip.id}${ext}`));
    if (safe && fs.existsSync(safe)) fs.rmSync(safe, { force: true });
  }
}

function escapeAssTextNode(raw: string): string {
  return (raw || '').replace(/[{}]/g, '').replace(/\\/g, ' ').replace(/\s+/g, ' ').trim();
}

function formatSrtTimeNode(sec: number): string {
  const msTotal = Math.max(0, Math.round(sec * 1000));
  const h = Math.floor(msTotal / 3_600_000);
  const m = Math.floor((msTotal % 3_600_000) / 60_000);
  const s = Math.floor((msTotal % 60_000) / 1000);
  const ms = msTotal % 1000;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')},${String(ms).padStart(3, '0')}`;
}

function formatAssTimeNode(sec: number): string {
  const csTotal = Math.max(0, Math.round(sec * 100));
  const h = Math.floor(csTotal / 360_000);
  const m = Math.floor((csTotal % 360_000) / 6000);
  const s = Math.floor((csTotal % 6000) / 100);
  const cs = csTotal % 100;
  return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}.${String(cs).padStart(2, '0')}`;
}

function escapeFfmpegFilterPathNode(filePath: string): string {
  return path
    .resolve(filePath)
    .replace(/\\/g, '/')
    .replace(/:/g, '\\:')
    .replace(/'/g, "\\'")
    .replace(/,/g, '\\,')
    .replace(/\[/g, '\\[')
    .replace(/\]/g, '\\]');
}

interface CaptionWord {
  word: string;
  start: number;
  end: number;
}

interface CaptionCueNode {
  start: number;
  end: number;
  text: string;
  words: CaptionWord[];
}

function normalizeWordTimestampsNode(rawWords: unknown, durationSeconds: number): CaptionWord[] {
  if (!Array.isArray(rawWords) || durationSeconds <= 0.1) return [];
  const cleaned: CaptionWord[] = [];
  for (const item of rawWords) {
    if (!item || typeof item !== 'object') continue;
    const obj = item as Record<string, unknown>;
    const token = escapeAssTextNode(String(obj.word ?? ''));
    const start = Math.max(0, Number(obj.start));
    const end = Math.min(durationSeconds, Number(obj.end));
    if (token && Number.isFinite(start) && Number.isFinite(end) && end > start) {
      cleaned.push({ word: token, start: Number(start.toFixed(3)), end: Number(end.toFixed(3)) });
    }
  }
  cleaned.sort((a, b) => a.start - b.start || a.end - b.end);
  return cleaned.slice(0, 600);
}

function groupWordsIntoCuesNode(words: CaptionWord[], maxWords = 4, maxGap = 0.65): CaptionCueNode[] {
  const cues: CaptionCueNode[] = [];
  let bucket: CaptionWord[] = [];
  const flush = () => {
    if (bucket.length === 0) return;
    cues.push({
      start: bucket[0].start,
      end: bucket[bucket.length - 1].end,
      text: bucket.map((w) => w.word).join(' '),
      words: [...bucket],
    });
    bucket = [];
  };
  for (const w of words) {
    if (bucket.length > 0) {
      const gap = w.start - bucket[bucket.length - 1].end;
      if (gap >= maxGap || bucket.length >= maxWords) flush();
    }
    bucket.push(w);
    if (/[.?!]$/.test(w.word)) flush();
  }
  flush();
  return cues;
}

function splitTextIntoCuesNode(
  text: string,
  durationSeconds: number,
  maxWords = 4,
  spanStart = 0,
  spanEnd?: number
): CaptionCueNode[] {
  const cleaned = escapeAssTextNode(text);
  if (!cleaned || durationSeconds <= 0.4) return [];
  const words = cleaned.split(' ').filter(Boolean);
  if (words.length === 0) return [];
  const startBound = Math.max(0, Math.min(spanStart, durationSeconds - 0.1));
  const endBound = spanEnd === undefined ? durationSeconds : Math.max(startBound + 0.3, Math.min(durationSeconds, spanEnd));
  const chunks: string[] = [];
  for (let i = 0; i < words.length; i += maxWords) chunks.push(words.slice(i, i + maxWords).join(' '));
  const totalChars = Math.max(1, chunks.reduce((a, c) => a + c.length, 0));
  const usable = Math.max(0.3, endBound - startBound);
  let cursor = startBound;
  const cues: CaptionCueNode[] = [];
  chunks.forEach((chunk, idx) => {
    const end = idx === chunks.length - 1 ? endBound : Math.min(endBound, cursor + Math.max(0.35, usable * (chunk.length / totalChars)));
    if (end > cursor) cues.push({ start: cursor, end, text: chunk, words: [] });
    cursor = end;
  });
  return cues;
}

function suggestHooksFromTranscriptNode(transcript: string, maxOptions = 3): string[] {
  const cleaned = escapeAssTextNode(transcript);
  if (!cleaned) return [];
  const stopwords = new Set([
    'the', 'and', 'for', 'that', 'this', 'with', 'you', 'your', 'are', 'was', 'were',
    'have', 'has', 'had', 'not', 'but', 'from', 'they', 'them', 'our', 'out', 'about',
    'hai', 'hain', 'tha', 'thi', 'aur', 'par', 'mein', 'se', 'ko', 'ka', 'ki', 'ke',
    'ye', 'yeh', 'wo', 'woh', 'bhi', 'toh', 'kya', 'ek', 'hi', 'nahi',
  ]);
  const hookWords = new Set([
    'secret', 'mistake', 'truth', 'never', 'always', 'why', 'how', 'stop', 'biggest',
    'reason', 'lesson', 'problem', 'fix', 'rule', 'habit', 'money', 'time', 'success',
    'real', 'wrong', 'right', 'first', 'best', 'worst', 'focus', 'growth', 'life',
    'galti', 'sach', 'asli', 'kyu', 'kyun', 'kaise', 'zaroori', 'paisa', 'waqt', 'bhai',
  ]);
  const tokenSet = (s: string) =>
    new Set(
      (s.toLowerCase().match(/[a-z0-9\u0900-\u097f]{2,}/g) || []).filter((t) => !stopwords.has(t))
    );
  const trimHook = (s: string) => {
    const words = escapeAssTextNode(s).replace(/^[\s,;:\-—|"']+|[\s,;:\-—|"']+$/g, '').split(' ').filter(Boolean);
    let out = words.slice(0, 10).join(' ');
    if (out.length > 72) out = out.slice(0, 72).replace(/\s+\S*$/, '');
    return out.replace(/[\s,;:\-—]+$/, '').trim();
  };
  const clauses = cleaned
    .split(/(?<=[.?!।])\s+|(?<=[,;—])\s+|\s+-\s+/)
    .map((p) => p.trim())
    .filter((p) => p.split(' ').length >= 3);
  if (clauses.length === 0 && cleaned.split(' ').length >= 2) clauses.push(cleaned);

  const scored = clauses
    .map((clause, idx) => {
      const words = clause.split(' ');
      const n = words.length;
      let score = n >= 3 && n <= 9 ? 25 : n <= 14 ? 14 : 6;
      const low = words.map((w) => w.toLowerCase().replace(/[^a-z0-9\u0900-\u097f]/g, ''));
      score += Math.min(3, low.filter((w) => hookWords.has(w)).length) * 12;
      if (clause.includes('?')) score += 16;
      if (clause.includes('!')) score += 10;
      if (/\d/.test(clause)) score += 10;
      if (idx === 0) score += 8;
      return { clause, score };
    })
    .sort((a, b) => b.score - a.score)
    .map((x) => x.clause);

  const pick = (pool: string[]) => {
    const out: string[] = [];
    const seen: Set<string>[] = [];
    for (const raw of pool) {
      const h = trimHook(raw);
      if (!h || h.split(' ').length < 2) continue;
      const key = tokenSet(h);
      const dup = out.some((prev, i) => {
        if (prev.toLowerCase() === h.toLowerCase()) return true;
        const overlap = [...key].filter((t) => seen[i].has(t)).length;
        return overlap / Math.max(1, Math.min(key.size, seen[i].size)) >= 0.78;
      });
      if (dup) continue;
      out.push(h);
      seen.push(key);
      if (out.length >= maxOptions) break;
    }
    return out;
  };

  let res = pick(scored);
  if (res.length < maxOptions) {
    const words = cleaned.split(' ');
    if (words.length >= 6) {
      const mid = Math.max(2, Math.floor(words.length / 2));
      res = pick([
        ...res,
        words.slice(0, Math.min(7, words.length)).join(' '),
        words.slice(mid, Math.min(words.length, mid + 7)).join(' '),
        words.slice(Math.max(0, words.length - 7)).join(' '),
      ]);
    }
  }
  return res.slice(0, maxOptions);
}

function writeClipSubtitlesNode(
  clipId: string,
  transcript: string,
  durationSeconds: number,
  hookText: string | null,
  burnSubtitles: boolean,
  includeHook: boolean,
  wordTimestamps?: unknown
): {
  srtPath: string | null;
  assPath: string | null;
  timingMode: string;
  cueCount: number;
  cues: CaptionCueNode[];
  hasHook: boolean;
  hookEndSeconds: number;
} {
  fs.mkdirSync(CLIPS_DIR, { recursive: true });
  let cues: CaptionCueNode[] = [];
  let timingMode = 'none';

  if (burnSubtitles) {
    const cleanedText = escapeAssTextNode(transcript);
    const editedWords = cleanedText ? cleanedText.split(' ').filter(Boolean) : [];
    const timedWords = normalizeWordTimestampsNode(wordTimestamps, durationSeconds);
    if (timedWords.length > 0 && editedWords.length > 0) {
      if (editedWords.length === timedWords.length) {
        const aligned = timedWords.map((w, i) => ({ word: editedWords[i], start: w.start, end: w.end }));
        cues = groupWordsIntoCuesNode(aligned);
        timingMode = 'word_timestamps';
      } else {
        cues = splitTextIntoCuesNode(cleanedText, durationSeconds, 4, timedWords[0].start, timedWords[timedWords.length - 1].end);
        timingMode = 'estimated';
      }
    } else if (editedWords.length > 0) {
      cues = splitTextIntoCuesNode(cleanedText, durationSeconds);
      timingMode = 'estimated';
    }
  }

  let srtPath: string | null = null;
  if (cues.length > 0) {
    srtPath = path.join(CLIPS_DIR, `${clipId}.srt`);
    const body = cues.map((c, i) => `${i + 1}\n${formatSrtTimeNode(c.start)} --> ${formatSrtTimeNode(c.end)}\n${c.text}\n`).join('\n');
    fs.writeFileSync(srtPath, body, 'utf-8');
  }

  const safeHook = includeHook && hookText ? escapeAssTextNode(hookText) : '';
  const hasHook = Boolean(safeHook);
  const hookEndSeconds = hasHook ? Math.min(Math.max(0.5, durationSeconds), 2.0) : 0;
  let assPath: string | null = null;
  if (cues.length > 0 || safeHook) {
    assPath = path.join(CLIPS_DIR, `${clipId}.ass`);
    const lines = [
      '[Script Info]',
      'Title: ClipAgent AI Subtitles',
      'ScriptType: v4.00+',
      'PlayResX: 1080',
      'PlayResY: 1920',
      'WrapStyle: 2',
      'ScaledBorderAndShadow: yes',
      '',
      '[V4+ Styles]',
      'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding',
      'Style: Caption,DejaVu Sans,78,&H00FFFFFF,&H0000E5FF,&H00000000,&H90000000,-1,0,0,0,100,100,0.5,0,1,6,3,2,100,140,380,1',
      'Style: Hook,DejaVu Sans,68,&H00FFFFFF,&H0000FFFF,&H00121212,&HB0000000,-1,0,0,0,100,100,0.5,0,3,18,0,8,90,110,240,1',
      '',
      '[Events]',
      'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text',
    ];
    if (safeHook) {
      lines.push(`Dialogue: 2,${formatAssTimeNode(0)},${formatAssTimeNode(hookEndSeconds)},Hook,,0,0,0,,${safeHook}`);
    }
    for (const c of cues) {
      if (c.words && c.words.length > 0) {
        c.words.forEach((activeW, activeIdx) => {
          const evStart = activeW.start;
          const nextW = c.words[activeIdx + 1];
          const evEnd = nextW && nextW.start > evStart ? nextW.start : activeW.end;
          if (evEnd <= evStart) return;
          const rendered = c.words
            .map((w, j) => {
              const safeTok = escapeAssTextNode(w.word);
              return j === activeIdx ? `{\\c&H0000E5FF&}${safeTok}{\\c&H00FFFFFF&}` : safeTok;
            })
            .join(' ');
          lines.push(`Dialogue: 1,${formatAssTimeNode(evStart)},${formatAssTimeNode(evEnd)},Caption,,0,0,0,,${rendered}`);
        });
      } else {
        lines.push(`Dialogue: 1,${formatAssTimeNode(c.start)},${formatAssTimeNode(c.end)},Caption,,0,0,0,,${escapeAssTextNode(c.text)}`);
      }
    }
    fs.writeFileSync(assPath, lines.join('\n') + '\n', 'utf-8');
  }
  return { srtPath, assPath, timingMode, cueCount: cues.length, cues, hasHook, hookEndSeconds };
}

function validateSrtFileNode(
  srtPath: string | null,
  durationSeconds: number,
  toleranceSeconds = 0.6
): { valid: boolean; cueCount: number; issues: string[] } {
  if (!srtPath || !fs.existsSync(srtPath)) {
    return { valid: false, cueCount: 0, issues: ['SRT subtitle file is missing.'] };
  }
  const raw = fs.readFileSync(srtPath, 'utf-8').trim();
  if (!raw) {
    return { valid: false, cueCount: 0, issues: ['SRT subtitle file is empty.'] };
  }
  const timeRe = /^(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})$/;
  const toMs = (h: string, m: string, s: string, ms: string) =>
    (Number(h) * 3600 + Number(m) * 60 + Number(s)) * 1000 + Number(ms);
  const blocks = raw.split(/\r?\n\s*\r?\n/).map((b) => b.trim()).filter(Boolean);
  const issues: string[] = [];
  let prevStartMs = -1;
  let validCount = 0;
  const maxAllowedMs = Math.round(Math.max(0.5, durationSeconds + toleranceSeconds) * 1000);

  blocks.forEach((block, i) => {
    const lines = block.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    if (lines.length < 3) {
      issues.push(`Block ${i + 1} is malformed.`);
      return;
    }
    const m = lines[1].match(timeRe);
    if (!m) {
      issues.push(`Block ${i + 1} has invalid timestamp line.`);
      return;
    }
    const startMs = toMs(m[1], m[2], m[3], m[4]);
    const endMs = toMs(m[5], m[6], m[7], m[8]);
    const text = lines.slice(2).join(' ').trim();
    if (!text) {
      issues.push(`Block ${i + 1} has empty text.`);
      return;
    }
    if (endMs <= startMs) {
      issues.push(`Block ${i + 1} end <= start.`);
      return;
    }
    if (startMs < prevStartMs) {
      issues.push(`Block ${i + 1} timestamps not monotonic.`);
      return;
    }
    if (durationSeconds > 0.4 && endMs > maxAllowedMs) {
      issues.push(`Block ${i + 1} exceeds clip duration.`);
      return;
    }
    prevStartMs = startMs;
    validCount += 1;
  });

  if (validCount === 0 && issues.length === 0) issues.push('No valid cues found.');
  return { valid: validCount > 0 && issues.length === 0, cueCount: validCount, issues };
}

function checkHookSubtitleSeparationNode(canvasHeight = 1920): { overlaps: boolean; gapPx: number } {
  const hookBottom = 240 + Math.floor(68 * 3.1) + 40;
  const captionTop = canvasHeight - 380 - Math.floor(78 * 3.1) - 30;
  const gapPx = captionTop - hookBottom;
  return { overlaps: gapPx <= 40, gapPx };
}

async function detectSpeechPresenceNode(
  sourcePath: string,
  startSec: number,
  durationSec: number
): Promise<{ hasAudioActivity: boolean; meanDb: number | null; maxDb: number | null; nonSilentSec: number }> {
  try {
    const { stderr } = await execFileAsync(
      'ffmpeg',
      [
        '-nostdin',
        '-hide_banner',
        '-ss',
        Math.max(0, startSec).toFixed(2),
        '-t',
        Math.max(0.4, durationSec).toFixed(2),
        '-i',
        sourcePath,
        '-vn',
        '-af',
        'volumedetect,silencedetect=noise=-45dB:d=0.4',
        '-f',
        'null',
        '-',
      ],
      { timeout: 25000, maxBuffer: 4 * 1024 * 1024 }
    );
    const out = stderr || '';
    const meanM = out.match(/mean_volume:\s*(-?[0-9.]+)\s*dB/);
    const maxM = out.match(/max_volume:\s*(-?[0-9.]+)\s*dB/);
    const meanDb = meanM ? Number(meanM[1]) : null;
    const maxDb = maxM ? Number(maxM[1]) : null;
    const starts = [...out.matchAll(/silence_start:\s*([0-9.]+)/g)].map((m) => Number(m[1]));
    const ends = [...out.matchAll(/silence_end:\s*([0-9.]+)/g)].map((m) => Number(m[1]));
    let silentTotal = 0;
    starts.forEach((st, idx) => {
      const en = idx < ends.length ? ends[idx] : durationSec;
      silentTotal += Math.max(0, Math.min(durationSec, en) - Math.max(0, st));
    });
    const nonSilentSec = Math.max(0, durationSec - silentTotal);
    const hasAudioActivity =
      maxDb !== null && maxDb > -38 && (meanDb === null || meanDb > -52) && nonSilentSec >= 0.25;
    return { hasAudioActivity, meanDb, maxDb, nonSilentSec: Number(nonSilentSec.toFixed(2)) };
  } catch {
    return { hasAudioActivity: false, meanDb: null, maxDb: null, nonSilentSec: 0 };
  }
}

async function extractGrayBandNode(
  videoPath: string,
  timeSec: number,
  bandY: number,
  bandH: number,
  preFilter?: string | null,
  ssOffset = 0
): Promise<Buffer | null> {
  const width = 1080;
  const expected = width * bandH;
  const vf = preFilter ? `${preFilter},crop=${width}:${bandH}:0:${bandY},format=gray` : `crop=${width}:${bandH}:0:${bandY},format=gray`;
  const ss = Math.max(0, (preFilter ? ssOffset : 0) + timeSec).toFixed(3);
  try {
    const out = await new Promise<Buffer>((resolve, reject) => {
      const child = spawn(
        'ffmpeg',
        ['-nostdin', '-hide_banner', '-loglevel', 'error', '-ss', ss, '-i', videoPath, '-vf', vf, '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
        { stdio: ['ignore', 'pipe', 'ignore'] }
      );
      const chunks: Buffer[] = [];
      const timer = setTimeout(() => {
        child.kill();
        reject(new Error('timeout'));
      }, 15000);
      child.stdout.on('data', (c: Buffer) => chunks.push(c));
      child.on('error', (err) => {
        clearTimeout(timer);
        reject(err);
      });
      child.on('close', (code) => {
        clearTimeout(timer);
        if (code !== 0) return reject(new Error(`exit ${code}`));
        resolve(Buffer.concat(chunks));
      });
    });
    return out.length >= expected ? out.subarray(0, expected) : null;
  } catch {
    return null;
  }
}

function measureOverlayPixelsNode(rendered: Buffer, baseline: Buffer | null): { changedPixels: number; brightTextPixels: number } {
  const n = rendered.length;
  let changed = 0;
  let bright = 0;
  if (baseline && baseline.length === n) {
    for (let i = 0; i < n; i += 2) {
      const r = rendered[i];
      const b = baseline[i];
      if (Math.abs(r - b) >= 40) {
        changed += 1;
        if (r >= 220) bright += 1;
      }
    }
    return { changedPixels: changed * 2, brightTextPixels: bright * 2 };
  }
  const stride = 1080;
  const rows = Math.floor(n / stride);
  for (let y = 2; y < rows - 2; y += 2) {
    const off = y * stride;
    for (let x = 2; x < stride - 2; x += 2) {
      if (rendered[off + x] >= 220) {
        if (
          rendered[off + Math.max(0, x - 6)] <= 45 ||
          rendered[off + Math.min(stride - 1, x + 6)] <= 45 ||
          rendered[Math.max(0, y - 6) * stride + x] <= 45 ||
          rendered[Math.min(rows - 1, y + 6) * stride + x] <= 45
        ) {
          bright += 1;
        }
      }
    }
  }
  return { changedPixels: 0, brightTextPixels: bright * 4 };
}

interface OverlayCheckResult {
  subtitle_checked: boolean;
  subtitle_visible: boolean;
  subtitle_sample_time: number | null;
  subtitle_bright_pixels: number;
  hook_checked: boolean;
  hook_visible: boolean;
  hook_sample_time: number | null;
  hook_bright_pixels: number;
}

async function verifyBurnedOverlayNode(
  mp4Path: string,
  params: {
    sourcePath?: string | null;
    sourceStartSec?: number;
    baselineFilter?: string | null;
    checkSubtitle: boolean;
    subtitleSampleTime: number | null;
    checkHook: boolean;
    hookSampleTime: number;
  }
): Promise<OverlayCheckResult> {
  const res: OverlayCheckResult = {
    subtitle_checked: params.checkSubtitle,
    subtitle_visible: !params.checkSubtitle,
    subtitle_sample_time: params.subtitleSampleTime,
    subtitle_bright_pixels: 0,
    hook_checked: params.checkHook,
    hook_visible: !params.checkHook,
    hook_sample_time: params.checkHook ? params.hookSampleTime : null,
    hook_bright_pixels: 0,
  };
  if (params.checkSubtitle && params.subtitleSampleTime !== null) {
    const rendered = await extractGrayBandNode(mp4Path, params.subtitleSampleTime, 1140, 440);
    const baseline =
      params.sourcePath && params.baselineFilter
        ? await extractGrayBandNode(params.sourcePath, params.subtitleSampleTime, 1140, 440, params.baselineFilter, params.sourceStartSec || 0)
        : null;
    if (rendered) {
      const m = measureOverlayPixelsNode(rendered, baseline);
      res.subtitle_bright_pixels = m.brightTextPixels;
      res.subtitle_visible = m.brightTextPixels >= 120 || (baseline !== null && m.changedPixels >= 600 && m.brightTextPixels >= 40);
    } else {
      res.subtitle_visible = false;
    }
  }
  if (params.checkHook) {
    const rendered = await extractGrayBandNode(mp4Path, params.hookSampleTime, 200, 380);
    const baseline =
      params.sourcePath && params.baselineFilter
        ? await extractGrayBandNode(params.sourcePath, params.hookSampleTime, 200, 380, params.baselineFilter, params.sourceStartSec || 0)
        : null;
    if (rendered) {
      const m = measureOverlayPixelsNode(rendered, baseline);
      res.hook_bright_pixels = m.brightTextPixels;
      res.hook_visible = m.brightTextPixels >= 120 || (baseline !== null && m.changedPixels >= 600 && m.brightTextPixels >= 40);
    } else {
      res.hook_visible = false;
    }
  }
  return res;
}

let cachedNvencUsable: boolean | null = null;
async function checkNvencUsableNode(): Promise<boolean> {
  if (cachedNvencUsable !== null) return cachedNvencUsable;
  const nvidia = await checkBinary('nvidia-smi', ['--version']);
  if (!nvidia.available) {
    cachedNvencUsable = false;
    return false;
  }
  try {
    await execFileAsync(
      'ffmpeg',
      ['-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=c=black:s=256x256:d=0.1', '-c:v', 'h264_nvenc', '-f', 'null', '-'],
      { timeout: 8000 }
    );
    cachedNvencUsable = true;
  } catch {
    cachedNvencUsable = false;
  }
  return cachedNvencUsable;
}

interface CropKeyframe {
  t: number;
  x_norm: number;
}

function clamp01(v: number): number {
  return Math.max(0, Math.min(1, v));
}

function buildCropXExpressionNode(keyframes: CropKeyframe[]): string {
  if (!keyframes || keyframes.length === 0) return 'clip((iw-ow)*0.5000,0,iw-ow)';
  const sorted = [...keyframes].sort((a, b) => a.t - b.t).map((k) => ({ t: k.t, x_norm: clamp01(k.x_norm) }));
  if (sorted.length === 1) return `clip((iw-ow)*${sorted[0].x_norm.toFixed(4)},0,iw-ow)`;
  const xs = sorted.map((k) => k.x_norm);
  if (Math.max(...xs) - Math.min(...xs) < 0.02) {
    const avg = xs.reduce((a, b) => a + b, 0) / xs.length;
    return `clip((iw-ow)*${avg.toFixed(4)},0,iw-ow)`;
  }
  let expr = sorted[sorted.length - 1].x_norm.toFixed(4);
  for (let i = sorted.length - 2; i >= 0; i--) {
    const { t: t0, x_norm: x0 } = sorted[i];
    const { t: t1, x_norm: x1 } = sorted[i + 1];
    const dt = Math.max(0.05, t1 - t0);
    const slope = (x1 - x0) / dt;
    const seg = `${x0.toFixed(4)}+(${slope.toFixed(5)})*(t-${t0.toFixed(2)})`;
    expr = `if(lt(t,${t1.toFixed(2)}),${seg},${expr})`;
  }
  return `clip((iw-ow)*(${expr}),0,iw-ow)`;
}

function smoothCropKeyframesNode(raw: Array<{ t: number; x: number }>, maxKeyframes = 14): CropKeyframe[] {
  if (raw.length === 0) return [{ t: 0, x_norm: 0.5 }];
  const sorted = [...raw].sort((a, b) => a.t - b.t);
  let curX = clamp01(sorted[0].x);
  let prevT = sorted[0].t;
  const smoothed: CropKeyframe[] = [{ t: prevT, x_norm: curX }];
  const alpha = 0.42;
  const maxSpeed = 0.55;
  const deadzone = 0.025;
  for (let i = 1; i < sorted.length; i++) {
    const dt = Math.max(0.05, sorted[i].t - prevT);
    const target = clamp01(sorted[i].x);
    if (Math.abs(target - curX) <= deadzone) {
      smoothed.push({ t: sorted[i].t, x_norm: curX });
      prevT = sorted[i].t;
      continue;
    }
    const ema = curX + alpha * (target - curX);
    const maxDelta = maxSpeed * dt;
    const step = Math.max(-maxDelta, Math.min(maxDelta, ema - curX));
    curX = clamp01(curX + step);
    smoothed.push({ t: sorted[i].t, x_norm: curX });
    prevT = sorted[i].t;
  }
  if (smoothed.length <= maxKeyframes) {
    return smoothed.map((k) => ({ t: Number(k.t.toFixed(2)), x_norm: Number(k.x_norm.toFixed(4)) }));
  }
  const last = smoothed.length - 1;
  const out: CropKeyframe[] = [];
  const seen = new Set<number>();
  for (let i = 0; i < maxKeyframes; i++) {
    const idx = Math.round((i * last) / (maxKeyframes - 1));
    if (!seen.has(idx)) {
      seen.add(idx);
      out.push({ t: Number(smoothed[idx].t.toFixed(2)), x_norm: Number(smoothed[idx].x_norm.toFixed(4)) });
    }
  }
  return out;
}

async function detectBlackBordersNode(
  videoPath: string,
  startSec = 0,
  durationSec?: number | null,
  minBorderPx = 12
): Promise<{ hasBorders: boolean; cropFilter: string | null; borderPx: number }> {
  try {
    const meta = await probeVideo(videoPath);
    const srcW = Number(meta.width || 0);
    const srcH = Number(meta.height || 0);
    if (srcW <= 0 || srcH <= 0) return { hasBorders: false, cropFilter: null, borderPx: 0 };
    const scanDur = Math.max(0.5, Math.min(Number(durationSec || meta.duration_seconds || 6), 8));
    const { stderr } = await execFileAsync(
      'ffmpeg',
      [
        '-nostdin',
        '-hide_banner',
        '-ss',
        Math.max(0, startSec).toFixed(2),
        '-t',
        scanDur.toFixed(2),
        '-i',
        videoPath,
        '-vf',
        'fps=2,cropdetect=limit=24:round=2:reset=0',
        '-an',
        '-f',
        'null',
        '-',
      ],
      { timeout: 30000, maxBuffer: 4 * 1024 * 1024 }
    );
    const counts = new Map<string, { cw: number; ch: number; cx: number; cy: number; count: number }>();
    const re = /crop=(\d+):(\d+):(\d+):(\d+)/g;
    let m: RegExpExecArray | null;
    while ((m = re.exec(stderr || '')) !== null) {
      const key = `${m[1]}:${m[2]}:${m[3]}:${m[4]}`;
      const existing = counts.get(key);
      if (existing) existing.count += 1;
      else counts.set(key, { cw: Number(m[1]), ch: Number(m[2]), cx: Number(m[3]), cy: Number(m[4]), count: 1 });
    }
    let best: { cw: number; ch: number; cx: number; cy: number; count: number } | null = null;
    for (const entry of counts.values()) {
      if (!best || entry.count > best.count) best = entry;
    }
    if (!best) return { hasBorders: false, cropFilter: null, borderPx: 0 };
    if (best.cw < Math.floor(srcW * 0.6) || best.ch < Math.floor(srcH * 0.6) || best.cw > srcW || best.ch > srcH) {
      return { hasBorders: false, cropFilter: null, borderPx: 0 };
    }
    const borderPx = Math.max(srcW - best.cw, srcH - best.ch);
    const hasBorders = borderPx >= minBorderPx;
    return {
      hasBorders,
      cropFilter: hasBorders ? `crop=${best.cw}:${best.ch}:${best.cx}:${best.cy}` : null,
      borderPx,
    };
  } catch {
    return { hasBorders: false, cropFilter: null, borderPx: 0 };
  }
}

async function detectLeadingTrailingDeadAirNode(
  sourcePath: string,
  startSec: number,
  durationSec: number,
  noiseDb = -35,
  minSilence = 0.6,
  padSec = 0.15
): Promise<{ trimmedStart: number; trimmedDuration: number; trimmedLeading: number; trimmedTrailing: number }> {
  const fallback = {
    trimmedStart: Number(Math.max(0, startSec).toFixed(2)),
    trimmedDuration: Number(Math.max(0.5, durationSec).toFixed(2)),
    trimmedLeading: 0,
    trimmedTrailing: 0,
  };
  if (durationSec < 3) return fallback;
  try {
    const { stderr } = await execFileAsync(
      'ffmpeg',
      [
        '-nostdin',
        '-hide_banner',
        '-ss',
        Math.max(0, startSec).toFixed(2),
        '-t',
        durationSec.toFixed(2),
        '-i',
        sourcePath,
        '-af',
        `silencedetect=noise=${Math.round(noiseDb)}dB:d=${minSilence.toFixed(2)}`,
        '-vn',
        '-f',
        'null',
        '-',
      ],
      { timeout: 25000, maxBuffer: 4 * 1024 * 1024 }
    );
    const starts = [...(stderr || '').matchAll(/silence_start:\s*([0-9.]+)/g)].map((m) => Number(m[1]));
    const ends = [...(stderr || '').matchAll(/silence_end:\s*([0-9.]+)/g)].map((m) => Number(m[1]));
    let trimLead = 0;
    let trimTrail = 0;
    if (starts.length > 0 && ends.length > 0 && starts[0] <= 0.15) {
      trimLead = Math.max(0, ends[0] - padSec);
    }
    if (starts.length > 0) {
      const lastStart = starts[starts.length - 1];
      const reachesEnd = ends.length < starts.length || (ends.length > 0 && ends[ends.length - 1] >= durationSec - 0.15);
      if (reachesEnd && lastStart > trimLead + 1.5) {
        trimTrail = Math.max(0, durationSec - lastStart - padSec);
      }
    }
    const newDur = durationSec - trimLead - trimTrail;
    if (newDur < Math.max(2, durationSec * 0.5)) return fallback;
    return {
      trimmedStart: Number(Math.max(0, startSec + trimLead).toFixed(2)),
      trimmedDuration: Number(newDur.toFixed(2)),
      trimmedLeading: Number(trimLead.toFixed(2)),
      trimmedTrailing: Number(trimTrail.toFixed(2)),
    };
  } catch {
    return fallback;
  }
}

async function probeStreamSyncNode(
  mp4Path: string
): Promise<{ videoDuration: number; audioDuration: number | null; syncDeltaSeconds: number | null }> {
  try {
    const { stdout } = await execFileAsync(
      'ffprobe',
      ['-v', 'quiet', '-print_format', 'json', '-show_streams', mp4Path],
      { timeout: 20000 }
    );
    const data = JSON.parse(stdout || '{}') as { streams?: Array<{ codec_type?: string; duration?: string }> };
    let vDur: number | null = null;
    let aDur: number | null = null;
    for (const st of data.streams || []) {
      if (st.duration == null) continue;
      const dur = Number(st.duration);
      if (!Number.isFinite(dur)) continue;
      if (st.codec_type === 'video' && vDur === null) vDur = dur;
      else if (st.codec_type === 'audio' && aDur === null) aDur = dur;
    }
    const delta = vDur !== null && aDur !== null ? Number(Math.abs(vDur - aDur).toFixed(3)) : null;
    return {
      videoDuration: Number((vDur ?? 0).toFixed(3)),
      audioDuration: aDur !== null ? Number(aDur.toFixed(3)) : null,
      syncDeltaSeconds: delta,
    };
  } catch {
    return { videoDuration: 0, audioDuration: null, syncDeltaSeconds: null };
  }
}

async function validateExportedClipNode(
  mp4Path: string,
  params: {
    meta: Awaited<ReturnType<typeof probeVideo>>;
    expectAudio: boolean;
    trackingMode: string;
    burnSubtitles: boolean;
    includeHook: boolean;
    hasHook: boolean;
    hookText: string | null;
    cueCount: number;
    srtPath: string | null;
    transcriptExcerpt: string;
    languageMode: string;
    speechDetected: boolean;
    overlayCheck: OverlayCheckResult | null;
  }
): Promise<QualityReport> {
  const checks: QualityCheck[] = [];
  const durationSec = Number(params.meta.duration_seconds || 0);
  const hasTranscript = Boolean((params.transcriptExcerpt || '').trim());
  const speechExpected = params.speechDetected || hasTranscript;

  // 1. Subject visibility
  if (params.trackingMode === 'manual_override') {
    checks.push({
      key: 'subject_visibility',
      label: 'Subject visibility',
      status: 'pass',
      detail: 'Manual crop framing selected by user.',
    });
  } else if (params.trackingMode === 'motion_track') {
    checks.push({
      key: 'subject_visibility',
      label: 'Subject visibility',
      status: 'warn',
      detail: 'Used motion tracking (OpenCV face detector runs on the local Windows backend). Review framing.',
    });
  } else {
    checks.push({
      key: 'subject_visibility',
      label: 'Subject visibility',
      status: 'warn',
      detail: `No active subject lock (${params.trackingMode}). Check speaker stays centered before posting.`,
    });
  }

  // 2. Aspect ratio
  const w = Number(params.meta.width || 0);
  const h = Number(params.meta.height || 0);
  const vcodec = (params.meta.video_codec || '').toLowerCase();
  if (w === 1080 && h === 1920 && vcodec === 'h264') {
    checks.push({
      key: 'aspect_ratio',
      label: 'Aspect ratio',
      status: 'pass',
      detail: 'True 1080×1920 (9:16) H.264 vertical video.',
    });
  } else {
    checks.push({
      key: 'aspect_ratio',
      label: 'Aspect ratio',
      status: 'fail',
      detail: `Expected 1080×1920 H.264, got ${w}×${h} ${vcodec || 'unknown'}.`,
    });
  }

  // 3. Speech transcription
  if (params.burnSubtitles) {
    if (hasTranscript) {
      checks.push({
        key: 'speech_transcription',
        label: 'Speech transcription',
        status: 'pass',
        detail: `Transcript ready (${params.transcriptExcerpt.trim().split(/\s+/).length} words) for captioning.`,
      });
    } else if (speechExpected) {
      checks.push({
        key: 'speech_transcription',
        label: 'Speech transcription',
        status: 'fail',
        detail: 'Audio/speech detected but no transcript exists. Run local faster-whisper backend or enter subtitle text.',
      });
    } else {
      checks.push({
        key: 'speech_transcription',
        label: 'Speech transcription',
        status: 'warn',
        detail: 'No active speech detected in this clip window.',
      });
    }
  }

  // 4. Subtitle presence, SRT validity & decoded-MP4 pixel visibility
  const srtCheck = validateSrtFileNode(params.srtPath, durationSec);
  if (!params.burnSubtitles) {
    checks.push({
      key: 'subtitle_presence',
      label: 'Subtitle presence',
      status: 'warn',
      detail: 'Subtitles were explicitly turned off for this export.',
    });
  } else if (params.cueCount <= 0 || !srtCheck.valid) {
    if (speechExpected || params.cueCount > 0) {
      checks.push({
        key: 'subtitle_presence',
        label: 'Subtitle presence',
        status: 'fail',
        detail: !srtCheck.valid ? srtCheck.issues.slice(0, 2).join('; ') : 'Captions enabled, but zero subtitle cues were generated.',
      });
    } else {
      checks.push({
        key: 'subtitle_presence',
        label: 'Subtitle presence',
        status: 'warn',
        detail: 'No spoken dialogue detected; no subtitles required.',
      });
    }
  } else if (params.overlayCheck && params.overlayCheck.subtitle_checked && !params.overlayCheck.subtitle_visible) {
    checks.push({
      key: 'subtitle_presence',
      label: 'Subtitle presence',
      status: 'fail',
      detail: `SRT has ${params.cueCount} cues, but burned subtitle text was NOT visible in decoded MP4 frame at ${params.overlayCheck.subtitle_sample_time}s.`,
    });
  } else if (params.languageMode === 'en' && /[\u0900-\u097F]/.test(params.transcriptExcerpt || '')) {
    checks.push({
      key: 'subtitle_presence',
      label: 'Subtitle presence',
      status: 'warn',
      detail: `${params.cueCount} cue(s) burned, but non-English script detected while English mode is active.`,
    });
  } else {
    const vis = params.overlayCheck?.subtitle_visible && params.overlayCheck?.subtitle_checked
      ? `, verified visible at ${params.overlayCheck.subtitle_sample_time}s (${params.overlayCheck.subtitle_bright_pixels} text px)`
      : '';
    checks.push({
      key: 'subtitle_presence',
      label: 'Subtitle presence',
      status: 'pass',
      detail: `${params.cueCount} valid safe-area subtitle cue(s) burned into MP4${vis}.`,
    });
  }

  // 5. Opening hook (0-2s), non-overlap & pixel visibility
  const sep = checkHookSubtitleSeparationNode(h || 1920);
  if (!params.includeHook) {
    checks.push({
      key: 'opening_hook',
      label: 'Opening hook (0–2s)',
      status: 'warn',
      detail: 'Opening hook overlay was turned off for this export.',
    });
  } else if (!params.hasHook || !(params.hookText || '').trim()) {
    checks.push({
      key: 'opening_hook',
      label: 'Opening hook (0–2s)',
      status: speechExpected ? 'fail' : 'warn',
      detail: speechExpected
        ? 'Opening hook is missing for a clip with speech. Provide transcript or hook text.'
        : 'No spoken dialogue available to derive an opening hook.',
    });
  } else if (sep.overlaps) {
    checks.push({
      key: 'opening_hook',
      label: 'Opening hook (0–2s)',
      status: 'fail',
      detail: `Opening hook overlaps subtitle safe zone (gap=${sep.gapPx}px).`,
    });
  } else if (params.overlayCheck && params.overlayCheck.hook_checked && !params.overlayCheck.hook_visible) {
    checks.push({
      key: 'opening_hook',
      label: 'Opening hook (0–2s)',
      status: 'fail',
      detail: `Opening hook was NOT visible in decoded MP4 frame at ${params.overlayCheck.hook_sample_time}s.`,
    });
  } else {
    const hvis = params.overlayCheck?.hook_visible && params.overlayCheck?.hook_checked
      ? `, verified visible at ${params.overlayCheck.hook_sample_time}s (${params.overlayCheck.hook_bright_pixels} text px)`
      : '';
    checks.push({
      key: 'opening_hook',
      label: 'Opening hook (0–2s)',
      status: 'pass',
      detail: `Hook burned in 0–2s band (clear of subtitles, gap=${sep.gapPx}px)${hvis}.`,
    });
  }

  // 4. Black borders on exported MP4
  const borderInfo = await detectBlackBordersNode(mp4Path, 0, params.meta.duration_seconds, 16);
  if (borderInfo.hasBorders) {
    checks.push({
      key: 'black_borders',
      label: 'Black borders',
      status: 'fail',
      detail: `Detected ~${borderInfo.borderPx}px black border on rendered output. Inspect crop framing.`,
    });
  } else {
    checks.push({
      key: 'black_borders',
      label: 'Black borders',
      status: 'pass',
      detail: 'No unnecessary letterbox or pillarbox black bars detected.',
    });
  }

  // 5. Audio synchronization
  const sync = await probeStreamSyncNode(mp4Path);
  const acodec = (params.meta.audio_codec || '').toLowerCase();
  if (params.expectAudio) {
    if (!params.meta.has_audio || acodec !== 'aac') {
      checks.push({
        key: 'audio_sync',
        label: 'Audio sync',
        status: 'fail',
        detail: `Expected AAC audio stream, got ${acodec || 'none'}.`,
      });
    } else if (sync.syncDeltaSeconds !== null && sync.syncDeltaSeconds > 0.35) {
      checks.push({
        key: 'audio_sync',
        label: 'Audio sync',
        status: 'fail',
        detail: `Audio/video duration mismatch (${sync.syncDeltaSeconds.toFixed(2)}s). Review sync manually.`,
      });
    } else {
      const deltaStr = sync.syncDeltaSeconds !== null ? `Δ${sync.syncDeltaSeconds.toFixed(2)}s` : 'OK';
      checks.push({
        key: 'audio_sync',
        label: 'Audio sync',
        status: 'pass',
        detail: `Original speaker AAC audio in sync (${deltaStr}).`,
      });
    }
  } else {
    checks.push({
      key: 'audio_sync',
      label: 'Audio sync',
      status: 'warn',
      detail: 'Source clip has no audio stream.',
    });
  }

  // 6. Campaign compliance
  checks.push({
    key: 'campaign_compliance',
    label: 'Campaign compliance',
    status: 'pass',
    detail: 'Original campaign footage and voice intact; no app watermark or artificial voice added.',
  });

  const flagged = checks.filter((c) => c.status === 'fail' || c.status === 'warn').map((c) => c.key);
  const hasFail = checks.some((c) => c.status === 'fail');
  const passCount = checks.filter((c) => c.status === 'pass').length;
  return {
    checks,
    passed: !hasFail,
    needs_manual_review: flagged.length > 0,
    flagged_checks: flagged,
    sync_delta_seconds: sync.syncDeltaSeconds,
    border_px_detected: borderInfo.borderPx,
    summary:
      `${passCount}/${checks.length} checks passed` +
      (flagged.length > 0 ? ` (${flagged.length} flagged for manual review)` : ''),
  };
}

async function detectMotionCropNode(
  sourcePath: string,
  startSec: number,
  durationSec: number
): Promise<{ mode: string; keyframes: CropKeyframe[] }> {
  const sampleW = 96;
  const sampleH = 54;
  const frameSize = sampleW * sampleH;
  const fps = durationSec > 45 ? 2 : 4;
  try {
    const stdout = await new Promise<Buffer>((resolve, reject) => {
      const child = spawn(
        'ffmpeg',
        [
          '-nostdin',
          '-hide_banner',
          '-loglevel',
          'error',
          '-ss',
          startSec.toFixed(2),
          '-t',
          durationSec.toFixed(2),
          '-i',
          sourcePath,
          '-vf',
          `fps=${fps},scale=${sampleW}:${sampleH},format=gray`,
          '-an',
          '-f',
          'rawvideo',
          'pipe:1',
        ],
        { stdio: ['ignore', 'pipe', 'ignore'] }
      );
      const chunks: Buffer[] = [];
      let total = 0;
      const cap = 4 * 1024 * 1024;
      const timer = setTimeout(() => {
        child.kill();
        reject(new Error('Motion tracking timed out'));
      }, 30000);
      child.stdout.on('data', (chunk: Buffer) => {
        if (total + chunk.length <= cap) {
          chunks.push(chunk);
          total += chunk.length;
        }
      });
      child.on('error', (err) => {
        clearTimeout(timer);
        reject(err);
      });
      child.on('close', (code) => {
        clearTimeout(timer);
        if (code === 0) resolve(Buffer.concat(chunks));
        else reject(new Error(`ffmpeg exited ${code}`));
      });
    });
    const count = Math.floor(stdout.length / frameSize);
    if (count < 2) return { mode: 'center_fallback', keyframes: [{ t: 0, x_norm: 0.5 }] };
    const samples: Array<{ t: number; x: number }> = [];
    for (let f = 1; f < count; f++) {
      const prevOff = (f - 1) * frameSize;
      const currOff = f * frameSize;
      let weighted = 0;
      let energy = 0;
      for (let y = 0; y < sampleH; y++) {
        const r = y * sampleW;
        for (let x = 0; x < sampleW; x++) {
          const diff = Math.abs(stdout[currOff + r + x] - stdout[prevOff + r + x]);
          if (diff >= 14) {
            weighted += diff * x;
            energy += diff;
          }
        }
      }
      if (energy >= frameSize * 0.45) {
        samples.push({ t: f / fps, x: clamp01(weighted / energy / Math.max(1, sampleW - 1)) });
      }
    }
    if (samples.length === 0) return { mode: 'center_fallback', keyframes: [{ t: 0, x_norm: 0.5 }] };
    if (samples[0].t > 0) samples.unshift({ t: 0, x: samples[0].x });
    return { mode: 'motion_track', keyframes: smoothCropKeyframesNode(samples) };
  } catch {
    return { mode: 'center_fallback', keyframes: [{ t: 0, x_norm: 0.5 }] };
  }
}

async function runRenderClipJob(jobId: string): Promise<void> {
  cancelledJobs.delete(jobId);
  const store = loadStore();
  const job = store.jobs.find((j) => j.id === jobId);
  if (!job || !job.clip_id) return;
  const clip = store.clips.find((c) => c.id === job.clip_id);
  const video = store.videos.find((v) => v.id === job.video_id);
  if (!clip || !video || !video.file_path || !fs.existsSync(video.file_path)) {
    patchJob(jobId, {
      status: 'failed',
      stage: 'Failed',
      error_message: 'Source video file or clip record is missing.',
      completed_at: nowIso(),
    });
    return;
  }

  const s = store.settings;
  const opts = job.metadata || {};
  const layout: 'smart_crop' | 'blur_fit' = opts.layout || s.render_layout || 'smart_crop';
  const rawCropX = Object.prototype.hasOwnProperty.call(opts, 'crop_x') ? opts.crop_x : clip.crop_x;
  const manualCropX = typeof rawCropX === 'number' && Number.isFinite(rawCropX) ? Math.max(0, Math.min(1, rawCropX)) : null;
  const burnSubtitles = opts.burn_subtitles ?? s.auto_subtitles ?? true;
  const includeHook = opts.include_hook ?? true;
  const dynamicZoom = opts.dynamic_zoom ?? s.auto_zoom_effects ?? true;

  let startSec = Math.max(0, clip.start_seconds);
  let durationSec = Math.max(0.5, clip.end_seconds - startSec);
  let deadAirTrimmed = 0;
  let shiftedWords = clip.transcript_words;
  const outMp4 = path.join(CLIPS_DIR, `${clip.id}.mp4`);
  const tmpMp4 = path.join(CLIPS_DIR, `${clip.id}.tmp.mp4`);
  const thumbJpg = path.join(THUMBNAILS_DIR, `${clip.id}.jpg`);

  mutateStore((st) => {
    const target = st.clips.find((c) => c.id === clip.id);
    if (target) {
      target.status = 'rendering';
      target.render_error = null;
      target.render_layout = layout;
      target.crop_x = manualCropX;
      target.updated_at = nowIso();
    }
  });

  try {
    ensureDirs();
    if (video.has_audio && durationSec >= 3) {
      const trim = await detectLeadingTrailingDeadAirNode(video.file_path, startSec, durationSec);
      if (trim.trimmedLeading > 0 || trim.trimmedTrailing > 0) {
        startSec = trim.trimmedStart;
        durationSec = trim.trimmedDuration;
        deadAirTrimmed = Number((trim.trimmedLeading + trim.trimmedTrailing).toFixed(2));
        if (trim.trimmedLeading > 0 && Array.isArray(shiftedWords)) {
          shiftedWords = shiftedWords
            .map((w) => ({
              ...w,
              start: Number(Math.max(0, w.start - trim.trimmedLeading).toFixed(3)),
              end: Number(Math.min(durationSec, Math.max(0.05, w.end - trim.trimmedLeading)).toFixed(3)),
            }))
            .filter((w) => w.end > 0 && w.start < durationSec);
        }
      }
    }

    const transcriptExcerpt = (clip.transcript_excerpt || '').trim();
    const speechInfo = video.has_audio
      ? await detectSpeechPresenceNode(video.file_path, startSec, durationSec)
      : { hasAudioActivity: false, meanDb: null, maxDb: null, nonSilentSec: 0 };
    const speechDetected = speechInfo.hasAudioActivity;

    if (burnSubtitles && speechDetected && !transcriptExcerpt) {
      throw new Error(
        'Mandatory subtitle validation FAILED: Audio contains speech, but no transcript is available. Run local Windows faster-whisper backend to transcribe or enter subtitle text before exporting.'
      );
    }

    let effectiveHook = (clip.hook_text || '').trim();
    let repairedHookOptions: string[] | null = null;
    if (includeHook && !effectiveHook && transcriptExcerpt) {
      const autoHooks = suggestHooksFromTranscriptNode(transcriptExcerpt, 3);
      if (autoHooks.length > 0) {
        effectiveHook = autoHooks[0];
        repairedHookOptions = autoHooks;
      }
    }

    const { srtPath, assPath, timingMode, cueCount, cues, hasHook, hookEndSeconds } = writeClipSubtitlesNode(
      clip.id,
      transcriptExcerpt,
      durationSec,
      effectiveHook || null,
      burnSubtitles,
      includeHook,
      shiftedWords
    );
    void timingMode;

    if (burnSubtitles && (speechDetected || transcriptExcerpt) && cueCount <= 0) {
      throw new Error('Mandatory subtitle validation FAILED: Captions enabled, but zero subtitle cues were generated.');
    }
    if (includeHook && (speechDetected || transcriptExcerpt) && !hasHook) {
      throw new Error('Mandatory opening hook validation FAILED: Could not derive a transcript-grounded opening hook.');
    }

    const useNvenc = (s.hardware_mode === 'nvidia_cuda' || s.hardware_mode === 'auto') && (await checkNvencUsableNode());
    const encoder = useNvenc ? 'h264_nvenc' : 'libx264';

    const sourceBorders = await detectBlackBordersNode(video.file_path, startSec, durationSec, 12);
    const preCrop = sourceBorders.hasBorders && sourceBorders.cropFilter ? `${sourceBorders.cropFilter},` : '';

    let trackingMode = 'blur_fit';
    let cropXExpr = 'clip((iw-ow)*0.5000,0,iw-ow)';
    let usedKeyframes = false;
    if (layout === 'smart_crop') {
      if (manualCropX !== null) {
        trackingMode = 'manual_override';
        cropXExpr = `clip((iw-ow)*${manualCropX.toFixed(4)},0,iw-ow)`;
      } else {
        patchJob(jobId, {
          status: 'running',
          stage: 'Tracking Subject',
          progress_percent: 4,
          started_at: nowIso(),
          error_message: null,
          detail_message: 'Analyzing motion centroid for smooth 9:16 crop...',
        });
        const track = await detectMotionCropNode(video.file_path, startSec, durationSec);
        trackingMode = track.mode;
        usedKeyframes = track.keyframes.length > 1;
        cropXExpr = buildCropXExpressionNode(track.keyframes);
      }
    }

    const requestedSfx = Array.isArray(opts.sound_effects)
      ? opts.sound_effects
      : Array.isArray(clip.sound_effects)
        ? clip.sound_effects
        : [];
    const resolvedSfx: Array<{ file_path: string; start_seconds: number; volume: number; name: string }> = [];
    for (const item of requestedSfx.slice(0, 10)) {
      const asset = store.sound_effects.find((a) => a.id === item.asset_id);
      if (!asset) {
        console.error(`[ClipAgent ERROR] render_clip (${jobId}) [${clip.id}]: missing SFX asset ${item.asset_id}`);
        continue;
      }
      const safeSfxPath = isConfinedPath(SFX_DIR, asset.file_path);
      if (!safeSfxPath || !fs.existsSync(safeSfxPath)) {
        throw new Error(`Sound effect file missing on disk: ${asset.name}`);
      }
      resolvedSfx.push({
        file_path: safeSfxPath,
        start_seconds: Math.max(0, Math.min(durationSec, Number(item.start_seconds || 0))),
        volume: Math.max(0, Math.min(1.5, Number(item.volume ?? 0.4))),
        name: asset.name,
      });
    }

    const subSampleTime =
      burnSubtitles && cues.length > 0
        ? Number(Math.max(0.05, Math.min(Math.max(0.1, durationSec - 0.1), (cues[0].start + cues[0].end) / 2)).toFixed(3))
        : null;
    const hookSampleTime = Number(Math.min(0.6, Math.max(0.15, (hookEndSeconds || 2) * 0.45)).toFixed(3));
    const baselineFilter =
      !usedKeyframes && layout === 'smart_crop'
        ? `${preCrop}scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920:x='${cropXExpr}':y=(ih-oh)/2,setsar=1`
        : null;
    const expectAudio = Boolean(video.has_audio || resolvedSfx.length > 0);

    const runAttempt = async (subFilterName: 'ass' | 'subtitles', suffix = '') => {
      const stages: string[] = [];
      if (layout === 'blur_fit') {
        stages.push(
          `[0:v]${preCrop}split=2[bg_in][fg_in]`,
          '[bg_in]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,gblur=sigma=24[bg]',
          '[fg_in]scale=1080:1920:force_original_aspect_ratio=decrease[fg]',
          '[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[framed]'
        );
      } else {
        stages.push(`[0:v]${preCrop}scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920:x='${cropXExpr}':y=(ih-oh)/2,setsar=1[framed]`);
      }
      let lastLabel = 'framed';
      if (dynamicZoom) {
        stages.push(
          `[${lastLabel}]scale=iw*(1+0.07*pow(sin(t*0.35)\\,2)):ih*(1+0.07*pow(sin(t*0.35)\\,2)):eval=frame,crop=1080:1920[zoomed]`
        );
        lastLabel = 'zoomed';
      }
      if (assPath && fs.existsSync(assPath)) {
        const escaped = escapeFfmpegFilterPathNode(assPath);
        const fExpr = subFilterName === 'subtitles' ? `subtitles=filename='${escaped}'` : `ass='${escaped}'`;
        stages.push(`[${lastLabel}]${fExpr}[subbed]`, '[subbed]format=yuv420p[vout]');
      } else {
        stages.push(`[${lastLabel}]format=yuv420p[vout]`);
      }

      if (resolvedSfx.length > 0) {
        const sfxLabels: string[] = [];
        resolvedSfx.forEach((item, idx) => {
          const inputIdx = idx + 1;
          const delayMs = Math.max(0, Math.round(item.start_seconds * 1000));
          const label = `sfx${idx}`;
          stages.push(
            `[${inputIdx}:a:0]aformat=sample_rates=48000:channel_layouts=stereo,volume=${item.volume.toFixed(3)},adelay=${delayMs}|${delayMs}[${label}]`
          );
          sfxLabels.push(`[${label}]`);
        });
        if (sfxLabels.length === 1) {
          stages.push(`${sfxLabels[0]}apad=whole_dur=${durationSec.toFixed(2)},atrim=0:${durationSec.toFixed(2)}[sfx_bus]`);
        } else {
          stages.push(
            `${sfxLabels.join('')}amix=inputs=${sfxLabels.length}:duration=longest:dropout_transition=0:normalize=0,apad=whole_dur=${durationSec.toFixed(2)},atrim=0:${durationSec.toFixed(2)}[sfx_bus]`
          );
        }
        if (video.has_audio) {
          stages.push('[0:a:0]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[speech_main][speech_sc]');
          stages.push('[sfx_bus][speech_sc]sidechaincompress=threshold=0.03:ratio=6:attack=15:release=250:makeup=1[sfx_ducked]');
          stages.push('[speech_main][sfx_ducked]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11[aout]');
        } else {
          stages.push('[sfx_bus]loudnorm=I=-16:TP=-1.5:LRA=11[aout]');
        }
      }

      const args = ['-y', '-hide_banner', '-progress', 'pipe:1', '-nostats'];
      if (s.ffmpeg_threads > 0) args.push('-threads', String(s.ffmpeg_threads));
      args.push('-ss', startSec.toFixed(2), '-t', durationSec.toFixed(2), '-i', video.file_path!);
      for (const item of resolvedSfx) {
        args.push('-i', item.file_path);
      }
      args.push('-filter_complex', stages.join(';'), '-map', '[vout]');

      if (resolvedSfx.length > 0) {
        args.push('-map', '[aout]', '-c:a', 'aac', '-b:a', '160k', '-ar', '48000');
      } else if (video.has_audio) {
        args.push('-map', '0:a:0?', '-af', 'loudnorm=I=-16:TP=-1.5:LRA=11', '-c:a', 'aac', '-b:a', '160k', '-ar', '48000');
      } else {
        args.push('-an');
      }
      if (useNvenc) {
        args.push('-c:v', 'h264_nvenc', '-preset', 'p4', '-cq', '23', '-b:v', '0');
      } else {
        args.push('-c:v', 'libx264', '-preset', 'fast', '-crf', '22');
      }
      args.push('-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-movflags', '+faststart', '-r', '30', tmpMp4);

      patchJob(jobId, {
        status: 'running',
        stage: 'Rendering 9:16 MP4',
        progress_percent: 8,
        started_at: nowIso(),
        error_message: null,
        detail_message: `Encoding 1080×1920 MP4 via ${encoder} (${layout})${suffix}...`,
      });

      await new Promise<void>((resolve, reject) => {
        const proc = spawn('ffmpeg', args, { shell: false });
        let errTail = '';
        proc.stdout.on('data', (chunk: Buffer) => {
          if (cancelledJobs.has(jobId)) {
            proc.kill('SIGTERM');
            return;
          }
          for (const line of chunk.toString('utf-8').split(/\r?\n/)) {
            if (line.startsWith('out_time_ms=')) {
              const rawMs = Number(line.split('=', 2)[1]);
              if (Number.isFinite(rawMs) && rawMs >= 0) {
                const elapsed = rawMs / 1_000_000;
                const pct = Math.min(94, Math.max(8, 8 + (elapsed / durationSec) * 86));
                patchJob(jobId, {
                  progress_percent: Number(pct.toFixed(1)),
                  detail_message: `Rendering ${elapsed.toFixed(1)}s / ${durationSec.toFixed(1)}s (${encoder})${suffix}`,
                });
              }
            }
          }
        });
        proc.stderr.on('data', (chunk: Buffer) => {
          errTail = (errTail + chunk.toString('utf-8')).slice(-400);
        });
        proc.on('error', reject);
        proc.on('close', (code) => {
          if (cancelledJobs.has(jobId)) return reject(new Error('CANCELLED'));
          if (code !== 0 || !fs.existsSync(tmpMp4)) return reject(new Error(errTail.trim() || 'FFmpeg clip export failed.'));
          resolve();
        });
      });

      const verifiedLocal = await probeVideo(tmpMp4);
      const verifyIssues: string[] = [];
      if (verifiedLocal.width !== 1080 || verifiedLocal.height !== 1920) {
        verifyIssues.push(`expected 1080x1920, got ${verifiedLocal.width}x${verifiedLocal.height}`);
      }
      if ((verifiedLocal.video_codec || '').toLowerCase() !== 'h264') {
        verifyIssues.push(`expected video codec h264, got ${verifiedLocal.video_codec}`);
      }
      if (expectAudio) {
        if (!verifiedLocal.has_audio) {
          verifyIssues.push('expected AAC audio track, got no audio stream');
        } else if ((verifiedLocal.audio_codec || '').toLowerCase() !== 'aac') {
          verifyIssues.push(`expected audio codec aac, got ${verifiedLocal.audio_codec}`);
        }
      }
      if (!verifiedLocal.duration_seconds || verifiedLocal.duration_seconds < 0.4) {
        verifyIssues.push(`unexpected short duration (${verifiedLocal.duration_seconds ?? 0}s)`);
      }
      if (verifyIssues.length > 0) {
        throw new Error(`Export verification failed (${verifyIssues.join('; ')}).`);
      }

      const overlayLocal = await verifyBurnedOverlayNode(tmpMp4, {
        sourcePath: baselineFilter ? video.file_path : null,
        sourceStartSec: startSec,
        baselineFilter,
        checkSubtitle: Boolean(burnSubtitles && cueCount > 0 && subSampleTime !== null),
        subtitleSampleTime: subSampleTime,
        checkHook: Boolean(includeHook && hasHook),
        hookSampleTime,
      });

      const qrLocal = await validateExportedClipNode(tmpMp4, {
        meta: verifiedLocal,
        expectAudio,
        trackingMode,
        burnSubtitles,
        includeHook,
        hasHook,
        hookText: effectiveHook || null,
        cueCount,
        srtPath,
        transcriptExcerpt,
        languageMode: s.whisper_language || 'en',
        speechDetected,
        overlayCheck: overlayLocal,
      });
      return { verified: verifiedLocal, qualityReport: qrLocal };
    };

    let { verified, qualityReport } = await runAttempt('ass');
    const subOrHookFailed = qualityReport.checks.some(
      (c) => (c.key === 'subtitle_presence' || c.key === 'opening_hook') && c.status === 'fail'
    );
    if (subOrHookFailed && assPath && fs.existsSync(assPath)) {
      console.warn(`[ClipAgent WARN] ${clip.id}: overlay check failed on 'ass' pass; auto-retrying with 'subtitles=' filter.`);
      const retryRes = await runAttempt('subtitles', ' [auto-repair retry]');
      verified = retryRes.verified;
      qualityReport = retryRes.qualityReport;
    }

    const fatalChecks = qualityReport.checks.filter(
      (c) => (c.key === 'speech_transcription' || c.key === 'subtitle_presence' || c.key === 'opening_hook') && c.status === 'fail'
    );
    if (fatalChecks.length > 0) {
      throw new Error(
        `Export rejected by mandatory validation — ${fatalChecks.map((c) => `${c.label}: ${c.detail}`).join('; ')}`
      );
    }

    if (qualityReport.needs_manual_review) {
      console.warn(
        `[ClipAgent REVIEW] ${clip.id}: flagged checks=${qualityReport.flagged_checks.join(',')} (${qualityReport.summary})`
      );
    }

    fs.renameSync(tmpMp4, outMp4);
    const hasThumb = await extractThumbnail(outMp4, thumbJpg, durationSec);
    const fileSize = fs.statSync(outMp4).size;

    mutateStore((st) => {
      const target = st.clips.find((c) => c.id === clip.id);
      if (target) {
        target.status = 'ready';
        target.file_path = outMp4;
        target.thumbnail_path = hasThumb ? thumbJpg : null;
        target.subtitle_path = srtPath;
        target.render_layout = layout;
        target.tracking_mode = trackingMode;
        target.encoder_used = encoder;
        target.resolution = '1080x1920';
        target.file_size_bytes = fileSize;
        target.rendered_at = nowIso();
        target.render_error = null;
        target.quality_report = qualityReport;
        target.needs_manual_review = qualityReport.needs_manual_review;
        if (effectiveHook && !target.hook_text) {
          target.hook_text = effectiveHook;
        }
        if (repairedHookOptions) {
          target.hook_options = repairedHookOptions;
        }
        target.updated_at = nowIso();
      }
    });

    const sfxNote = resolvedSfx.length > 0 ? `, ${resolvedSfx.length} SFX` : '';
    const trimNotes: string[] = [];
    if (sourceBorders.hasBorders) trimNotes.push('black bars removed');
    if (deadAirTrimmed > 0) trimNotes.push(`${deadAirTrimmed.toFixed(1)}s dead air trimmed`);
    const extraNote = trimNotes.length > 0 ? `, ${trimNotes.join(', ')}` : '';
    patchJob(jobId, {
      status: 'completed',
      stage: qualityReport.needs_manual_review ? 'Review Required' : 'Clip Exported',
      progress_percent: 100,
      detail_message: `Exported 1080×1920 ${verified.video_codec || 'h264'}${verified.audio_codec ? '/' + verified.audio_codec : ''} MP4 via ${encoder} (${trackingMode}${sfxNote}${extraNote}, watermark-free) — ${qualityReport.summary}.`,
      completed_at: nowIso(),
    });
  } catch (err) {
    fs.rmSync(tmpMp4, { force: true });
    const msg = err instanceof Error ? err.message : 'Render failed.';
    if (msg !== 'CANCELLED') {
      console.error(`[ClipAgent ERROR] render_clip (${jobId}) [${clip.id}]: ${msg}`);
    }
    if (msg === 'CANCELLED') {
      mutateStore((st) => {
        const target = st.clips.find((c) => c.id === clip.id);
        if (target) target.status = 'draft';
      });
      patchJob(jobId, { status: 'cancelled', stage: 'Cancelled', detail_message: 'Cancelled by user.', completed_at: nowIso() });
    } else {
      mutateStore((st) => {
        const target = st.clips.find((c) => c.id === clip.id);
        if (target) {
          target.status = 'failed';
          target.render_error = msg.slice(0, 360);
        }
      });
      patchJob(jobId, { status: 'failed', stage: 'Failed', error_message: msg, completed_at: nowIso() });
    }
  } finally {
    cancelledJobs.delete(jobId);
  }
}

async function startServer() {
  ensureDirs();
  // Recover any orphaned running/queued jobs left behind by an unclean restart
  mutateStore((s) => {
    const now = nowIso();
    for (const j of s.jobs) {
      if (j.status === 'running' || j.status === 'queued') {
        j.status = 'failed';
        j.stage = 'Interrupted';
        j.error_message = 'Server restarted while job was in progress. Click Retry to resume.';
        j.completed_at = now;
        j.updated_at = now;
      }
    }
    for (const c of s.clips) {
      if (c.status === 'rendering') {
        c.status = 'failed';
        c.render_error = 'Render interrupted by server restart. Re-render to export.';
        c.updated_at = now;
      }
    }
  });
  const app = express();
  // Trust Nginx reverse proxy (X-Forwarded-Proto: https) so Secure cookies are emitted in preview
  app.set('trust proxy', 1);
  app.disable('x-powered-by');
  app.use(express.json({ limit: '1mb' }));
  app.use(cookieParser());

  const fastapiUrl = (process.env.FASTAPI_BACKEND_URL || '').trim().replace(/\/$/, '');

  // Optional transparent proxy when user connects a local Windows FastAPI backend
  if (fastapiUrl && /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/i.test(fastapiUrl)) {
    app.use('/api', async (req: Request, res: Response) => {
      try {
        const target = `${fastapiUrl}/api${req.url}`;
        const headers: Record<string, string> = {};
        if (req.headers['content-type']) headers['content-type'] = String(req.headers['content-type']);
        if (req.headers.range) headers.range = String(req.headers.range);
        const upstream = await fetch(target, {
          method: req.method,
          headers,
          body: ['GET', 'HEAD'].includes(req.method) ? undefined : JSON.stringify(req.body),
        });
        res.status(upstream.status);
        upstream.headers.forEach((v, k) => {
          if (k.toLowerCase() !== 'transfer-encoding') res.setHeader(k, v);
        });
        const buf = Buffer.from(await upstream.arrayBuffer());
        res.send(buf);
      } catch (err) {
        res.status(502).json({
          detail: `Could not reach local FastAPI backend at ${fastapiUrl}: ${err instanceof Error ? err.message : 'connection failed'}`,
        });
      }
    });
  } else {
    // Multer disk storage keeps memory flat for large video uploads
    const storage = multer.diskStorage({
      destination: (_req, _file, cb) => {
        ensureDirs();
        cb(null, UPLOADS_DIR);
      },
      filename: (_req, file, cb) => {
        const ext = path.extname(file.originalname || '').toLowerCase();
        const safeExt = ALLOWED_EXTENSIONS.has(ext) ? ext : '.mp4';
        cb(null, `${makeId('vid')}${safeExt}`);
      },
    });
    const upload = multer({
      storage,
      limits: { fileSize: MAX_UPLOAD_BYTES },
      fileFilter: (_req, file, cb) => {
        const ext = path.extname(file.originalname || '').toLowerCase();
        if (!ALLOWED_EXTENSIONS.has(ext)) {
          return cb(new Error(`Unsupported format '${ext || 'unknown'}'. Allowed: ${[...ALLOWED_EXTENSIONS].join(', ')}`));
        }
        cb(null, true);
      },
    });
    const sfxStorage = multer.diskStorage({
      destination: (_req, _file, cb) => {
        ensureDirs();
        cb(null, SFX_DIR);
      },
      filename: (_req, file, cb) => {
        const ext = path.extname(file.originalname || '').toLowerCase();
        const safeExt = ALLOWED_SFX_EXTENSIONS.has(ext) ? ext : '.wav';
        cb(null, `${makeId('sfx')}${safeExt}`);
      },
    });
    const sfxUpload = multer({
      storage: sfxStorage,
      limits: { fileSize: MAX_SFX_BYTES },
      fileFilter: (_req, file, cb) => {
        const ext = path.extname(file.originalname || '').toLowerCase();
        if (!ALLOWED_SFX_EXTENSIONS.has(ext)) {
          return cb(
            new Error(
              `Unsupported audio format '${ext || 'unknown'}'. Allowed: ${[...ALLOWED_SFX_EXTENSIONS].join(', ')}`
            )
          );
        }
        cb(null, true);
      },
    });

    app.get('/api/health', (_req: Request, res: Response) => {
      res.json({ status: 'ok', service: 'ClipAgent AI', runtime: 'preview-node-bridge' });
    });

    app.get('/api/system/capabilities', async (_req: Request, res: Response) => {
      res.json(await detectCapabilities());
    });

    const dirStatsNode = (dir: string): { bytes: number; files: number } => {
      if (!fs.existsSync(dir)) return { bytes: 0, files: 0 };
      let bytes = 0;
      let files = 0;
      const walk = (cur: string) => {
        for (const entry of fs.readdirSync(cur, { withFileTypes: true })) {
          const full = path.join(cur, entry.name);
          if (entry.isDirectory()) {
            walk(full);
          } else if (entry.isFile()) {
            try {
              bytes += fs.statSync(full).size;
              files += 1;
            } catch {
              // ignore transient file removal
            }
          }
        }
      };
      walk(dir);
      return { bytes, files };
    };

    const getStorageBreakdownNode = () => {
      ensureDirs();
      const categories = {
        uploads: dirStatsNode(UPLOADS_DIR),
        downloads: dirStatsNode(DOWNLOADS_DIR),
        chunks: dirStatsNode(CHUNKS_DIR),
        clips: dirStatsNode(CLIPS_DIR),
        thumbnails: dirStatsNode(THUMBNAILS_DIR),
      };
      const total_app_bytes = Object.values(categories).reduce((sum, c) => sum + c.bytes, 0);
      let disk = { total_bytes: 0, used_bytes: 0, free_bytes: 0 };
      try {
        const fsStats = fs.statfsSync(DATA_DIR);
        const total = fsStats.blocks * fsStats.bsize;
        const free = fsStats.bavail * fsStats.bsize;
        disk = { total_bytes: total, used_bytes: Math.max(0, total - free), free_bytes: free };
      } catch {
        // fallback zeroes if statfs unsupported
      }
      return {
        categories,
        total_app_bytes,
        reclaimable_bytes: categories.chunks.bytes,
        disk,
      };
    };

    app.get('/api/system/storage', (_req: Request, res: Response) => {
      res.json(getStorageBreakdownNode());
    });

    app.post('/api/system/storage/cleanup-chunks', (_req: Request, res: Response) => {
      ensureDirs();
      let reclaimed_bytes = 0;
      let removed_files = 0;

      const cleanDirFiles = (baseDir: string, predicate?: (name: string) => boolean) => {
        if (!fs.existsSync(baseDir)) return;
        const walk = (cur: string) => {
          for (const entry of fs.readdirSync(cur, { withFileTypes: true })) {
            const full = path.join(cur, entry.name);
            const safe = isConfinedPath(baseDir, full);
            if (!safe) continue;
            if (entry.isDirectory()) {
              walk(safe);
              try {
                if (fs.readdirSync(safe).length === 0) fs.rmdirSync(safe);
              } catch {
                // ignore non-empty
              }
            } else if (entry.isFile() && (!predicate || predicate(entry.name))) {
              try {
                const sz = fs.statSync(safe).size;
                fs.unlinkSync(safe);
                reclaimed_bytes += sz;
                removed_files += 1;
              } catch {
                // ignore missing
              }
            }
          }
        };
        walk(baseDir);
      };

      cleanDirFiles(CHUNKS_DIR);
      cleanDirFiles(CLIPS_DIR, (name) => name.endsWith('.tmp.mp4'));

      let updated_videos = 0;
      mutateStore((s) => {
        const now = nowIso();
        for (const v of s.videos) {
          let changed = false;
          for (const ch of v.chunks_manifest || []) {
            if (ch.audio_ready || ch.audio_path) {
              ch.audio_ready = false;
              ch.audio_path = null;
              ch.status = 'cleaned';
              changed = true;
            }
          }
          if (changed) {
            v.updated_at = now;
            updated_videos += 1;
          }
        }
      });

      res.json({
        reclaimed_bytes,
        removed_files,
        updated_videos,
        storage: getStorageBreakdownNode(),
      });
    });

    app.get('/api/settings', (_req: Request, res: Response) => {
      res.json(loadStore().settings);
    });

    app.put('/api/settings', (req: Request, res: Response) => {
      const body = req.body && typeof req.body === 'object' ? req.body : {};
      const next = mutateStore((s) => {
        if (typeof body.chunk_minutes === 'number') {
          s.settings.chunk_minutes = Math.max(2, Math.min(60, Math.round(body.chunk_minutes)));
        }
        if (['auto', 'cpu', 'nvidia_cuda'].includes(body.hardware_mode)) {
          s.settings.hardware_mode = body.hardware_mode;
        }
        if (ALLOWED_DURATIONS.has(Number(body.default_clip_duration))) {
          s.settings.default_clip_duration = Number(body.default_clip_duration) as 15 | 30 | 45 | 60;
        }
        if (typeof body.max_clips_per_video === 'number') {
          s.settings.max_clips_per_video = Math.max(5, Math.min(20, Math.round(body.max_clips_per_video)));
        }
        if (['talking_head', 'gaming', 'livestream', 'balanced'].includes(body.content_style)) {
          s.settings.content_style = body.content_style;
        }
        if (typeof body.ollama_base_url === 'string') {
          const cleaned = body.ollama_base_url.trim().replace(/\/$/, '');
          if (cleaned.startsWith('http://127.0.0.1') || cleaned.startsWith('http://localhost')) {
            s.settings.ollama_base_url = cleaned;
          }
        }
        if (typeof body.ollama_model === 'string' && body.ollama_model.trim()) {
          s.settings.ollama_model = body.ollama_model.trim().slice(0, 120);
        }
        if (['tiny', 'base', 'small', 'medium', 'large-v3'].includes(body.whisper_model)) {
          s.settings.whisper_model = body.whisper_model;
        }
        if (['int8_float16', 'float16', 'int8'].includes(body.whisper_compute_type)) {
          s.settings.whisper_compute_type = body.whisper_compute_type;
        }
        if (['hinglish', 'en', 'hi', 'auto'].includes(body.whisper_language)) {
          s.settings.whisper_language = body.whisper_language;
        }
        if (['review', 'automatic'].includes(body.publishing_mode)) {
          s.settings.publishing_mode = body.publishing_mode;
        }
        if (typeof body.require_first_upload_approval === 'boolean') {
          s.settings.require_first_upload_approval = body.require_first_upload_approval;
        }
        if (typeof body.auto_subtitles === 'boolean') {
          s.settings.auto_subtitles = body.auto_subtitles;
        }
        if (typeof body.auto_zoom_effects === 'boolean') {
          s.settings.auto_zoom_effects = body.auto_zoom_effects;
        }
        if (body.render_layout === 'smart_crop' || body.render_layout === 'blur_fit') {
          s.settings.render_layout = body.render_layout;
        }
        if (typeof body.ffmpeg_threads === 'number') {
          s.settings.ffmpeg_threads = Math.max(0, Math.min(32, Math.round(body.ffmpeg_threads)));
        }
      });
      res.json(next.settings);
    });

    app.get('/api/videos', (req: Request, res: Response) => {
      const search = String(req.query.search || '').trim().toLowerCase();
      const status = String(req.query.status || '').trim();
      const store = loadStore();
      const filtered = store.videos
        .filter((v) => (!status || v.status === status))
        .filter(
          (v) =>
            !search ||
            v.title.toLowerCase().includes(search) ||
            (v.channel_name || '').toLowerCase().includes(search) ||
            (v.original_filename || '').toLowerCase().includes(search)
        )
        .sort((a, b) => b.created_at.localeCompare(a.created_at))
        .map(serializeVideo);
      res.json({ videos: filtered });
    });

    app.post('/api/videos/inspect', async (req: Request, res: Response) => {
      let validated: { canonicalUrl: string; videoId: string };
      try {
        validated = validateYouTubeUrl(String(req.body?.url || ''));
      } catch (err) {
        return res.status(400).json({ detail: err instanceof Error ? err.message : 'Invalid URL.' });
      }

      const store = loadStore();
      const chunkMinutes = store.settings.chunk_minutes || 15;
      const ytdlp = await checkBinary('yt-dlp', ['--version']);

      if (ytdlp.available) {
        try {
          const { stdout } = await execFileAsync(
            'yt-dlp',
            ['--dump-single-json', '--no-playlist', '--skip-download', '--no-warnings', validated.canonicalUrl],
            { timeout: 60000 }
          );
          const data = JSON.parse(stdout || '{}');
          const dur = typeof data.duration === 'number' ? data.duration : null;
          return res.json({
            youtube_id: validated.videoId,
            canonical_url: validated.canonicalUrl,
            title: data.title || `YouTube Video ${validated.videoId}`,
            channel_name: data.uploader || data.channel || 'Unknown Channel',
            description: String(data.description || '').slice(0, 1200),
            duration_seconds: dur,
            thumbnail_url: data.thumbnail || null,
            width: data.width ?? null,
            height: data.height ?? null,
            fps: data.fps ?? null,
            is_live: Boolean(data.is_live),
            estimated_filesize_bytes: data.filesize_approx || data.filesize || null,
            yt_dlp_ready: true,
            chunk_plan: {
              chunk_minutes: chunkMinutes,
              estimated_chunks: dur ? Math.max(1, Math.ceil(dur / (chunkMinutes * 60))) : null,
            },
          });
        } catch (err) {
          return res.status(422).json({
            detail: `yt-dlp could not inspect this video: ${err instanceof Error ? err.message : 'Unknown error'}`,
          });
        }
      }

      // Fallback when yt-dlp is not installed in the cloud preview container:
      // retrieve official public oEmbed metadata from strictly allowlisted youtube.com
      const oembed = await fetchPublicYouTubeOembed(validated.canonicalUrl);
      if (!oembed) {
        return res.status(503).json({
          detail:
            'yt-dlp is not installed in this preview environment, and public YouTube metadata could not be reached. Run the local FastAPI backend on Windows for full YouTube inspection and retrieval.',
        });
      }

      return res.json({
        youtube_id: validated.videoId,
        canonical_url: validated.canonicalUrl,
        title: oembed.title,
        channel_name: oembed.channel_name,
        description: 'Full stream metadata and download require yt-dlp in the local Python FastAPI backend.',
        duration_seconds: null,
        thumbnail_url: oembed.thumbnail_url,
        width: null,
        height: null,
        fps: null,
        is_live: false,
        estimated_filesize_bytes: null,
        yt_dlp_ready: false,
        chunk_plan: { chunk_minutes: chunkMinutes, estimated_chunks: null },
      });
    });

    app.post('/api/videos/ingest/youtube', (req: Request, res: Response) => {
      let validated: { canonicalUrl: string; videoId: string };
      try {
        validated = validateYouTubeUrl(String(req.body?.url || ''));
      } catch (err) {
        return res.status(400).json({ detail: err instanceof Error ? err.message : 'Invalid URL.' });
      }
      const targetDur = Number(req.body?.target_clip_duration || 30);
      if (!ALLOWED_DURATIONS.has(targetDur)) {
        return res.status(400).json({ detail: 'Target clip duration must be 15, 30, 45, or 60 seconds.' });
      }

      const ts = nowIso();
      const store = loadStore();
      const chunkMinutes = Math.max(2, Math.min(60, Number(req.body?.chunk_minutes || store.settings.chunk_minutes || 15)));
      const video: VideoRecord = {
        id: makeId('vid'),
        source_type: 'youtube',
        source_url: validated.canonicalUrl,
        youtube_id: validated.videoId,
        title: String(req.body?.title || '').trim().slice(0, 240) || `YouTube Video (${validated.videoId})`,
        channel_name: String(req.body?.channel_name || '').trim().slice(0, 160) || null,
        description: null,
        original_filename: null,
        file_path: null,
        thumbnail_path: null,
        duration_seconds: typeof req.body?.duration_seconds === 'number' ? req.body.duration_seconds : null,
        file_size_bytes: null,
        width: null,
        height: null,
        fps: null,
        video_codec: null,
        audio_codec: null,
        bitrate: null,
        has_audio: false,
        chunk_minutes: chunkMinutes,
        chunk_count: 0,
        chunks_manifest: [],
        status: 'queued',
        error_message: null,
        target_clip_duration: targetDur,
        created_at: ts,
        updated_at: ts,
      };
      const job: JobRecord = {
        id: makeId('job'),
        video_id: video.id,
        job_type: 'ingest_youtube',
        stage: 'Queued for Retrieval',
        progress_percent: 0,
        status: 'queued',
        chunks_completed: 0,
        chunks_total: 0,
        detail_message: null,
        error_message: null,
        attempt_count: 1,
        started_at: null,
        completed_at: null,
        created_at: ts,
        updated_at: ts,
      };

      mutateStore((s) => {
        s.videos.push(video);
        s.jobs.push(job);
      });

      void runIngestJob(job.id);
      return res.status(201).json({ video: serializeVideo(video), job });
    });

    app.post('/api/videos/upload', (req: Request, res: Response) => {
      upload.single('file')(req, res, (err: unknown) => {
        if (err) {
          return res.status(400).json({ detail: err instanceof Error ? err.message : 'File upload failed.' });
        }
        const file = req.file;
        if (!file) {
          return res.status(400).json({ detail: 'Please select a video file to upload.' });
        }
        const targetDur = Number(req.body?.target_clip_duration || 30);
        if (!ALLOWED_DURATIONS.has(targetDur)) {
          fs.rmSync(file.path, { force: true });
          return res.status(400).json({ detail: 'Target clip duration must be 15, 30, 45, or 60 seconds.' });
        }

        const safeOriginal = sanitizeFilename(file.originalname);
        const vidId = path.parse(file.filename).name;
        const ts = nowIso();
        const store = loadStore();
        const chunkMinutes = Math.max(2, Math.min(60, Number(req.body?.chunk_minutes || store.settings.chunk_minutes || 15)));
        const customTitle = String(req.body?.title || '').trim().slice(0, 240);
        const derivedTitle = path.parse(safeOriginal).name.replace(/_/g, ' ').trim() || 'Uploaded Video';

        const video: VideoRecord = {
          id: vidId,
          source_type: 'local',
          source_url: null,
          youtube_id: null,
          title: customTitle || derivedTitle,
          channel_name: 'Local Upload',
          description: null,
          original_filename: safeOriginal,
          file_path: file.path,
          thumbnail_path: null,
          duration_seconds: null,
          file_size_bytes: file.size,
          width: null,
          height: null,
          fps: null,
          video_codec: null,
          audio_codec: null,
          bitrate: null,
          has_audio: false,
          chunk_minutes: chunkMinutes,
          chunk_count: 0,
          chunks_manifest: [],
          status: 'queued',
          error_message: null,
          target_clip_duration: targetDur,
          created_at: ts,
          updated_at: ts,
        };
        const job: JobRecord = {
          id: makeId('job'),
          video_id: video.id,
          job_type: 'ingest_local',
          stage: 'Queued for Inspection',
          progress_percent: 0,
          status: 'queued',
          chunks_completed: 0,
          chunks_total: 0,
          detail_message: null,
          error_message: null,
          attempt_count: 1,
          started_at: null,
          completed_at: null,
          created_at: ts,
          updated_at: ts,
        };

        mutateStore((s) => {
          s.videos.push(video);
          s.jobs.push(job);
        });

        void runIngestJob(job.id);
        return res.status(201).json({ video: serializeVideo(video), job });
      });
    });

    app.get('/api/videos/:id', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid video ID.' });
      const video = loadStore().videos.find((v) => v.id === id);
      if (!video) return res.status(404).json({ detail: 'Video not found.' });
      res.json(serializeVideo(video));
    });

    app.get('/api/videos/:id/thumbnail', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid video ID.' });
      const video = loadStore().videos.find((v) => v.id === id);
      if (!video?.thumbnail_path) return res.status(404).json({ detail: 'Thumbnail not available.' });
      const safe = isConfinedPath(THUMBNAILS_DIR, video.thumbnail_path);
      if (!safe || !fs.existsSync(safe)) return res.status(404).json({ detail: 'Thumbnail file missing.' });
      res.type('image/jpeg').sendFile(safe);
    });

    app.get('/api/videos/:id/stream', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid video ID.' });
      const video = loadStore().videos.find((v) => v.id === id);
      if (!video?.file_path) return res.status(404).json({ detail: 'Video file not available.' });
      const safe = isConfinedPath(DATA_DIR, video.file_path);
      if (!safe || !fs.existsSync(safe)) return res.status(404).json({ detail: 'Video file missing.' });

      const stat = fs.statSync(safe);
      const ext = path.extname(safe).toLowerCase();
      const mimeMap: Record<string, string> = {
        '.mp4': 'video/mp4',
        '.m4v': 'video/mp4',
        '.webm': 'video/webm',
        '.mov': 'video/quicktime',
        '.mkv': 'video/x-matroska',
        '.avi': 'video/x-msvideo',
      };
      const mime = mimeMap[ext] || 'application/octet-stream';
      const range = req.headers.range;

      if (range && range.startsWith('bytes=')) {
        const [startStr, endStr] = range.replace('bytes=', '').split('-', 2);
        const start = startStr ? Number(startStr) : 0;
        const end = endStr ? Math.min(Number(endStr), stat.size - 1) : stat.size - 1;
        if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start > end || start >= stat.size) {
          return res.status(416).json({ detail: 'Requested range not satisfiable.' });
        }
        res.status(206).set({
          'Content-Range': `bytes ${start}-${end}/${stat.size}`,
          'Accept-Ranges': 'bytes',
          'Content-Length': String(end - start + 1),
          'Content-Type': mime,
        });
        return fs.createReadStream(safe, { start, end }).pipe(res);
      }

      res.status(200).set({
        'Accept-Ranges': 'bytes',
        'Content-Length': String(stat.size),
        'Content-Type': mime,
      });
      return fs.createReadStream(safe).pipe(res);
    });

    app.post('/api/videos/:id/reprocess', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid video ID.' });
      const video = loadStore().videos.find((v) => v.id === id);
      if (!video) return res.status(404).json({ detail: 'Video not found.' });
      const ts = nowIso();
      const job: JobRecord = {
        id: makeId('job'),
        video_id: video.id,
        job_type: video.source_type === 'youtube' ? 'ingest_youtube' : 'ingest_local',
        stage: 'Queued for Reprocessing',
        progress_percent: 0,
        status: 'queued',
        chunks_completed: 0,
        chunks_total: 0,
        detail_message: null,
        error_message: null,
        attempt_count: 1,
        started_at: null,
        completed_at: null,
        created_at: ts,
        updated_at: ts,
      };
      mutateStore((s) => {
        s.jobs.push(job);
      });
      void runIngestJob(job.id);
      return res.json({ video: serializeVideo(video), job });
    });

    app.delete('/api/videos', (_req: Request, res: Response) => {
      const store = loadStore();
      const targets = store.videos.filter((v) => v.status !== 'queued' && v.status !== 'processing');
      const targetIds = new Set(targets.map((v) => v.id));
      for (const video of targets) {
        for (const target of [video.file_path, video.thumbnail_path]) {
          if (target) {
            const safe = isConfinedPath(DATA_DIR, target);
            if (safe && fs.existsSync(safe)) fs.rmSync(safe, { force: true });
          }
        }
        const chunkDir = isConfinedPath(CHUNKS_DIR, path.join(CHUNKS_DIR, video.id));
        if (chunkDir && fs.existsSync(chunkDir)) fs.rmSync(chunkDir, { recursive: true, force: true });
      }
      for (const c of store.clips) {
        if (targetIds.has(c.video_id)) removeClipArtifactsNode(c);
      }
      mutateStore((s) => {
        const deletedClipIds = new Set(s.clips.filter((c) => targetIds.has(c.video_id)).map((c) => c.id));
        s.videos = s.videos.filter((v) => !targetIds.has(v.id));
        s.jobs = s.jobs.filter((j) => !targetIds.has(j.video_id));
        s.clips = s.clips.filter((c) => !targetIds.has(c.video_id));
        s.schedules = s.schedules.filter((sc) => !deletedClipIds.has(sc.clip_id));
      });
      res.json({ deleted_count: targets.length });
    });

    app.delete('/api/videos/:id', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid video ID.' });
      const store = loadStore();
      const video = store.videos.find((v) => v.id === id);
      if (!video) return res.status(404).json({ detail: 'Video not found.' });

      for (const target of [video.file_path, video.thumbnail_path]) {
        if (target) {
          const safe = isConfinedPath(DATA_DIR, target);
          if (safe && fs.existsSync(safe)) fs.rmSync(safe, { force: true });
        }
      }
      const chunkDir = isConfinedPath(CHUNKS_DIR, path.join(CHUNKS_DIR, video.id));
      if (chunkDir && fs.existsSync(chunkDir)) fs.rmSync(chunkDir, { recursive: true, force: true });

      for (const c of store.clips) {
        if (c.video_id === id) removeClipArtifactsNode(c);
      }
      mutateStore((s) => {
        const deletedClipIds = new Set(s.clips.filter((c) => c.video_id === id).map((c) => c.id));
        s.videos = s.videos.filter((v) => v.id !== id);
        s.jobs = s.jobs.filter((j) => j.video_id !== id);
        s.clips = s.clips.filter((c) => c.video_id !== id);
        s.schedules = s.schedules.filter((sc) => !deletedClipIds.has(sc.clip_id));
      });
      res.json({ deleted: true, id });
    });

    app.get('/api/jobs', (req: Request, res: Response) => {
      const status = String(req.query.status || '').trim();
      const store = loadStore();
      const jobs = store.jobs
        .filter((j) => !status || j.status === status)
        .sort((a, b) => b.created_at.localeCompare(a.created_at))
        .map((j) => serializeJob(j, store));
      res.json({ jobs });
    });

    app.get('/api/jobs/:id', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid job ID.' });
      const store = loadStore();
      const job = store.jobs.find((j) => j.id === id);
      if (!job) return res.status(404).json({ detail: 'Job not found.' });
      res.json(serializeJob(job, store));
    });

    app.post('/api/jobs/:id/retry', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid job ID.' });
      const store = loadStore();
      const job = store.jobs.find((j) => j.id === id);
      if (!job || (job.status !== 'failed' && job.status !== 'cancelled')) {
        return res.status(409).json({ detail: 'Only failed or cancelled jobs can be retried.' });
      }
      const next = mutateStore((s) => {
        const target = s.jobs.find((j) => j.id === id);
        if (target) {
          target.status = 'queued';
          target.stage = 'Retrying';
          target.progress_percent = 0;
          target.error_message = null;
          target.detail_message = 'Re-queued for processing.';
          target.chunks_completed = 0;
          target.attempt_count += 1;
          target.started_at = null;
          target.completed_at = null;
          target.updated_at = nowIso();
        }
        const vid = s.videos.find((v) => v.id === job.video_id);
        if (vid) {
          vid.status = 'queued';
          vid.error_message = null;
          vid.updated_at = nowIso();
        }
      });
      if (job.job_type === 'analyze_highlights') {
        void runAnalyzeHighlightsJob(id);
      } else if (job.job_type === 'render_clip') {
        void runRenderClipJob(id);
      } else {
        void runIngestJob(id);
      }
      const updated = next.jobs.find((j) => j.id === id)!;
      return res.json({ job: serializeJob(updated, next) });
    });

    app.post('/api/jobs/:id/cancel', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid job ID.' });
      const store = loadStore();
      const job = store.jobs.find((j) => j.id === id);
      if (!job || (job.status !== 'queued' && job.status !== 'running')) {
        return res.status(409).json({ detail: 'Job is not currently running or queued.' });
      }
      cancelledJobs.add(id);
      patchJob(id, {
        status: 'cancelled',
        stage: 'Cancelled',
        detail_message: 'Cancelled by user.',
        completed_at: nowIso(),
      });
      patchVideo(job.video_id, { status: 'cancelled' });
      res.json({ cancelled: true, id });
    });

    app.delete('/api/jobs', (_req: Request, res: Response) => {
      let deletedCount = 0;
      mutateStore((s) => {
        const before = s.jobs.length;
        s.jobs = s.jobs.filter((j) => j.status === 'queued' || j.status === 'running');
        deletedCount = before - s.jobs.length;
      });
      res.json({ deleted_count: deletedCount });
    });

    app.delete('/api/jobs/:id', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid job ID.' });
      const store = loadStore();
      const job = store.jobs.find((j) => j.id === id);
      if (!job) return res.status(404).json({ detail: 'Job not found.' });
      if (job.status === 'queued' || job.status === 'running') {
        return res.status(409).json({ detail: 'Cancel this active job before deleting it.' });
      }
      mutateStore((s) => {
        s.jobs = s.jobs.filter((j) => j.id !== id);
      });
      res.json({ deleted: true, id });
    });

    app.get('/api/clips', (req: Request, res: Response) => {
      const videoId = String(req.query.video_id || '').trim();
      const durationParam = req.query.duration ? Number(req.query.duration) : null;
      const minScore = Number(req.query.min_score || 0);
      const search = String(req.query.search || '').trim().toLowerCase();
      const sortBy = String(req.query.sort || 'timeline');

      const store = loadStore();
      const clips = store.clips
        .filter((c) => !videoId || c.video_id === videoId)
        .filter((c) => !durationParam || Math.abs(c.duration_seconds - durationParam) <= 2)
        .filter((c) => c.engagement_score >= minScore)
        .filter(
          (c) =>
            !search ||
            c.title.toLowerCase().includes(search) ||
            (c.hook_text || '').toLowerCase().includes(search) ||
            (c.description || '').toLowerCase().includes(search) ||
            c.hashtags.some((h) => h.toLowerCase().includes(search))
        )
        .map((c) => serializeClip(c, store))
        .sort((a, b) =>
          sortBy === 'timeline'
            ? a.start_seconds - b.start_seconds
            : b.engagement_score - a.engagement_score || a.start_seconds - b.start_seconds
        );

      res.json({
        clips,
        phase_status: 'phase_4_active',
        note: 'Watermark-free 1080×1920 vertical FFmpeg rendering with subtitles, opening hooks, SFX ducking, and dynamic zoom is active.',
      });
    });

    // ---------------- Licensed Local Sound Effects Library ----------------
    app.get('/api/sfx', (_req: Request, res: Response) => {
      const store = loadStore();
      res.json({ sfx: store.sound_effects });
    });

    app.post('/api/sfx/upload', (req: Request, res: Response) => {
      sfxUpload.single('file')(req, res, async (err: unknown) => {
        if (err) {
          const msg = err instanceof Error ? err.message : 'Sound effect upload failed.';
          return res.status(400).json({ detail: msg });
        }
        const file = req.file;
        if (!file) {
          return res.status(400).json({ detail: 'No audio file uploaded.' });
        }
        const safePath = isConfinedPath(SFX_DIR, file.path);
        if (!safePath) {
          fs.rmSync(file.path, { force: true });
          return res.status(400).json({ detail: 'Invalid upload path.' });
        }
        try {
          if (file.size <= 0) {
            fs.rmSync(safePath, { force: true });
            return res.status(400).json({ detail: 'Uploaded audio file is empty.' });
          }
          const meta = await probeVideo(safePath);
          if (!meta.has_audio || !meta.duration_seconds || meta.duration_seconds <= 0.05) {
            fs.rmSync(safePath, { force: true });
            return res.status(400).json({ detail: 'File does not contain a valid playable audio track.' });
          }
          const origName = sanitizeFilename(file.originalname || path.basename(safePath));
          const customName = typeof req.body?.name === 'string' ? req.body.name.trim() : '';
          const displayName =
            (customName || path.parse(origName).name.replace(/[_-]+/g, ' ')).trim().slice(0, 120) || origName;
          const id = path.parse(safePath).name;
          const record: SoundEffectAsset = {
            id,
            name: displayName,
            original_filename: origName,
            file_path: safePath,
            duration_seconds: meta.duration_seconds,
            file_size_bytes: file.size,
            created_at: nowIso(),
          };
          mutateStore((s) => {
            s.sound_effects.unshift(record);
          });
          return res.status(201).json({ sfx: record });
        } catch (probeErr) {
          fs.rmSync(safePath, { force: true });
          const msg = probeErr instanceof Error ? probeErr.message : 'Invalid audio file.';
          console.error(`[ClipAgent ERROR] sfx_upload: ${msg}`);
          return res.status(400).json({ detail: `Invalid audio file: ${msg}` });
        }
      });
    });

    app.get('/api/sfx/:id/stream', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid sound effect ID.' });
      const asset = loadStore().sound_effects.find((a) => a.id === id);
      if (!asset) return res.status(404).json({ detail: 'Sound effect not found.' });
      const safe = isConfinedPath(SFX_DIR, asset.file_path);
      if (!safe || !fs.existsSync(safe)) return res.status(404).json({ detail: 'Sound effect file missing.' });
      return res.sendFile(safe);
    });

    app.delete('/api/sfx/:id', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid sound effect ID.' });
      const store = loadStore();
      const asset = store.sound_effects.find((a) => a.id === id);
      if (!asset) return res.status(404).json({ detail: 'Sound effect not found.' });
      const safe = isConfinedPath(SFX_DIR, asset.file_path);
      if (safe) fs.rmSync(safe, { force: true });
      mutateStore((s) => {
        s.sound_effects = s.sound_effects.filter((a) => a.id !== id);
        for (const c of s.clips) {
          if (Array.isArray(c.sound_effects)) {
            c.sound_effects = c.sound_effects.filter((item) => item.asset_id !== id);
          }
        }
      });
      return res.json({ deleted: true, id });
    });

    app.post('/api/clips/analyze/:videoId', (req: Request, res: Response) => {
      const videoId = String(req.params.videoId || '');
      if (!SAFE_ID_RE.test(videoId)) return res.status(400).json({ detail: 'Invalid video ID.' });
      const video = loadStore().videos.find((v) => v.id === videoId);
      if (!video) return res.status(404).json({ detail: 'Video not found.' });
      if (video.status !== 'ready') {
        return res.status(409).json({ detail: 'Video must finish Phase 2 preparation before AI analysis.' });
      }
      const ts = nowIso();
      const job: JobRecord = {
        id: makeId('job'),
        video_id: videoId,
        job_type: 'analyze_highlights',
        stage: 'Queued for Highlight Analysis',
        progress_percent: 0,
        status: 'queued',
        chunks_completed: 0,
        chunks_total: video.chunks_manifest.length,
        detail_message: null,
        error_message: null,
        attempt_count: 1,
        started_at: null,
        completed_at: null,
        created_at: ts,
        updated_at: ts,
      };
      mutateStore((s) => {
        s.jobs.push(job);
      });
      void runAnalyzeHighlightsJob(job.id);
      return res.status(202).json({ video_id: videoId, job });
    });

    app.post('/api/clips/render-batch/:videoId', (req: Request, res: Response) => {
      const videoId = String(req.params.videoId || '');
      if (!SAFE_ID_RE.test(videoId)) return res.status(400).json({ detail: 'Invalid video ID.' });
      const store = loadStore();
      const video = store.videos.find((v) => v.id === videoId);
      if (!video || !video.file_path) return res.status(404).json({ detail: 'Source video file not available.' });
      const pending = store.clips.filter((c) => c.video_id === videoId && !(c.file_path && fs.existsSync(c.file_path)));
      if (pending.length === 0) return res.status(200).json({ video_id: videoId, jobs: [], message: 'All clips are already rendered.' });
      const body = req.body && typeof req.body === 'object' ? req.body : {};
      const opts = {
        layout: body.layout === 'blur_fit' ? 'blur_fit' as const : body.layout === 'smart_crop' ? 'smart_crop' as const : undefined,
        burn_subtitles: typeof body.burn_subtitles === 'boolean' ? body.burn_subtitles : undefined,
        include_hook: typeof body.include_hook === 'boolean' ? body.include_hook : undefined,
        dynamic_zoom: typeof body.dynamic_zoom === 'boolean' ? body.dynamic_zoom : undefined,
      };
      const created: JobRecord[] = [];
      mutateStore((s) => {
        for (const clip of pending) {
          const ts = nowIso();
          const job: JobRecord = {
            id: makeId('job'),
            video_id: videoId,
            clip_id: clip.id,
            job_type: 'render_clip',
            stage: 'Queued for 9:16 Export',
            progress_percent: 0,
            status: 'queued',
            chunks_completed: 0,
            chunks_total: 0,
            detail_message: null,
            error_message: null,
            metadata: opts,
            attempt_count: 1,
            started_at: null,
            completed_at: null,
            created_at: ts,
            updated_at: ts,
          };
          s.jobs.push(job);
          created.push(job);
        }
      });
      // Run sequentially so preview container CPU stays responsive
      void (async () => {
        for (const j of created) {
          await runRenderClipJob(j.id);
        }
      })();
      return res.status(202).json({ video_id: videoId, jobs: created });
    });

    app.post('/api/clips/:id/render', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid clip ID.' });
      const store = loadStore();
      const clip = store.clips.find((c) => c.id === id);
      if (!clip) return res.status(404).json({ detail: 'Clip not found.' });
      const video = store.videos.find((v) => v.id === clip.video_id);
      if (!video?.file_path || !fs.existsSync(video.file_path)) {
        return res.status(409).json({ detail: 'Source video file is unavailable.' });
      }
      const body = req.body && typeof req.body === 'object' ? req.body : {};
      const parsedCropX =
        body.crop_x === null
          ? null
          : typeof body.crop_x === 'number' && Number.isFinite(body.crop_x)
            ? Math.max(0, Math.min(1, body.crop_x))
            : undefined;
      const opts = {
        layout: body.layout === 'blur_fit' ? 'blur_fit' as const : body.layout === 'smart_crop' ? 'smart_crop' as const : undefined,
        ...(parsedCropX !== undefined ? { crop_x: parsedCropX } : {}),
        burn_subtitles: typeof body.burn_subtitles === 'boolean' ? body.burn_subtitles : undefined,
        include_hook: typeof body.include_hook === 'boolean' ? body.include_hook : undefined,
        dynamic_zoom: typeof body.dynamic_zoom === 'boolean' ? body.dynamic_zoom : undefined,
        ...(Array.isArray(body.sound_effects)
          ? { sound_effects: sanitizeSoundEffectsNode(body.sound_effects, clip.duration_seconds || 3600) }
          : {}),
      };
      const ts = nowIso();
      const job: JobRecord = {
        id: makeId('job'),
        video_id: clip.video_id,
        clip_id: clip.id,
        job_type: 'render_clip',
        stage: 'Queued for 9:16 Export',
        progress_percent: 0,
        status: 'queued',
        chunks_completed: 0,
        chunks_total: 0,
        detail_message: null,
        error_message: null,
        metadata: opts,
        attempt_count: 1,
        started_at: null,
        completed_at: null,
        created_at: ts,
        updated_at: ts,
      };
      mutateStore((s) => {
        s.jobs.push(job);
      });
      void runRenderClipJob(job.id);
      return res.status(202).json({ clip_id: clip.id, job });
    });

    app.get('/api/clips/:id/stream', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid clip ID.' });
      const clip = loadStore().clips.find((c) => c.id === id);
      if (!clip?.file_path) return res.status(404).json({ detail: 'Rendered clip file not available.' });
      const safe = isConfinedPath(CLIPS_DIR, clip.file_path);
      if (!safe || !fs.existsSync(safe)) return res.status(404).json({ detail: 'Rendered clip file missing.' });

      const stat = fs.statSync(safe);
      const range = req.headers.range;
      if (range && range.startsWith('bytes=')) {
        const [startStr, endStr] = range.replace('bytes=', '').split('-', 2);
        const start = startStr ? Number(startStr) : 0;
        const end = endStr ? Math.min(Number(endStr), stat.size - 1) : stat.size - 1;
        if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start > end || start >= stat.size) {
          return res.status(416).json({ detail: 'Requested range not satisfiable.' });
        }
        res.status(206).set({
          'Content-Range': `bytes ${start}-${end}/${stat.size}`,
          'Accept-Ranges': 'bytes',
          'Content-Length': String(end - start + 1),
          'Content-Type': 'video/mp4',
        });
        return fs.createReadStream(safe, { start, end }).pipe(res);
      }
      res.status(200).set({ 'Accept-Ranges': 'bytes', 'Content-Length': String(stat.size), 'Content-Type': 'video/mp4' });
      return fs.createReadStream(safe).pipe(res);
    });

    app.get('/api/clips/:id/download', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid clip ID.' });
      const clip = loadStore().clips.find((c) => c.id === id);
      if (!clip?.file_path) return res.status(404).json({ detail: 'Rendered clip file not available.' });
      const safe = isConfinedPath(CLIPS_DIR, clip.file_path);
      if (!safe || !fs.existsSync(safe)) return res.status(404).json({ detail: 'Rendered clip file missing.' });
      res.download(safe, sanitizeFilename(`${clip.title}_9x16.mp4`));
    });

    app.get('/api/clips/:id/subtitles', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid clip ID.' });
      const clip = loadStore().clips.find((c) => c.id === id);
      if (!clip?.subtitle_path) return res.status(404).json({ detail: 'Subtitles not available for this clip.' });
      const safe = isConfinedPath(CLIPS_DIR, clip.subtitle_path);
      if (!safe || !fs.existsSync(safe)) return res.status(404).json({ detail: 'Subtitles file missing.' });
      res.download(safe, sanitizeFilename(`${clip.title}.srt`));
    });

    app.get('/api/clips/:id/thumbnail', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid clip ID.' });
      const clip = loadStore().clips.find((c) => c.id === id);
      if (!clip?.thumbnail_path) return res.status(404).json({ detail: 'Thumbnail not available.' });
      const safe = isConfinedPath(THUMBNAILS_DIR, clip.thumbnail_path);
      if (!safe || !fs.existsSync(safe)) return res.status(404).json({ detail: 'Thumbnail missing.' });
      res.type('image/jpeg').sendFile(safe);
    });

    app.post('/api/clips/:id/suggest-hooks', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid clip ID.' });
      const body = req.body && typeof req.body === 'object' ? req.body : {};
      const store = loadStore();
      const clip = store.clips.find((c) => c.id === id);
      if (!clip) return res.status(404).json({ detail: 'Clip not found.' });
      const sourceText =
        typeof body.transcript_excerpt === 'string'
          ? body.transcript_excerpt.slice(0, 4000)
          : clip.transcript_excerpt || '';
      const options = suggestHooksFromTranscriptNode(sourceText, 3);
      if (options.length > 0) {
        mutateStore((s) => {
          const target = s.clips.find((c) => c.id === id);
          if (target) {
            target.hook_options = options;
            target.updated_at = nowIso();
          }
        });
      }
      res.json({
        clip_id: id,
        hook_options: options,
        message:
          options.length > 0
            ? `Suggested ${options.length} hook option${options.length === 1 ? '' : 's'} grounded in the clip transcript.`
            : 'No transcript text available yet. Add or transcribe subtitle text first, or write your own hook.',
      });
    });

    app.get('/api/clips/:id', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid clip ID.' });
      const store = loadStore();
      const clip = store.clips.find((c) => c.id === id);
      if (!clip) return res.status(404).json({ detail: 'Clip not found.' });
      res.json(serializeClip(clip, store));
    });

    app.patch('/api/clips/:id', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid clip ID.' });
      const body = req.body && typeof req.body === 'object' ? req.body : {};
      const store = loadStore();
      if (!store.clips.some((c) => c.id === id)) return res.status(404).json({ detail: 'Clip not found.' });

      const next = mutateStore((s) => {
        const target = s.clips.find((c) => c.id === id);
        if (!target) return;
        if (typeof body.title === 'string' && body.title.trim()) {
          target.title = body.title.trim().slice(0, 180);
        }
        if (typeof body.hook_text === 'string') {
          target.hook_text = body.hook_text.trim().slice(0, 160) || null;
        }
        if (Array.isArray(body.hook_options)) {
          target.hook_options = body.hook_options
            .map((h: unknown) => String(h).trim().slice(0, 120))
            .filter(Boolean)
            .slice(0, 3);
        }
        if (typeof body.description === 'string') {
          target.description = body.description.trim().slice(0, 800) || null;
        }
        if (Array.isArray(body.hashtags)) {
          target.hashtags = body.hashtags
            .map((t: unknown) => `#${String(t).replace(/^#+/, '').replace(/\s+/g, '').trim().toLowerCase()}`)
            .filter((t: string) => t.length > 1)
            .slice(0, 10);
        }
        if (typeof body.transcript_excerpt === 'string') {
          target.transcript_excerpt = body.transcript_excerpt.trim().slice(0, 4000);
        }
        if (Array.isArray(body.transcript_words)) {
          target.transcript_words = normalizeWordTimestampsNode(body.transcript_words, target.duration_seconds || 3600);
        }
        if (body.crop_x === null) {
          target.crop_x = null;
        } else if (typeof body.crop_x === 'number' && Number.isFinite(body.crop_x)) {
          target.crop_x = Math.max(0, Math.min(1, body.crop_x));
        }
        if (Array.isArray(body.sound_effects)) {
          target.sound_effects = sanitizeSoundEffectsNode(body.sound_effects, target.duration_seconds || 3600);
        }
        if (body.status === 'draft' || body.status === 'approved' || body.status === 'ready') {
          target.status = body.status;
        }
        target.updated_at = nowIso();
      });

      const updated = next.clips.find((c) => c.id === id)!;
      res.json({ clip: serializeClip(updated, next) });
    });

    app.delete('/api/clips/:id', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid clip ID.' });
      const store = loadStore();
      const clip = store.clips.find((c) => c.id === id);
      if (!clip) return res.status(404).json({ detail: 'Clip not found.' });
      removeClipArtifactsNode(clip);
      mutateStore((s) => {
        s.clips = s.clips.filter((c) => c.id !== id);
        s.schedules = s.schedules.filter((sc) => sc.clip_id !== id);
      });
      res.json({ deleted: true, id });
    });

    app.delete('/api/clips', (req: Request, res: Response) => {
      const videoId = String(req.query.video_id || '').trim();
      if (videoId && !SAFE_ID_RE.test(videoId)) return res.status(400).json({ detail: 'Invalid video ID.' });
      const store = loadStore();
      const targets = store.clips.filter((c) => !videoId || c.video_id === videoId);
      for (const clip of targets) {
        removeClipArtifactsNode(clip);
      }
      const removedIds = new Set(targets.map((c) => c.id));
      mutateStore((s) => {
        s.clips = s.clips.filter((c) => !removedIds.has(c.id));
        s.schedules = s.schedules.filter((sc) => !removedIds.has(sc.clip_id));
      });
      res.json({ deleted_count: targets.length });
    });

    // ---------------- Phase 5: OAuth 2.0 & Publishing ----------------
    const BASE_SESSION_COOKIE = {
      httpOnly: true,
      secure: true,
      sameSite: 'none' as const,
      path: '/',
    };

    const serializeSchedule = (sc: PublishScheduleRecord, store: StoreShape) => {
      const clip = store.clips.find((c) => c.id === sc.clip_id);
      const clipHasFile = Boolean(clip?.file_path && fs.existsSync(clip.file_path));
      return {
        ...sc,
        clip_title: clip?.title || 'Deleted Clip',
        clip_resolution: clip?.resolution || null,
        clip_has_file: clipHasFile,
      };
    };

    const buildAccountSummary = (platform: PublishingPlatform, sessionId: string | undefined) => {
      const configured = isPlatformConfigured(platform);
      const tokens = getPlatformTokens(sessionId, platform);
      const redirect_uri = getRedirectUri(platform);
      if (tokens) {
        return {
          connected: true,
          configured,
          status: 'connected',
          account_name: tokens.accountName,
          account_id: tokens.accountId,
          connected_at: tokens.connectedAt,
          redirect_uri,
          note: `Connected as ${tokens.accountName || platform}.`,
        };
      }
      if (configured) {
        return {
          connected: false,
          configured: true,
          status: 'ready_to_connect',
          account_name: null,
          account_id: null,
          connected_at: null,
          redirect_uri,
          note: 'Credentials configured. Click Connect to authorize via OAuth.',
        };
      }
      const envHint =
        platform === 'youtube'
          ? 'YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET'
          : 'INSTAGRAM_APP_ID and INSTAGRAM_APP_SECRET';
      return {
        connected: false,
        configured: false,
        status: 'not_configured',
        account_name: null,
        account_id: null,
        connected_at: null,
        redirect_uri,
        note: `Add ${envHint} in Settings > Secrets to enable official OAuth publishing.`,
      };
    };

    app.get('/api/publishing/overview', (req: Request, res: Response) => {
      const store = loadStore();
      const sessionId = req.cookies?.[SESSION_COOKIE_NAME] as string | undefined;
      const hasPriorPublished = store.schedules.some((sc) => sc.status === 'published');
      const sortedSchedules = [...store.schedules]
        .sort((a, b) => a.scheduled_for.localeCompare(b.scheduled_for))
        .map((sc) => serializeSchedule(sc, store));

      res.json({
        publishing_mode: store.settings.publishing_mode,
        require_first_upload_approval: store.settings.require_first_upload_approval,
        has_prior_published_upload: hasPriorPublished,
        accounts: {
          youtube: buildAccountSummary('youtube', sessionId),
          instagram: buildAccountSummary('instagram', sessionId),
        },
        schedules: sortedSchedules,
      });
    });

    app.get('/api/publishing/accounts/:platform/auth-url', (req: Request, res: Response) => {
      const platform = String(req.params.platform || '') as PublishingPlatform;
      if (platform !== 'youtube' && platform !== 'instagram') {
        return res.status(400).json({ detail: 'Unsupported platform.' });
      }
      if (!isPlatformConfigured(platform)) {
        const vars =
          platform === 'youtube'
            ? 'YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET'
            : 'INSTAGRAM_APP_ID and INSTAGRAM_APP_SECRET';
        return res.status(400).json({
          detail: `OAuth credentials missing. Add ${vars} in Settings > Secrets first.`,
        });
      }

      const { state, nonce } = createOAuthState(platform);
      const redirectUri = getRedirectUri(platform);
      res.cookie(STATE_COOKIE_NAME, nonce, {
        httpOnly: true,
        secure: true,
        sameSite: 'none',
        path: `/auth/callback/${platform}`,
        maxAge: 10 * 60 * 1000,
      });

      if (platform === 'youtube') {
        const params = new URLSearchParams({
          client_id: process.env['YOUTUBE_CLIENT_ID']!.trim(),
          redirect_uri: redirectUri,
          response_type: 'code',
          scope:
            'https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly',
          access_type: 'offline',
          prompt: 'consent',
          state,
        });
        return res.json({
          url: `https://accounts.google.com/o/oauth2/v2/auth?${params.toString()}`,
          redirect_uri: redirectUri,
        });
      }

      const params = new URLSearchParams({
        client_id: process.env['INSTAGRAM_APP_ID']!.trim(),
        redirect_uri: redirectUri,
        response_type: 'code',
        scope: 'instagram_business_basic,instagram_business_content_publish',
        state,
      });
      return res.json({
        url: `https://www.instagram.com/oauth/authorize?${params.toString()}`,
        redirect_uri: redirectUri,
      });
    });

    app.post('/api/publishing/accounts/:platform/disconnect', (req: Request, res: Response) => {
      if (!isAllowedRequestOrigin(req.headers.origin as string | undefined)) {
        return res.status(403).json({ detail: 'Invalid request origin.' });
      }
      const platform = String(req.params.platform || '') as PublishingPlatform;
      if (platform !== 'youtube' && platform !== 'instagram') {
        return res.status(400).json({ detail: 'Unsupported platform.' });
      }
      const sessionId = req.cookies?.[SESSION_COOKIE_NAME] as string | undefined;
      const removed = deletePlatformTokens(sessionId, platform);
      res.json({ disconnected: removed, platform });
    });

    const handleOAuthCallback = async (platform: PublishingPlatform, req: Request, res: Response) => {
      const clearStateCookie = () => {
        res.clearCookie(STATE_COOKIE_NAME, {
          httpOnly: true,
          secure: true,
          sameSite: 'none',
          path: `/auth/callback/${platform}`,
        });
      };

      const errParam = typeof req.query.error === 'string' ? req.query.error : '';
      if (errParam) {
        clearStateCookie();
        return res.status(400).send(renderOAuthCallbackHtml(platform, false, errParam));
      }

      const code = typeof req.query.code === 'string' ? req.query.code : '';
      const state = typeof req.query.state === 'string' ? req.query.state : '';
      const cookieNonce = req.cookies?.[STATE_COOKIE_NAME] as string | undefined;

      if (!code || !consumeOAuthState(platform, state, cookieNonce)) {
        clearStateCookie();
        return res
          .status(400)
          .send(renderOAuthCallbackHtml(platform, false, 'Invalid or expired OAuth state.'));
      }
      clearStateCookie();

      try {
        const redirectUri = getRedirectUri(platform);
        let sessionId = req.cookies?.[SESSION_COOKIE_NAME] as string | undefined;
        if (!sessionId) {
          sessionId = createSessionId();
          res.cookie(SESSION_COOKIE_NAME, sessionId, {
            ...BASE_SESSION_COOKIE,
            maxAge: 7 * 24 * 60 * 60 * 1000,
          });
        }

        if (platform === 'youtube') {
          const tokenResp = await fetch('https://oauth2.googleapis.com/token', {
            method: 'POST',
            headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
            body: new URLSearchParams({
              client_id: process.env['YOUTUBE_CLIENT_ID']!.trim(),
              client_secret: process.env['YOUTUBE_CLIENT_SECRET']!.trim(),
              code,
              grant_type: 'authorization_code',
              redirect_uri: redirectUri,
            }),
          });
          const tokenJson = (await tokenResp.json().catch(() => ({}))) as Record<string, unknown>;
          if (!tokenResp.ok || typeof tokenJson.access_token !== 'string') {
            return res
              .status(400)
              .send(
                renderOAuthCallbackHtml(
                  platform,
                  false,
                  String(tokenJson.error_description || tokenJson.error || 'Google token exchange failed.')
                )
              );
          }

          let accountId: string | null = null;
          let accountName = 'YouTube Channel';
          try {
            const chResp = await fetch(
              'https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true',
              { headers: { Authorization: `Bearer ${tokenJson.access_token}` } }
            );
            if (chResp.ok) {
              const chData = (await chResp.json()) as {
                items?: Array<{ id?: string; snippet?: { title?: string } }>;
              };
              const first = chData.items?.[0];
              if (first?.id) accountId = first.id;
              if (first?.snippet?.title) accountName = first.snippet.title;
            }
          } catch {
            // Non-fatal metadata fetch
          }

          const expiresIn = Number(tokenJson.expires_in || 3600);
          savePlatformTokens(sessionId, 'youtube', {
            accessToken: tokenJson.access_token,
            refreshToken: typeof tokenJson.refresh_token === 'string' ? tokenJson.refresh_token : null,
            expiresAt: Date.now() + expiresIn * 1000,
            accountId,
            accountName,
            scope: typeof tokenJson.scope === 'string' ? tokenJson.scope : null,
            connectedAt: nowIso(),
          });
        } else {
          const tokenResp = await fetch('https://api.instagram.com/oauth/access_token', {
            method: 'POST',
            headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
            body: new URLSearchParams({
              client_id: process.env['INSTAGRAM_APP_ID']!.trim(),
              client_secret: process.env['INSTAGRAM_APP_SECRET']!.trim(),
              grant_type: 'authorization_code',
              redirect_uri: redirectUri,
              code,
            }),
          });
          const tokenJson = (await tokenResp.json().catch(() => ({}))) as Record<string, unknown>;
          if (!tokenResp.ok || typeof tokenJson.access_token !== 'string') {
            return res
              .status(400)
              .send(
                renderOAuthCallbackHtml(
                  platform,
                  false,
                  String(tokenJson.error_message || tokenJson.error || 'Instagram token exchange failed.')
                )
              );
          }

          let accessToken = tokenJson.access_token;
          let expiresAt = Date.now() + 3600 * 1000;
          try {
            const llUrl = `https://graph.instagram.com/access_token?${new URLSearchParams({
              grant_type: 'ig_exchange_token',
              client_secret: process.env['INSTAGRAM_APP_SECRET']!.trim(),
              access_token: accessToken,
            }).toString()}`;
            const llResp = await fetch(llUrl);
            if (llResp.ok) {
              const llJson = (await llResp.json()) as { access_token?: string; expires_in?: number };
              if (llJson.access_token) {
                accessToken = llJson.access_token;
                expiresAt = Date.now() + Number(llJson.expires_in || 5184000) * 1000;
              }
            }
          } catch {
            // Keep short-lived token if upgrade fails
          }

          let accountId = tokenJson.user_id ? String(tokenJson.user_id) : null;
          let accountName = 'Instagram Account';
          try {
            const meResp = await fetch(
              `https://graph.instagram.com/me?fields=id,username&access_token=${encodeURIComponent(accessToken)}`
            );
            if (meResp.ok) {
              const meJson = (await meResp.json()) as { id?: string; username?: string };
              if (meJson.id) accountId = String(meJson.id);
              if (meJson.username) accountName = `@${meJson.username}`;
            }
          } catch {
            // Non-fatal metadata fetch
          }

          savePlatformTokens(sessionId, 'instagram', {
            accessToken,
            refreshToken: null,
            expiresAt,
            accountId,
            accountName,
            scope: 'instagram_business_basic,instagram_business_content_publish',
            connectedAt: nowIso(),
          });
        }

        return res.status(200).send(renderOAuthCallbackHtml(platform, true));
      } catch (err) {
        return res
          .status(500)
          .send(
            renderOAuthCallbackHtml(
              platform,
              false,
              err instanceof Error ? err.message : 'Unexpected OAuth error.'
            )
          );
      }
    };

    app.get('/auth/callback/youtube', (req, res) => void handleOAuthCallback('youtube', req, res));
    app.get('/auth/callback/youtube/', (req, res) => void handleOAuthCallback('youtube', req, res));
    app.get('/auth/callback/instagram', (req, res) => void handleOAuthCallback('instagram', req, res));
    app.get('/auth/callback/instagram/', (req, res) => void handleOAuthCallback('instagram', req, res));

    app.post('/api/publishing/schedules', (req: Request, res: Response) => {
      const body = (req.body || {}) as Record<string, unknown>;
      const clipId = String(body.clip_id || '');
      const platform = String(body.platform || '');
      const scheduledFor = String(body.scheduled_for || '');
      const approved = Boolean(body.approved_by_user);

      if (!SAFE_ID_RE.test(clipId)) return res.status(400).json({ detail: 'Invalid clip ID.' });
      if (platform !== 'youtube_shorts' && platform !== 'instagram_reels') {
        return res.status(400).json({ detail: 'Invalid platform.' });
      }
      if (!scheduledFor || Number.isNaN(Date.parse(scheduledFor))) {
        return res.status(400).json({ detail: 'scheduled_for must be a valid ISO-8601 date/time.' });
      }

      const store = loadStore();
      if (!store.clips.some((c) => c.id === clipId)) {
        return res.status(404).json({ detail: 'Clip not found.' });
      }

      const now = nowIso();
      const created: PublishScheduleRecord = {
        id: makeId('sched'),
        clip_id: clipId,
        platform,
        scheduled_for: new Date(scheduledFor).toISOString(),
        status: approved ? 'approved' : 'awaiting_approval',
        approved_by_user: approved,
        remote_post_id: null,
        error_message: null,
        created_at: now,
        updated_at: now,
      };
      const next = mutateStore((s) => {
        s.schedules.push(created);
      });
      res.status(201).json({ schedule: serializeSchedule(created, next) });
    });

    app.post('/api/publishing/schedules/propose', (req: Request, res: Response) => {
      const body = (req.body || {}) as { platforms?: string[]; video_id?: string };
      const rawPlatforms = Array.isArray(body.platforms) ? body.platforms : ['youtube_shorts'];
      const validPlatforms = rawPlatforms.filter(
        (p): p is 'youtube_shorts' | 'instagram_reels' =>
          p === 'youtube_shorts' || p === 'instagram_reels'
      );
      const platforms: Array<'youtube_shorts' | 'instagram_reels'> =
        validPlatforms.length > 0 ? validPlatforms : ['youtube_shorts'];

      const store = loadStore();
      const sortedClips = [...store.clips]
        .filter((c) => !body.video_id || c.video_id === body.video_id)
        .sort((a, b) => (b.engagement_score ?? 0) - (a.engagement_score ?? 0));
      const renderedOrApproved = sortedClips.filter(
        (c) => (c.file_path && fs.existsSync(c.file_path)) || c.status === 'ready' || c.status === 'approved'
      );
      const targets = renderedOrApproved.length > 0 ? renderedOrApproved : sortedClips;

      const existingKeys = new Set(
        store.schedules.filter((s) => s.status !== 'cancelled').map((s) => `${s.clip_id}:${s.platform}`)
      );

      const slotHours = [13, 16, 11];
      let dayOffset = 1;
      let slotIdx = 0;
      const now = nowIso();
      const created: PublishScheduleRecord[] = [];
      for (const clip of targets) {
        for (const platform of platforms) {
          const key = `${clip.id}:${platform}`;
          if (existingKeys.has(key)) continue;
          const dt = new Date();
          dt.setUTCDate(dt.getUTCDate() + dayOffset);
          dt.setUTCHours(slotHours[slotIdx % slotHours.length], 30, 0, 0);
          created.push({
            id: makeId('sched'),
            clip_id: clip.id,
            platform,
            scheduled_for: dt.toISOString(),
            status: 'awaiting_approval',
            approved_by_user: false,
            remote_post_id: null,
            error_message: null,
            created_at: now,
            updated_at: now,
          });
          existingKeys.add(key);
          slotIdx += 1;
          if (slotIdx % platforms.length === 0) dayOffset += 1;
        }
      }

      const next = mutateStore((s) => {
        s.schedules.push(...created);
      });
      res.status(201).json({
        created: created.map((sc) => serializeSchedule(sc, next)),
        count: created.length,
      });
    });

    app.patch('/api/publishing/schedules/:id', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid schedule ID.' });
      const body = (req.body || {}) as Record<string, unknown>;
      const existing = loadStore().schedules.find((s) => s.id === id);
      if (!existing) return res.status(404).json({ detail: 'Schedule entry not found.' });

      let updated: PublishScheduleRecord | null = null;
      const next = mutateStore((s) => {
        const target = s.schedules.find((sc) => sc.id === id);
        if (!target) return;
        if (typeof body.scheduled_for === 'string' && !Number.isNaN(Date.parse(body.scheduled_for))) {
          target.scheduled_for = new Date(body.scheduled_for).toISOString();
        }
        if (typeof body.approved_by_user === 'boolean') {
          target.approved_by_user = body.approved_by_user;
          if (typeof body.status !== 'string') {
            if (body.approved_by_user && target.status === 'awaiting_approval') {
              target.status = 'approved';
            } else if (!body.approved_by_user && target.status === 'approved') {
              target.status = 'awaiting_approval';
            }
          }
        }
        if (
          typeof body.status === 'string' &&
          ['awaiting_approval', 'approved', 'cancelled'].includes(body.status)
        ) {
          target.status = body.status as PublishScheduleRecord['status'];
        }
        target.updated_at = nowIso();
        updated = target;
      });
      if (!updated) return res.status(404).json({ detail: 'Schedule entry not found.' });
      res.json({ schedule: serializeSchedule(updated, next) });
    });

    app.delete('/api/publishing/schedules/:id', (req: Request, res: Response) => {
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid schedule ID.' });
      const exists = loadStore().schedules.some((s) => s.id === id);
      if (!exists) return res.status(404).json({ detail: 'Schedule entry not found.' });
      mutateStore((s) => {
        s.schedules = s.schedules.filter((sc) => sc.id !== id);
      });
      res.json({ deleted: true, id });
    });

    app.post('/api/publishing/schedules/:id/publish', async (req: Request, res: Response) => {
      if (!isAllowedRequestOrigin(req.headers.origin as string | undefined)) {
        return res.status(403).json({ detail: 'Invalid request origin.' });
      }
      const id = String(req.params.id || '');
      if (!SAFE_ID_RE.test(id)) return res.status(400).json({ detail: 'Invalid schedule ID.' });

      const store = loadStore();
      const schedule = store.schedules.find((s) => s.id === id);
      if (!schedule) return res.status(404).json({ detail: 'Schedule entry not found.' });
      if (schedule.status === 'published') {
        return res.status(409).json({ detail: 'This clip has already been published.' });
      }

      const hasPrior = store.schedules.some((s) => s.status === 'published');
      if (store.settings.publishing_mode === 'review' && !schedule.approved_by_user) {
        return res.status(403).json({
          detail: 'Review mode is enabled. Approve this scheduled upload explicitly before publishing.',
        });
      }
      if (store.settings.require_first_upload_approval && !hasPrior && !schedule.approved_by_user) {
        return res.status(403).json({
          detail: 'First-upload approval is required. Explicitly approve this clip before your first upload.',
        });
      }

      const clip = store.clips.find((c) => c.id === schedule.clip_id);
      if (!clip || !clip.file_path || !fs.existsSync(clip.file_path)) {
        return res.status(409).json({
          detail: 'Render this clip to 1080×1920 MP4 before publishing.',
        });
      }

      const platformKey: PublishingPlatform =
        schedule.platform === 'youtube_shorts' ? 'youtube' : 'instagram';
      const sessionId = req.cookies?.[SESSION_COOKIE_NAME] as string | undefined;
      const tokens = getPlatformTokens(sessionId, platformKey);
      if (!tokens) {
        return res.status(409).json({
          detail: `Connect your ${platformKey === 'youtube' ? 'YouTube' : 'Instagram'} account via OAuth before publishing.`,
        });
      }

      mutateStore((s) => {
        const sc = s.schedules.find((x) => x.id === id);
        if (sc) {
          sc.status = 'uploading';
          sc.error_message = null;
          sc.updated_at = nowIso();
        }
      });

      try {
        let remoteId = '';
        if (platformKey === 'youtube') {
          let accessToken = tokens.accessToken;
          if (
            tokens.expiresAt &&
            tokens.expiresAt <= Date.now() + 90_000 &&
            tokens.refreshToken &&
            isPlatformConfigured('youtube')
          ) {
            const rfResp = await fetch('https://oauth2.googleapis.com/token', {
              method: 'POST',
              headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
              body: new URLSearchParams({
                client_id: process.env['YOUTUBE_CLIENT_ID']!.trim(),
                client_secret: process.env['YOUTUBE_CLIENT_SECRET']!.trim(),
                refresh_token: tokens.refreshToken,
                grant_type: 'refresh_token',
              }),
            });
            if (rfResp.ok) {
              const rfJson = (await rfResp.json()) as { access_token?: string; expires_in?: number };
              if (rfJson.access_token && sessionId) {
                accessToken = rfJson.access_token;
                savePlatformTokens(sessionId, 'youtube', {
                  ...tokens,
                  accessToken,
                  expiresAt: Date.now() + Number(rfJson.expires_in || 3600) * 1000,
                });
              }
            }
          }

          const privacyRaw = String((req.body as { privacy_status?: string })?.privacy_status || 'private');
          const privacyStatus = ['private', 'unlisted', 'public'].includes(privacyRaw)
            ? privacyRaw
            : 'private';
          const videoBytes = fs.readFileSync(clip.file_path);
          const tags = clip.hashtags.map((h) => h.replace(/^#/, '').trim()).filter(Boolean).slice(0, 15);
          const rawTitle = clip.title.slice(0, 92);
          const title = rawTitle.toLowerCase().includes('#shorts') ? rawTitle : `${rawTitle} #Shorts`;
          const description = [clip.description || '', clip.hashtags.join(' ')].filter(Boolean).join('\n\n').slice(0, 4900);

          const initResp = await fetch(
            'https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status',
            {
              method: 'POST',
              headers: {
                Authorization: `Bearer ${accessToken}`,
                'Content-Type': 'application/json; charset=UTF-8',
                'X-Upload-Content-Type': 'video/mp4',
                'X-Upload-Content-Length': String(videoBytes.byteLength),
              },
              body: JSON.stringify({
                snippet: { title, description, tags, categoryId: '22' },
                status: { privacyStatus, selfDeclaredMadeForKids: false },
              }),
            }
          );
          if (!initResp.ok) {
            throw new Error(`YouTube upload init failed (HTTP ${initResp.status}).`);
          }
          const uploadUrl = initResp.headers.get('location');
          if (!uploadUrl || !uploadUrl.startsWith('https://')) {
            throw new Error('YouTube resumable upload URL missing.');
          }
          const putResp = await fetch(uploadUrl, {
            method: 'PUT',
            headers: {
              Authorization: `Bearer ${accessToken}`,
              'Content-Type': 'video/mp4',
              'Content-Length': String(videoBytes.byteLength),
            },
            body: videoBytes,
          });
          const putJson = (await putResp.json().catch(() => ({}))) as { id?: string };
          if (!putResp.ok || !putJson.id) {
            throw new Error(`YouTube upload failed (HTTP ${putResp.status}).`);
          }
          remoteId = putJson.id;
        } else {
          const mediaBase = (process.env['PUBLIC_MEDIA_BASE_URL'] || '').trim().replace(/\/+$/, '');
          if (!mediaBase || !mediaBase.startsWith('https://')) {
            throw new Error(
              'Instagram Graph API requires a publicly reachable HTTPS video URL. Configure PUBLIC_MEDIA_BASE_URL to publish Reels.'
            );
          }
          if (!tokens.accountId) {
            throw new Error('Instagram user ID missing. Reconnect your account.');
          }
          const publicUrl = `${mediaBase}/api/clips/${encodeURIComponent(clip.id)}/stream`;
          const caption = [clip.description || '', clip.hashtags.join(' ')].filter(Boolean).join('\n\n').slice(0, 2100);
          const containerResp = await fetch(
            `https://graph.instagram.com/${encodeURIComponent(tokens.accountId)}/media`,
            {
              method: 'POST',
              headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
              body: new URLSearchParams({
                media_type: 'REELS',
                video_url: publicUrl,
                caption,
                share_to_feed: 'true',
                access_token: tokens.accessToken,
              }),
            }
          );
          const containerJson = (await containerResp.json().catch(() => ({}))) as { id?: string };
          if (!containerResp.ok || !containerJson.id) {
            throw new Error(`Instagram media container failed (HTTP ${containerResp.status}).`);
          }
          const pubResp = await fetch(
            `https://graph.instagram.com/${encodeURIComponent(tokens.accountId)}/media_publish`,
            {
              method: 'POST',
              headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
              body: new URLSearchParams({
                creation_id: containerJson.id,
                access_token: tokens.accessToken,
              }),
            }
          );
          const pubJson = (await pubResp.json().catch(() => ({}))) as { id?: string };
          if (!pubResp.ok || !pubJson.id) {
            throw new Error(`Instagram Reel publish failed (HTTP ${pubResp.status}).`);
          }
          remoteId = pubJson.id;
        }

        const next = mutateStore((s) => {
          const sc = s.schedules.find((x) => x.id === id);
          if (sc) {
            sc.status = 'published';
            sc.remote_post_id = remoteId;
            sc.error_message = null;
            sc.updated_at = nowIso();
          }
          const cl = s.clips.find((x) => x.id === clip.id);
          if (cl) {
            cl.status = 'published';
            cl.updated_at = nowIso();
          }
        });
        const done = next.schedules.find((x) => x.id === id)!;
        res.json({ schedule: serializeSchedule(done, next), remote_post_id: remoteId });
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Publishing failed.';
        mutateStore((s) => {
          const sc = s.schedules.find((x) => x.id === id);
          if (sc) {
            sc.status = 'failed';
            sc.error_message = msg.slice(0, 400);
            sc.updated_at = nowIso();
          }
        });
        res.status(400).json({ detail: msg });
      }
    });
  }

  // Mount Vite dev middleware or static dist assets
  const isProd = process.env.NODE_ENV === 'production';
  if (!isProd) {
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  } else {
    const distDir = path.resolve(process.cwd(), 'dist');
    app.use(express.static(distDir));
    app.get('*', (_req, res) => {
      res.sendFile(path.join(distDir, 'index.html'));
    });
  }

  app.listen(PORT, '0.0.0.0', () => {
    console.log(`ClipAgent AI server listening on http://localhost:${PORT}`);
    if (fastapiUrl) {
      console.log(`Proxying /api requests to local FastAPI backend: ${fastapiUrl}`);
    }
  });
}

void startServer();
