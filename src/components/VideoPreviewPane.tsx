import { useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  Loader2,
  RefreshCw,
  Scissors,
  Trash2,
  X,
} from 'lucide-react';
import type { VideoItem } from '../types/clipagent';
import {
  formatBitrate,
  formatBytes,
  formatDuration,
  formatResolution,
  formatTimecode,
  statusLabel,
} from '../utils/format';

interface VideoPreviewPaneProps {
  video: VideoItem;
  onClose: () => void;
  onAnalyze: (id: string) => Promise<void>;
  onReprocess: (id: string) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
}

export function VideoPreviewPane({ video, onClose, onAnalyze, onReprocess, onDelete }: VideoPreviewPaneProps) {
  const [busy, setBusy] = useState<'reprocess' | 'delete' | 'analyze' | null>(null);
  const [feedback, setFeedback] = useState<{ kind: 'info' | 'error'; text: string } | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const handleReprocess = async () => {
    setBusy('reprocess');
    setFeedback(null);
    try {
      await onReprocess(video.id);
      setFeedback({ kind: 'info', text: 'Reprocessing job queued.' });
    } catch (err) {
      setFeedback({ kind: 'error', text: err instanceof Error ? err.message : 'Could not reprocess video.' });
    } finally {
      setBusy(null);
    }
  };

  const handleAnalyze = async () => {
    setBusy('analyze');
    setFeedback(null);
    try {
      await onAnalyze(video.id);
      setFeedback({
        kind: 'info',
        text: 'Phase 3 highlight detection started. Ranked clips will appear in Clips Gallery.',
      });
    } catch (err) {
      setFeedback({ kind: 'error', text: err instanceof Error ? err.message : 'Analysis unavailable.' });
    } finally {
      setBusy(null);
    }
  };

  const handleDelete = async () => {
    setBusy('delete');
    try {
      await onDelete(video.id);
    } catch (err) {
      setFeedback({ kind: 'error', text: err instanceof Error ? err.message : 'Delete failed.' });
      setBusy(null);
      setConfirmDelete(false);
    }
  };

  return (
    <section
      aria-label="Selected video details"
      className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] overflow-hidden"
    >
      <div className="flex items-start justify-between gap-4 px-5 py-4 border-b border-slate-200 dark:border-[#232732]">
        <div className="min-w-0">
          <h3 className="text-base font-semibold text-slate-900 dark:text-slate-100 truncate">
            {video.title}
          </h3>
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-slate-500 dark:text-slate-400">
            <span>{video.source_type === 'youtube' ? 'YouTube' : 'Local upload'}</span>
            {video.channel_name && (
              <>
                <span aria-hidden="true">·</span>
                <span>{video.channel_name}</span>
              </>
            )}
            <span aria-hidden="true">·</span>
            <span
              className={
                video.status === 'ready'
                  ? 'text-emerald-600 dark:text-emerald-400 font-medium'
                  : video.status === 'failed'
                  ? 'text-red-600 dark:text-red-400 font-medium'
                  : 'text-amber-600 dark:text-amber-400 font-medium'
              }
            >
              {statusLabel(video.status)}
            </span>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close video preview"
          className="p-1.5 rounded-md text-slate-500 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-[#1F242E]"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-12">
        {/* Video preview player */}
        <div className="xl:col-span-7 bg-[#0A0C10] flex items-center justify-center aspect-video">
          {video.has_file ? (
            <video
              key={video.id}
              controls
              preload="metadata"
              poster={video.has_thumbnail ? `/api/videos/${encodeURIComponent(video.id)}/thumbnail` : undefined}
              src={`/api/videos/${encodeURIComponent(video.id)}/stream`}
              className="h-full w-full bg-black"
            />
          ) : video.has_thumbnail ? (
            <img
              src={`/api/videos/${encodeURIComponent(video.id)}/thumbnail`}
              alt={video.title}
              className="h-full w-full object-contain"
            />
          ) : (
            <div className="p-8 text-center text-sm text-slate-400 max-w-sm">
              {video.status === 'failed'
                ? 'Source media was not retrieved. Review the error below to retry.'
                : 'Waiting for media file to become available for playback.'}
            </div>
          )}
        </div>

        {/* Technical readout + actions */}
        <div className="xl:col-span-5 p-5 flex flex-col justify-between gap-5 border-t xl:border-t-0 xl:border-l border-slate-200 dark:border-[#232732]">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-3 text-sm">
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">Duration</dt>
              <dd className="mt-0.5 font-mono tabular-nums text-slate-900 dark:text-slate-100">
                {formatDuration(video.duration_seconds)}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">Resolution</dt>
              <dd className="mt-0.5 font-mono tabular-nums text-slate-900 dark:text-slate-100">
                {formatResolution(video.width, video.height)}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">Frame rate</dt>
              <dd className="mt-0.5 font-mono tabular-nums text-slate-900 dark:text-slate-100">
                {video.fps ? `${video.fps} fps` : '—'}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">File size</dt>
              <dd className="mt-0.5 font-mono tabular-nums text-slate-900 dark:text-slate-100">
                {formatBytes(video.file_size_bytes)}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">Video codec</dt>
              <dd className="mt-0.5 font-mono text-slate-900 dark:text-slate-100">
                {video.video_codec || '—'}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">Audio codec</dt>
              <dd className="mt-0.5 font-mono text-slate-900 dark:text-slate-100">
                {video.has_audio ? video.audio_codec || 'present' : 'None'}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">Bitrate</dt>
              <dd className="mt-0.5 font-mono tabular-nums text-slate-900 dark:text-slate-100">
                {formatBitrate(video.bitrate)}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">Target clip length</dt>
              <dd className="mt-0.5 font-mono tabular-nums text-slate-900 dark:text-slate-100">
                {video.target_clip_duration}s
              </dd>
            </div>
          </dl>

          {video.error_message && (
            <div className="flex items-start gap-2 rounded-lg border border-red-300 dark:border-red-500/30 bg-red-50 dark:bg-red-500/10 p-3 text-xs text-red-800 dark:text-red-200">
              <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
              <span>{video.error_message}</span>
            </div>
          )}

          {feedback && (
            <div
              className={`flex items-start gap-2 rounded-lg border p-3 text-xs ${
                feedback.kind === 'error'
                  ? 'border-amber-300 dark:border-amber-500/30 bg-amber-50 dark:bg-amber-500/10 text-amber-900 dark:text-amber-200'
                  : 'border-emerald-300 dark:border-emerald-500/30 bg-emerald-50 dark:bg-emerald-500/10 text-emerald-800 dark:text-emerald-200'
              }`}
            >
              {feedback.kind === 'error' ? (
                <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
              ) : (
                <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
              )}
              <span>{feedback.text}</span>
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-slate-200 dark:border-[#232732]">
            <button
              type="button"
              disabled={busy !== null || video.status !== 'ready'}
              onClick={handleAnalyze}
              className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 px-3.5 py-2 text-xs font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0"
            >
              {busy === 'analyze' ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
              ) : (
                <Scissors className="h-3.5 w-3.5" aria-hidden="true" />
              )}
              Detect Highlights
            </button>
            <button
              type="button"
              disabled={busy !== null}
              onClick={handleReprocess}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 dark:border-[#2F3545] px-3 py-2 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1F242E] disabled:opacity-50 whitespace-nowrap shrink-0"
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              Reprocess
            </button>
            {confirmDelete ? (
              <div className="inline-flex items-center gap-1.5 ml-auto">
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={handleDelete}
                  className="rounded-lg bg-red-600 hover:bg-red-700 px-3 py-2 text-xs font-medium text-white whitespace-nowrap shrink-0"
                >
                  Confirm Delete
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmDelete(false)}
                  className="px-2 py-2 text-xs text-slate-500 hover:text-slate-900 dark:hover:text-slate-100"
                >
                  Cancel
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => setConfirmDelete(true)}
                className="ml-auto inline-flex items-center gap-1.5 px-2.5 py-2 text-xs font-medium text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-500/10 rounded-lg whitespace-nowrap shrink-0"
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                Delete
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Chunk manifest table */}
      {video.chunks_manifest.length > 0 && (
        <div className="border-t border-slate-200 dark:border-[#232732] px-5 py-4">
          <div className="flex items-center justify-between gap-4 mb-3">
            <h4 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
              Memory-Safe Audio Chunks ({video.chunks_manifest.length})
            </h4>
            <span className="text-xs font-mono tabular-nums text-slate-500 dark:text-slate-400">
              {video.chunk_minutes}-min windows · 16 kHz mono WAV
            </span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 dark:border-[#232732] text-slate-500 dark:text-slate-400">
                  <th className="py-2 pr-4 font-medium">Chunk</th>
                  <th className="py-2 pr-4 font-medium">Window</th>
                  <th className="py-2 pr-4 font-medium text-right">Duration</th>
                  <th className="py-2 pr-4 font-medium text-right">WAV Size</th>
                  <th className="py-2 font-medium text-right">State</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-[#1E222C]">
                {video.chunks_manifest.map((chunk) => (
                  <tr key={chunk.index} className="hover:bg-slate-50 dark:hover:bg-[#1B1F28]">
                    <td className="py-2 pr-4 font-mono tabular-nums text-slate-900 dark:text-slate-100">
                      #{String(chunk.index).padStart(2, '0')}
                    </td>
                    <td className="py-2 pr-4 font-mono tabular-nums text-slate-600 dark:text-slate-300">
                      {formatTimecode(chunk.start_seconds)} – {formatTimecode(chunk.end_seconds)}
                    </td>
                    <td className="py-2 pr-4 font-mono tabular-nums text-right text-slate-600 dark:text-slate-300">
                      {formatDuration(chunk.duration_seconds)}
                    </td>
                    <td className="py-2 pr-4 font-mono tabular-nums text-right text-slate-600 dark:text-slate-300">
                      {chunk.size_bytes ? formatBytes(chunk.size_bytes) : '—'}
                    </td>
                    <td className="py-2 text-right">
                      <span
                        className={
                          chunk.status === 'ready'
                            ? 'text-emerald-600 dark:text-emerald-400 font-medium'
                            : chunk.status === 'failed'
                            ? 'text-red-600 dark:text-red-400 font-medium'
                            : 'text-slate-500 dark:text-slate-400'
                        }
                      >
                        {statusLabel(chunk.status)}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}
