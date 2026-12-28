import { useRef, useState, type ChangeEvent, type DragEvent, type FormEvent } from 'react';
import { AlertCircle, CheckCircle2, FileVideo, Link2, Loader2, Upload } from 'lucide-react';
import { api } from '../api/client';
import type { ClipDuration, JobItem, VideoItem, YouTubeInspectResult } from '../types/clipagent';
import { formatBytes, formatDuration, safeExternalUrl } from '../utils/format';

interface IngestPanelProps {
  defaultDuration: ClipDuration;
  defaultChunkMinutes: number;
  ytDlpAvailable: boolean;
  onIngested: (video: VideoItem, job: JobItem) => void;
  onOpenSettings: () => void;
}

const DURATION_OPTIONS: ClipDuration[] = [15, 30, 45, 60];
const ACCEPTED_EXT = '.mp4,.mov,.mkv,.webm,.avi,.m4v';

export function IngestPanel({
  defaultDuration,
  defaultChunkMinutes,
  ytDlpAvailable,
  onIngested,
  onOpenSettings,
}: IngestPanelProps) {
  const [mode, setMode] = useState<'youtube' | 'upload'>('youtube');
  const [url, setUrl] = useState('');
  const [targetDuration, setTargetDuration] = useState<ClipDuration>(defaultDuration);
  const [chunkMinutes, setChunkMinutes] = useState<number>(defaultChunkMinutes);

  const [inspecting, setInspecting] = useState(false);
  const [inspected, setInspected] = useState<YouTubeInspectResult | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [customTitle, setCustomTitle] = useState('');
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const handleInspect = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setInspected(null);
    if (!url.trim()) {
      setError('Paste a YouTube video URL before inspecting.');
      return;
    }
    setInspecting(true);
    try {
      const meta = await api.inspectYouTube(url.trim());
      setInspected(meta);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to inspect that YouTube URL.');
    } finally {
      setInspecting(false);
    }
  };

  const handleRetrieveYouTube = async () => {
    setError(null);
    setNotice(null);
    if (!url.trim()) {
      setError('Paste a YouTube video URL first.');
      return;
    }
    setSubmitting(true);
    try {
      const result = await api.ingestYouTube({
        url: inspected?.canonical_url || url.trim(),
        target_clip_duration: targetDuration,
        chunk_minutes: chunkMinutes,
        title: inspected?.title,
        channel_name: inspected?.channel_name,
        duration_seconds: inspected?.duration_seconds ?? null,
      });
      setNotice(`Queued "${result.video.title}" for retrieval and chunking.`);
      setUrl('');
      setInspected(null);
      onIngested(result.video, result.job);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to queue YouTube video.');
    } finally {
      setSubmitting(false);
    }
  };

  const pickFile = (file: File | undefined) => {
    if (!file) return;
    setError(null);
    setNotice(null);
    setSelectedFile(file);
    if (!customTitle.trim()) {
      setCustomTitle(file.name.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim());
    }
  };

  const handleFileChange = (e: ChangeEvent<HTMLInputElement>) => {
    pickFile(e.target.files?.[0]);
  };

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragging(false);
    pickFile(e.dataTransfer.files?.[0]);
  };

  const handleUpload = async () => {
    if (!selectedFile) {
      setError('Select a video file first.');
      return;
    }
    setError(null);
    setNotice(null);
    setSubmitting(true);
    setUploadProgress(0);
    try {
      const result = await api.uploadLocalVideo(
        selectedFile,
        {
          title: customTitle.trim() || undefined,
          target_clip_duration: targetDuration,
          chunk_minutes: chunkMinutes,
        },
        (pct) => setUploadProgress(pct)
      );
      setNotice(`Uploaded "${result.video.title}". FFprobe inspection and audio chunking started.`);
      setSelectedFile(null);
      setCustomTitle('');
      setUploadProgress(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      onIngested(result.video, result.job);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Upload failed.');
      setUploadProgress(null);
    } finally {
      setSubmitting(false);
    }
  };

  const safeThumb = safeExternalUrl(inspected?.thumbnail_url);

  return (
    <section
      aria-label="Add source video"
      className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 sm:p-6"
    >
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between pb-5 border-b border-slate-200 dark:border-[#232732]">
        <div>
          <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">
            Add Source Video
          </h2>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
            Ingest authorized YouTube URLs or local recordings up to 4+ hours in {chunkMinutes}-minute memory-safe chunks.
          </p>
        </div>

        <div
          role="tablist"
          aria-label="Video source type"
          className="inline-flex items-center gap-1 p-1 rounded-lg bg-slate-100 dark:bg-[#0F1115] border border-slate-200 dark:border-[#232732] self-start sm:self-auto"
        >
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'youtube'}
            onClick={() => {
              setMode('youtube');
              setError(null);
              setNotice(null);
            }}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-md transition-colors whitespace-nowrap shrink-0 ${
              mode === 'youtube'
                ? 'bg-white dark:bg-[#1F242E] text-slate-900 dark:text-slate-100 shadow-sm'
                : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
            }`}
          >
            <Link2 className="h-3.5 w-3.5" aria-hidden="true" />
            YouTube URL
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'upload'}
            onClick={() => {
              setMode('upload');
              setError(null);
              setNotice(null);
            }}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-md transition-colors whitespace-nowrap shrink-0 ${
              mode === 'upload'
                ? 'bg-white dark:bg-[#1F242E] text-slate-900 dark:text-slate-100 shadow-sm'
                : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
            }`}
          >
            <Upload className="h-3.5 w-3.5" aria-hidden="true" />
            Local Upload
          </button>
        </div>
      </div>

      {/* Shared target duration & chunk controls */}
      <div className="mt-5 flex flex-wrap items-center gap-x-6 gap-y-3 text-sm">
        <div className="flex items-center gap-2.5">
          <span className="text-xs font-medium text-slate-600 dark:text-slate-400 whitespace-nowrap">
            Target clip length
          </span>
          <div className="inline-flex items-center gap-1 p-0.5 rounded-lg bg-slate-100 dark:bg-[#0F1115] border border-slate-200 dark:border-[#232732]">
            {DURATION_OPTIONS.map((dur) => (
              <button
                key={dur}
                type="button"
                onClick={() => setTargetDuration(dur)}
                className={`px-2.5 py-1 text-xs font-mono tabular-nums font-medium rounded-md transition-colors whitespace-nowrap shrink-0 ${
                  targetDuration === dur
                    ? 'bg-blue-600 text-white'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100'
                }`}
              >
                {dur}s
              </button>
            ))}
          </div>
        </div>

        <label className="flex items-center gap-2.5">
          <span className="text-xs font-medium text-slate-600 dark:text-slate-400 whitespace-nowrap">
            Chunk window
          </span>
          <select
            value={chunkMinutes}
            onChange={(e) => setChunkMinutes(Number(e.target.value))}
            className="rounded-lg border border-slate-200 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-2.5 py-1 text-xs font-mono tabular-nums text-slate-900 dark:text-slate-100"
          >
            <option value={5}>5 min</option>
            <option value={10}>10 min</option>
            <option value={15}>15 min</option>
            <option value={20}>20 min</option>
            <option value={30}>30 min</option>
          </select>
        </label>
      </div>

      {mode === 'youtube' ? (
        <div className="mt-5 space-y-4">
          {!ytDlpAvailable && (
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 rounded-lg border border-amber-300/70 dark:border-amber-500/30 bg-amber-50 dark:bg-amber-500/10 px-4 py-3 text-xs text-amber-900 dark:text-amber-200">
              <span>
                YouTube inspection works via public metadata here, while full video downloading requires yt-dlp in the local Python FastAPI backend on Windows.
              </span>
              <button
                type="button"
                onClick={onOpenSettings}
                className="font-semibold underline underline-offset-2 whitespace-nowrap shrink-0 text-left sm:text-right"
              >
                Windows setup guide
              </button>
            </div>
          )}

          <form onSubmit={handleInspect} className="flex flex-col sm:flex-row gap-2.5">
            <label htmlFor="youtube-url-input" className="sr-only">
              YouTube video URL
            </label>
            <input
              id="youtube-url-input"
              type="url"
              value={url}
              onChange={(e) => {
                setUrl(e.target.value);
                setError(null);
              }}
              placeholder="https://www.youtube.com/watch?v=..."
              className="flex-1 min-w-0 rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3.5 py-2.5 text-sm text-slate-900 dark:text-slate-100 placeholder:text-slate-400"
            />
            <button
              type="submit"
              disabled={inspecting || submitting || !url.trim()}
              className="inline-flex items-center justify-center gap-2 rounded-lg border border-slate-300 dark:border-[#2F3545] bg-slate-50 dark:bg-[#1E222B] hover:bg-slate-100 dark:hover:bg-[#252A36] px-4 py-2.5 text-sm font-medium text-slate-900 dark:text-slate-100 disabled:opacity-50 whitespace-nowrap shrink-0 transition-colors"
            >
              {inspecting && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
              Inspect Video
            </button>
          </form>

          {inspected && (
            <div className="flex flex-col md:flex-row gap-4 rounded-lg border border-slate-200 dark:border-[#2A2F3D] bg-slate-50/70 dark:bg-[#0F1115] p-4">
              <div className="w-full md:w-52 shrink-0 aspect-video overflow-hidden rounded-md bg-slate-200 dark:bg-[#1B1F28]">
                {safeThumb ? (
                  <img
                    src={safeThumb}
                    alt={inspected.title}
                    referrerPolicy="no-referrer"
                    className="h-full w-full object-cover"
                  />
                ) : (
                  <div className="flex h-full w-full items-center justify-center text-slate-400">
                    <FileVideo className="h-8 w-8" />
                  </div>
                )}
              </div>
              <div className="flex-1 min-w-0 flex flex-col justify-between gap-3">
                <div>
                  <h3 className="text-base font-semibold text-slate-900 dark:text-slate-100 leading-snug">
                    {inspected.title}
                  </h3>
                  <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-500 dark:text-slate-400">
                    <span>{inspected.channel_name}</span>
                    {inspected.duration_seconds != null && (
                      <>
                        <span aria-hidden="true">·</span>
                        <span className="font-mono tabular-nums">
                          {formatDuration(inspected.duration_seconds)}
                        </span>
                      </>
                    )}
                    {inspected.width && inspected.height && (
                      <>
                        <span aria-hidden="true">·</span>
                        <span className="font-mono tabular-nums">
                          {inspected.width}×{inspected.height}
                        </span>
                      </>
                    )}
                    {inspected.estimated_filesize_bytes != null && (
                      <>
                        <span aria-hidden="true">·</span>
                        <span className="font-mono tabular-nums">
                          ~{formatBytes(inspected.estimated_filesize_bytes)}
                        </span>
                      </>
                    )}
                    {inspected.chunk_plan.estimated_chunks != null && (
                      <>
                        <span aria-hidden="true">·</span>
                        <span className="font-mono tabular-nums">
                          {inspected.chunk_plan.estimated_chunks} chunks ({inspected.chunk_plan.chunk_minutes}m)
                        </span>
                      </>
                    )}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2.5">
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={handleRetrieveYouTube}
                    className="inline-flex items-center justify-center gap-2 rounded-lg bg-blue-600 hover:bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0 transition-colors"
                  >
                    {submitting && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
                    Retrieve & Process
                  </button>
                  <button
                    type="button"
                    onClick={() => setInspected(null)}
                    className="px-3 py-2 text-sm font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 whitespace-nowrap shrink-0"
                  >
                    Clear
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="mt-5 space-y-4">
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setIsDragging(true);
            }}
            onDragLeave={() => setIsDragging(false)}
            onDrop={handleDrop}
            onClick={() => fileInputRef.current?.click()}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                fileInputRef.current?.click();
              }
            }}
            className={`flex flex-col items-center justify-center rounded-lg border border-dashed px-6 py-8 text-center transition-colors cursor-pointer ${
              isDragging
                ? 'border-blue-500 bg-blue-50/70 dark:bg-blue-500/10'
                : 'border-slate-300 dark:border-[#323848] bg-slate-50/60 dark:bg-[#0F1115] hover:border-slate-400 dark:hover:border-[#454D62]'
            }`}
          >
            <input
              ref={fileInputRef}
              type="file"
              accept={ACCEPTED_EXT}
              onChange={handleFileChange}
              className="sr-only"
              aria-label="Choose local video file"
            />
            <FileVideo className="h-8 w-8 text-slate-400 dark:text-slate-500" aria-hidden="true" />
            {selectedFile ? (
              <div className="mt-3 space-y-1">
                <p className="text-sm font-medium text-slate-900 dark:text-slate-100">
                  {selectedFile.name}
                </p>
                <p className="text-xs font-mono tabular-nums text-slate-500 dark:text-slate-400">
                  {formatBytes(selectedFile.size)} · Click to choose a different file
                </p>
              </div>
            ) : (
              <div className="mt-3 space-y-1">
                <p className="text-sm font-medium text-slate-800 dark:text-slate-200">
                  Drop a video file here, or click to browse
                </p>
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  Supports MP4, MOV, MKV, WebM, AVI, and M4V recordings
                </p>
              </div>
            )}
          </div>

          {selectedFile && (
            <div className="flex flex-col sm:flex-row gap-2.5 items-stretch sm:items-end">
              <label className="flex-1 min-w-0 block">
                <span className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1.5">
                  Display title
                </span>
                <input
                  type="text"
                  value={customTitle}
                  onChange={(e) => setCustomTitle(e.target.value)}
                  placeholder="Stream VOD title"
                  className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3.5 py-2 text-sm text-slate-900 dark:text-slate-100"
                />
              </label>
              <button
                type="button"
                disabled={submitting}
                onClick={handleUpload}
                className="inline-flex items-center justify-center gap-2 rounded-lg bg-blue-600 hover:bg-blue-700 px-5 py-2 text-sm font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0 transition-colors"
              >
                {submitting && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
                Upload & Process
              </button>
            </div>
          )}

          {uploadProgress != null && (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-xs text-slate-600 dark:text-slate-400">
                <span>Uploading video file</span>
                <span className="font-mono tabular-nums">{uploadProgress}%</span>
              </div>
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-[#232732]">
                <div
                  className="h-full bg-blue-600 transition-transform origin-left duration-150"
                  style={{ transform: `scaleX(${uploadProgress / 100})` }}
                />
              </div>
            </div>
          )}
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="mt-4 flex items-start gap-2.5 rounded-lg border border-red-300 dark:border-red-500/30 bg-red-50 dark:bg-red-500/10 px-4 py-3 text-sm text-red-800 dark:text-red-200"
        >
          <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {notice && (
        <div
          role="status"
          className="mt-4 flex items-start gap-2.5 rounded-lg border border-emerald-300 dark:border-emerald-500/30 bg-emerald-50 dark:bg-emerald-500/10 px-4 py-3 text-sm text-emerald-800 dark:text-emerald-200"
        >
          <CheckCircle2 className="h-4 w-4 mt-0.5 shrink-0" aria-hidden="true" />
          <span>{notice}</span>
        </div>
      )}
    </section>
  );
}
