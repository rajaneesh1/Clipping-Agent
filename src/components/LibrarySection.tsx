import { useState } from 'react';
import { AlertCircle, Film, Search, Trash2 } from 'lucide-react';
import type { VideoItem } from '../types/clipagent';
import {
  formatBytes,
  formatDuration,
  formatRelativeDate,
  formatResolution,
  statusLabel,
} from '../utils/format';

interface LibrarySectionProps {
  videos: VideoItem[];
  loading: boolean;
  search: string;
  onSearchChange: (val: string) => void;
  statusFilter: string;
  onStatusFilterChange: (val: string) => void;
  selectedId: string | null;
  onSelect: (video: VideoItem) => void;
  onDelete: (videoId: string) => Promise<void>;
  onClearFinished: () => Promise<void>;
}

const STATUS_TABS = [
  { id: '', label: 'All' },
  { id: 'ready', label: 'Ready' },
  { id: 'processing', label: 'Processing' },
  { id: 'failed', label: 'Failed' },
];

export function LibrarySection({
  videos,
  loading,
  search,
  onSearchChange,
  statusFilter,
  onStatusFilterChange,
  selectedId,
  onSelect,
  onDelete,
  onClearFinished,
}: LibrarySectionProps) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [confirmClearAll, setConfirmClearAll] = useState(false);
  const [clearingAll, setClearingAll] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const finishedCount = videos.filter((v) => v.status !== 'queued' && v.status !== 'processing').length;

  const handleDeleteOne = async (videoId: string) => {
    setBusyId(videoId);
    setError(null);
    try {
      await onDelete(videoId);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not delete video.');
    } finally {
      setBusyId(null);
    }
  };

  const handleClearAll = async () => {
    setClearingAll(true);
    setError(null);
    try {
      await onClearFinished();
      setConfirmClearAll(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not clear completed videos.');
    } finally {
      setClearingAll(false);
    }
  };

  return (
    <section aria-label="Video library" className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <h2 className="text-lg font-semibold text-slate-900 dark:text-slate-100">
          Source Library
        </h2>
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="relative flex-1 sm:w-64 sm:flex-none">
            <Search
              className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400"
              aria-hidden="true"
            />
            <input
              type="search"
              value={search}
              onChange={(e) => onSearchChange(e.target.value)}
              placeholder="Search videos..."
              aria-label="Search videos"
              className="w-full rounded-lg border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] pl-9 pr-3 py-1.5 text-sm text-slate-900 dark:text-slate-100 placeholder:text-slate-400"
            />
          </div>
          <div
            role="tablist"
            aria-label="Filter library by status"
            className="inline-flex items-center gap-1 p-1 rounded-lg bg-slate-100 dark:bg-[#161920] border border-slate-200 dark:border-[#232732]"
          >
            {STATUS_TABS.map((tab) => (
              <button
                key={tab.id || 'all'}
                type="button"
                role="tab"
                aria-selected={statusFilter === tab.id}
                onClick={() => onStatusFilterChange(tab.id)}
                className={`px-2.5 py-1 text-xs font-medium rounded-md transition-colors whitespace-nowrap shrink-0 ${
                  statusFilter === tab.id
                    ? 'bg-white dark:bg-[#232836] text-slate-900 dark:text-slate-100 shadow-sm'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
          {finishedCount > 0 && (
            confirmClearAll ? (
              <div className="inline-flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={clearingAll}
                  onClick={() => void handleClearAll()}
                  className="rounded-lg bg-red-600 hover:bg-red-700 px-2.5 py-1.5 text-xs font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0"
                >
                  {clearingAll ? 'Deleting...' : `Confirm delete (${finishedCount})`}
                </button>
                <button
                  type="button"
                  disabled={clearingAll}
                  onClick={() => setConfirmClearAll(false)}
                  className="rounded-lg border border-slate-200 dark:border-[#232732] px-2 py-1.5 text-xs text-slate-600 dark:text-slate-300"
                >
                  Cancel
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => setConfirmClearAll(true)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-red-200 dark:border-red-500/30 bg-white dark:bg-[#161920] px-3 py-1.5 text-xs font-medium text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-500/10 whitespace-nowrap shrink-0"
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                Clear Completed ({finishedCount})
              </button>
            )
          )}
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-red-300 dark:border-red-500/30 bg-red-50 dark:bg-red-500/10 px-4 py-3 text-xs text-red-800 dark:text-red-200"
        >
          <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {loading ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4">
          {[0, 1, 2].map((idx) => (
            <div
              key={idx}
              className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] overflow-hidden animate-pulse"
            >
              <div className="aspect-video bg-slate-200 dark:bg-[#232732]" />
              <div className="p-4 space-y-2.5">
                <div className="h-4 w-3/4 rounded bg-slate-200 dark:bg-[#232732]" />
                <div className="h-3 w-1/2 rounded bg-slate-200 dark:bg-[#232732]" />
              </div>
            </div>
          ))}
        </div>
      ) : videos.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 dark:border-[#2A2F3D] bg-white/60 dark:bg-[#161920]/60 px-6 py-12 text-center">
          <Film className="mx-auto h-8 w-8 text-slate-400 dark:text-slate-500" aria-hidden="true" />
          <h3 className="mt-3 text-base font-semibold text-slate-900 dark:text-slate-100">
            {search || statusFilter ? 'No matching videos found' : 'No source videos yet'}
          </h3>
          <p className="mt-1.5 mx-auto max-w-md text-sm text-slate-500 dark:text-slate-400">
            {search || statusFilter
              ? 'Try clearing your search query or status filter.'
              : 'Paste a YouTube link or upload a local recording above to extract metadata, generate a thumbnail, and prepare audio chunks.'}
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4">
          {videos.map((video) => {
            const isSelected = selectedId === video.id;
            const isActive = video.status === 'queued' || video.status === 'processing';
            return (
              <div
                key={video.id}
                role="button"
                tabIndex={0}
                onClick={() => onSelect(video)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    onSelect(video);
                  }
                }}
                className={`cursor-pointer text-left rounded-xl border bg-white dark:bg-[#161920] overflow-hidden transition-colors flex flex-col ${
                  isSelected
                    ? 'border-blue-600 dark:border-blue-500'
                    : 'border-slate-200 dark:border-[#232732] hover:border-slate-300 dark:hover:border-[#343B4D]'
                }`}
              >
                <div className="relative aspect-video w-full bg-slate-100 dark:bg-[#0F1115] overflow-hidden">
                  {video.has_thumbnail ? (
                    <img
                      src={`/api/videos/${encodeURIComponent(video.id)}/thumbnail`}
                      alt={video.title}
                      referrerPolicy="no-referrer"
                      className="h-full w-full object-cover"
                    />
                  ) : (
                    <div className="flex h-full w-full items-center justify-center text-slate-400 dark:text-slate-600">
                      <Film className="h-8 w-8" aria-hidden="true" />
                    </div>
                  )}
                  {video.duration_seconds != null && (
                    <div className="absolute bottom-2 right-2 rounded bg-black/80 px-1.5 py-0.5 font-mono text-[11px] tabular-nums text-white">
                      {formatDuration(video.duration_seconds)}
                    </div>
                  )}
                </div>

                <div className="p-4 flex-1 flex flex-col justify-between gap-2.5 w-full">
                  <div>
                    <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100 line-clamp-1">
                      {video.title}
                    </h3>
                    <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-slate-500 dark:text-slate-400">
                      <span>{video.source_type === 'youtube' ? 'YouTube' : 'Local'}</span>
                      <span aria-hidden="true">·</span>
                      <span className="font-mono tabular-nums">
                        {formatResolution(video.width, video.height)}
                      </span>
                      {video.file_size_bytes != null && (
                        <>
                          <span aria-hidden="true">·</span>
                          <span className="font-mono tabular-nums">
                            {formatBytes(video.file_size_bytes)}
                          </span>
                        </>
                      )}
                    </div>
                  </div>

                  <div className="flex items-center justify-between gap-2 pt-2 border-t border-slate-100 dark:border-[#202430] text-xs">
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
                    <div className="flex items-center gap-2 shrink-0">
                      <span className="font-mono tabular-nums text-slate-400 dark:text-slate-500">
                        {video.chunk_count > 0
                          ? `${video.chunk_count} chunk${video.chunk_count === 1 ? '' : 's'}`
                          : formatRelativeDate(video.created_at)}
                      </span>
                      {!isActive && (
                        <button
                          type="button"
                          disabled={busyId === video.id}
                          aria-label={`Delete video ${video.title}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleDeleteOne(video.id);
                          }}
                          className="p-1 rounded text-slate-400 hover:text-red-600 dark:hover:text-red-400 hover:bg-red-50 dark:hover:bg-red-500/10 disabled:opacity-50"
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
