export type NavSection = 'library' | 'jobs' | 'clips' | 'publishing' | 'settings';

export type VideoStatus = 'queued' | 'processing' | 'ready' | 'failed' | 'cancelled';
export type JobStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
export type ClipDuration = 15 | 30 | 45 | 60;

export interface ChunkRecord {
  index: number;
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
  audio_ready: boolean;
  audio_path: string | null;
  size_bytes?: number;
  status: string;
  error?: string;
}

export interface VideoItem {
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
  has_thumbnail: boolean;
  has_file: boolean;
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
  status: VideoStatus;
  error_message: string | null;
  target_clip_duration: number;
  created_at: string;
  updated_at: string;
}

export interface JobItem {
  id: string;
  video_id: string;
  clip_id?: string | null;
  video_title?: string;
  video_source_type?: 'youtube' | 'local';
  video_duration_seconds?: number | null;
  job_type: 'ingest_youtube' | 'ingest_local' | 'analyze_highlights' | 'render_clip' | 'publish_clip';
  stage: string;
  progress_percent: number;
  metadata?: Record<string, unknown>;
  status: JobStatus;
  chunks_completed: number;
  chunks_total: number;
  detail_message: string | null;
  error_message: string | null;
  attempt_count: number;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface YouTubeInspectResult {
  youtube_id: string;
  canonical_url: string;
  title: string;
  channel_name: string;
  description: string;
  duration_seconds: number | null;
  thumbnail_url: string | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  is_live: boolean;
  estimated_filesize_bytes: number | null;
  yt_dlp_ready?: boolean;
  chunk_plan: {
    chunk_minutes: number;
    estimated_chunks: number | null;
  };
}

export type ContentStyle = 'talking_head' | 'gaming' | 'livestream' | 'balanced';
export type WhisperLanguage = 'hinglish' | 'en' | 'hi' | 'auto';
export type WhisperComputeType = 'int8_float16' | 'float16' | 'int8';
export type RenderLayout = 'smart_crop' | 'blur_fit';

export interface SoundEffectAsset {
  id: string;
  name: string;
  original_filename: string;
  file_path: string;
  duration_seconds: number | null;
  file_size_bytes: number;
  created_at: string;
}

export interface ClipSoundEffect {
  asset_id: string;
  name?: string;
  start_seconds: number;
  volume: number;
}

export interface ClipRenderOptions {
  layout?: RenderLayout;
  crop_x?: number | null;
  burn_subtitles?: boolean;
  include_hook?: boolean;
  dynamic_zoom?: boolean;
  sound_effects?: ClipSoundEffect[];
}

export interface AppSettings {
  chunk_minutes: number;
  hardware_mode: 'auto' | 'cpu' | 'nvidia_cuda';
  default_clip_duration: ClipDuration;
  max_clips_per_video: number;
  content_style: ContentStyle;
  ollama_base_url: string;
  ollama_model: string;
  whisper_model: 'tiny' | 'base' | 'small' | 'medium' | 'large-v3';
  whisper_compute_type: WhisperComputeType;
  whisper_language: WhisperLanguage;
  render_layout: RenderLayout;
  publishing_mode: 'review' | 'automatic';
  require_first_upload_approval: boolean;
  auto_subtitles: boolean;
  auto_zoom_effects: boolean;
  ffmpeg_threads: number;
}

export interface ToolStatus {
  available: boolean;
  version: string | null;
}

export interface SystemCapabilities {
  runtime: string;
  platform: string;
  python_version: string;
  cpu_cores: number;
  memory_gb: number | null;
  gpu: {
    available: boolean;
    name: string | null;
    vram_mb: number | null;
    driver: string | null;
  };
  nvenc_available: boolean;
  disk: {
    total_bytes: number;
    used_bytes: number;
    free_bytes: number;
  };
  tools: {
    ffmpeg: ToolStatus;
    ffprobe: ToolStatus;
    yt_dlp: ToolStatus;
    faster_whisper: ToolStatus;
    ollama: {
      reachable: boolean;
      url: string;
      models: string[];
    };
  };
  recommended_mode: 'cpu' | 'nvidia_cuda';
  phases: Record<string, string>;
}

export interface StorageBreakdown {
  categories: {
    uploads: { bytes: number; files: number };
    downloads: { bytes: number; files: number };
    chunks: { bytes: number; files: number };
    clips: { bytes: number; files: number };
    thumbnails: { bytes: number; files: number };
  };
  total_app_bytes: number;
  reclaimable_bytes: number;
  disk: {
    total_bytes: number;
    used_bytes: number;
    free_bytes: number;
  };
}

export interface ClipScoreBreakdown {
  hook_strength?: number;
  payoff_clarity?: number;
  reaction_energy?: number;
  visual_dynamics?: number;
  signal_base?: number;
  llm_score?: number | null;
}

export interface TranscriptWord {
  word: string;
  start: number;
  end: number;
}

export interface QualityCheck {
  key: string;
  label: string;
  status: 'pass' | 'warn' | 'fail';
  detail: string;
}

export interface QualityReport {
  checks: QualityCheck[];
  passed: boolean;
  needs_manual_review: boolean;
  flagged_checks: string[];
  sync_delta_seconds: number | null;
  border_px_detected: number;
  summary: string;
}

export interface ClipItem {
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
  engagement_score: number | null;
  reason?: string | null;
  score_breakdown?: ClipScoreBreakdown;
  transcript_excerpt?: string;
  transcript_words?: TranscriptWord[];
  analysis_engine?: string | null;
  content_style?: string | null;
  language_mode?: string | null;
  file_path?: string | null;
  thumbnail_path?: string | null;
  subtitle_path?: string | null;
  render_layout?: RenderLayout | null;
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
  status: string;
  created_at: string;
  updated_at?: string;
}

export interface PublishingPlatformAccount {
  connected: boolean;
  configured?: boolean;
  status: string;
  account_name?: string | null;
  account_id?: string | null;
  connected_at?: string | null;
  redirect_uri?: string;
  note: string;
}

export interface PublishScheduleItem {
  id: string;
  clip_id: string;
  clip_title?: string;
  clip_resolution?: string | null;
  clip_has_file?: boolean;
  platform: 'youtube_shorts' | 'instagram_reels';
  scheduled_for: string;
  status: 'awaiting_approval' | 'approved' | 'uploading' | 'published' | 'failed' | 'cancelled';
  approved_by_user: boolean;
  remote_post_id?: string | null;
  error_message?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface PublishingOverview {
  publishing_mode: 'review' | 'automatic';
  require_first_upload_approval: boolean;
  has_prior_published_upload?: boolean;
  accounts: {
    youtube: PublishingPlatformAccount;
    instagram: PublishingPlatformAccount;
  };
  schedules: PublishScheduleItem[];
}
