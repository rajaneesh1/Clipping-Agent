import { useState } from 'react';
import { AlertCircle, Ban, CheckCircle2, Loader2, RefreshCw, RotateCcw, Trash2 } from 'lucide-react';
import type { JobItem } from '../types/clipagent';
import { formatRelativeDate, statusLabel } from '../utils/format';

interface JobsViewProps {
  jobs: JobItem[];
  loading: boolean;
  onRefresh: () => void;
  onRetry: (jobId: string) => Promise<void>;
  onCancel: (jobId: string) => Promise<void>;
  onDelete: (jobId: string) => Promise<void>;
  onClearFinished: () => Promise<void>;
  onOpenVideo: (videoId: string) => void;
}

const JOB_FILTERS = [
  { id: '', label: 'All' },
  { id: 'running', label: 'Active' },
  { id: 'completed', label: 'Completed' },
  { id: 'failed', label: 'Failed' },
];

export function JobsView({
  jobs,
  loading,
  onRefresh,
  onRetry,
  onCancel,
  onDelete,
  onClearFinished,
  onOpenVideo,
}: JobsViewProps) {
  const [filter, setFilter] = useState('');
  const [busyId, setBusyId] = useState<string | null>(null);
  const [clearingAll, setClearingAll] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const finishedCount = jobs.filter((j) => j.status !== 'running' && j.status !== 'queued').length;

  const visibleJobs = jobs.filter((j) => {
    if (!filter) return true;
    if (filter === 'running') return j.status === 'running' || j.status === 'queued';
    return j.status === filter;
  });

  const handleRetry = async (jobId: string) => {
    setBusyId(jobId);
    setError(null);
    try {
      await onRetry(jobId);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Retry failed.');
    } finally {
      setBusyId(null);
    }
  };

  const handleCancel = async (jobId: string) => {
    setBusyId(jobId);
    setError(null);
    try {
      await onCancel(jobId);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Cancel failed.');
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (jobId: string) => {
    setBusyId(jobId);
    setError(null);
    try {
      await onDelete(jobId);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Delete failed.');
    } finally {
      setBusyId(null);
    }
  };

  const handleClearFinished = async () => {
    setClearingAll(true);
    setError(null);
    try {
      await onClearFinished();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not clear jobs.');
    } finally {
      setClearingAll(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-slate-100">
            Processing Queue
          </h1>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
            Track live retrieval, FFprobe inspection, thumbnail extraction, and chunked audio preparation with retry controls.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div
            role="tablist"
            aria-label="Filter jobs"
            className="inline-flex items-center gap-1 p-1 rounded-lg bg-slate-100 dark:bg-[#161920] border border-slate-200 dark:border-[#232732]"
          >
            {JOB_FILTERS.map((tab) => (
              <button
                key={tab.id || 'all'}
                type="button"
                role="tab"
                aria-selected={filter === tab.id}
                onClick={() => setFilter(tab.id)}
                className={`px-2.5 py-1 text-xs font-medium rounded-md whitespace-nowrap shrink-0 transition-colors ${
                  filter === tab.id
                    ? 'bg-white dark:bg-[#232836] text-slate-900 dark:text-slate-100 shadow-sm'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
          {finishedCount > 0 && (
            <button
              type="button"
              disabled={clearingAll}
              onClick={() => void handleClearFinished()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-red-200 dark:border-red-500/30 bg-white dark:bg-[#161920] px-3 py-1.5 text-xs font-medium text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-500/10 disabled:opacity-50 whitespace-nowrap shrink-0"
            >
              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
              {clearingAll ? 'Clearing...' : `Clear Finished (${finishedCount})`}
            </button>
          )}
          <button
            type="button"
            onClick={onRefresh}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1E222B] whitespace-nowrap shrink-0"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-lg border border-red-300 dark:border-red-500/30 bg-red-50 dark:bg-red-500/10 px-4 py-3 text-sm text-red-800 dark:text-red-200"
        >
          <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {loading ? (
        <div className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-6 space-y-3 animate-pulse">
          {[0, 1, 2].map((i) => (
            <div key={i} className="h-14 rounded-lg bg-slate-200 dark:bg-[#232732]" />
          ))}
        </div>
      ) : visibleJobs.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 dark:border-[#2A2F3D] bg-white/60 dark:bg-[#161920]/60 px-6 py-12 text-center">
          <p className="text-base font-semibold text-slate-900 dark:text-slate-100">
            No processing jobs {filter ? 'match this filter' : 'yet'}
          </p>
          <p className="mt-1.5 text-sm text-slate-500 dark:text-slate-400">
            Jobs appear here automatically when you upload a video or retrieve a YouTube URL.
          </p>
        </div>
      ) : (
        <div className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] overflow-hidden divide-y divide-slate-200 dark:divide-[#232732]">
          {visibleJobs.map((job) => {
            const isActive = job.status === 'running' || job.status === 'queued';
            const canRetry = job.status === 'failed' || job.status === 'cancelled';
            const pct = Math.max(0, Math.min(100, job.progress_percent || 0));

            return (
              <div key={job.id} className="p-4 sm:p-5 space-y-3">
                <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
                  <div className="min-w-0">
                    <button
                      type="button"
                      onClick={() => onOpenVideo(job.video_id)}
                      className="text-sm font-semibold text-slate-900 dark:text-slate-100 hover:text-blue-600 dark:hover:text-blue-400 text-left truncate max-w-full block"
                    >
                      {job.video_title || job.video_id}
                    </button>
                    <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-slate-500 dark:text-slate-400">
                      <span>{job.stage}</span>
                      <span aria-hidden="true">·</span>
                      <span
                        className={
                          job.status === 'completed'
                            ? 'text-emerald-600 dark:text-emerald-400 font-medium inline-flex items-center gap-1'
                            : job.status === 'failed'
                            ? 'text-red-600 dark:text-red-400 font-medium inline-flex items-center gap-1'
                            : isActive
                            ? 'text-blue-600 dark:text-blue-400 font-medium inline-flex items-center gap-1'
                            : 'text-slate-500 font-medium'
                        }
                      >
                        {isActive && <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />}
                        {job.status === 'completed' && <CheckCircle2 className="h-3 w-3" aria-hidden="true" />}
                        {statusLabel(job.status)}
                      </span>
                      <span aria-hidden="true">·</span>
                      <span className="font-mono tabular-nums">{pct.toFixed(0)}%</span>
                      {job.chunks_total > 0 && (
                        <>
                          <span aria-hidden="true">·</span>
                          <span className="font-mono tabular-nums">
                            {job.chunks_completed}/{job.chunks_total} chunks
                          </span>
                        </>
                      )}
                      {job.attempt_count > 1 && (
                        <>
                          <span aria-hidden="true">·</span>
                          <span className="font-mono tabular-nums">Attempt {job.attempt_count}</span>
                        </>
                      )}
                      <span aria-hidden="true">·</span>
                      <span>{formatRelativeDate(job.updated_at)}</span>
                    </div>
                  </div>

                  <div className="flex items-center gap-2 shrink-0">
                    {canRetry && (
                      <button
                        type="button"
                        disabled={busyId === job.id}
                        onClick={() => handleRetry(job.id)}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0"
                      >
                        <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                        Retry
                      </button>
                    )}
                    {isActive && (
                      <button
                        type="button"
                        disabled={busyId === job.id}
                        onClick={() => handleCancel(job.id)}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 dark:border-[#2F3545] px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1E222B] disabled:opacity-50 whitespace-nowrap shrink-0"
                      >
                        <Ban className="h-3.5 w-3.5" aria-hidden="true" />
                        Cancel
                      </button>
                    )}
                    {!isActive && (
                      <button
                        type="button"
                        disabled={busyId === job.id}
                        aria-label={`Delete job ${job.video_title || job.id}`}
                        onClick={() => void handleDelete(job.id)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 dark:border-[#2F3545] px-2.5 py-1.5 text-xs font-medium text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-500/10 disabled:opacity-50 whitespace-nowrap shrink-0"
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        Delete
                      </button>
                    )}
                  </div>
                </div>

                {(isActive || job.status === 'completed') && (
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-100 dark:bg-[#232732]">
                    <div
                      className={`h-full transition-transform origin-left duration-200 ${
                        job.status === 'completed' ? 'bg-emerald-500' : 'bg-blue-600'
                      }`}
                      style={{ transform: `scaleX(${pct / 100})` }}
                    />
                  </div>
                )}

                {job.detail_message && !job.error_message && (
                  <p className="text-xs text-slate-500 dark:text-slate-400">{job.detail_message}</p>
                )}

                {job.error_message && (
                  <div className="flex items-start gap-2 rounded-lg border border-red-300 dark:border-red-500/30 bg-red-50 dark:bg-red-500/10 px-3 py-2.5 text-xs text-red-800 dark:text-red-200">
                    <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
                    <span>{job.error_message}</span>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
