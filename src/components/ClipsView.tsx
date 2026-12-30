import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  CalendarPlus,
  Check,
  CheckCircle2,
  Download,
  FileText,
  Film,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  Scissors,
  Search,
  Trash2,
  Volume2,
  X,
} from 'lucide-react';
import type {
  AppSettings,
  ClipItem,
  ClipRenderOptions,
  ClipSoundEffect,
  JobItem,
  RenderLayout,
  SoundEffectAsset,
  VideoItem,
} from '../types/clipagent';
import { formatBytes, formatDuration, formatTimecode } from '../utils/format';

interface ClipsViewProps {
  clips: ClipItem[];
  sfxAssets: SoundEffectAsset[];
  videos: VideoItem[];
  jobs: JobItem[];
  settings: AppSettings | null;
  readyVideoCount: number;
  loading: boolean;
  onGoToLibrary: () => void;
  onRunAnalysis: (videoId: string) => Promise<void>;
  onRenderClip: (clipId: string, opts: ClipRenderOptions) => Promise<void>;
  onRenderBatch: (videoId: string, opts: ClipRenderOptions) => Promise<void>;
  onUpdateClip: (
    clipId: string,
    patch: {
      title?: string;
      hook_text?: string;
      hook_options?: string[];
      description?: string;
      hashtags?: string[];
      transcript_excerpt?: string;
      crop_x?: number | null;
      sound_effects?: ClipSoundEffect[];
      status?: 'draft' | 'approved';
    }
  ) => Promise<void>;
  onSuggestHooks: (
    clipId: string,
    transcriptExcerpt?: string
  ) => Promise<{ hook_options: string[]; message: string }>;
  onUploadSfx: (file: File, name?: string) => Promise<SoundEffectAsset>;
  onDeleteSfx: (assetId: string) => Promise<void>;
  onDeleteClip: (clipId: string) => Promise<void>;
  onDeleteAllClips: (videoId?: string) => Promise<void>;
  onScheduleClip?: (clipId: string) => void;
}

const DURATION_FILTERS = ['all', '15', '30', '45', '60'] as const;

export function ClipsView({
  clips,
  sfxAssets,
  videos,
  jobs,
  settings,
  readyVideoCount,
  loading,
  onGoToLibrary,
  onRunAnalysis,
  onRenderClip,
  onRenderBatch,
  onUpdateClip,
  onSuggestHooks,
  onUploadSfx,
  onDeleteSfx,
  onDeleteClip,
  onDeleteAllClips,
  onScheduleClip,
}: ClipsViewProps) {
  const [durationFilter, setDurationFilter] = useState<(typeof DURATION_FILTERS)[number]>('all');
  const [videoFilter, setVideoFilter] = useState('');
  const [sortBy, setSortBy] = useState<'score' | 'timeline'>('timeline');
  const [search, setSearch] = useState('');
  const [selectedClipId, setSelectedClipId] = useState<string | null>(null);
  const [previewMode, setPreviewMode] = useState<'rendered' | 'source'>('source');
  const [confirmClearAll, setConfirmClearAll] = useState(false);
  const [clearingClips, setClearingClips] = useState(false);

  const [editTitle, setEditTitle] = useState('');
  const [editHook, setEditHook] = useState('');
  const [hookOptions, setHookOptions] = useState<string[]>([]);
  const [suggestingHooks, setSuggestingHooks] = useState(false);
  const [editDescription, setEditDescription] = useState('');
  const [editTags, setEditTags] = useState('');
  const [editTranscript, setEditTranscript] = useState('');
  const [saving, setSaving] = useState(false);

  const [renderLayout, setRenderLayout] = useState<RenderLayout>(
    settings?.render_layout || 'smart_crop'
  );
  const [manualCropEnabled, setManualCropEnabled] = useState<boolean>(false);
  const [cropX, setCropX] = useState<number>(0.5);
  const [burnSubtitles, setBurnSubtitles] = useState<boolean>(settings?.auto_subtitles ?? true);
  const [includeHook, setIncludeHook] = useState<boolean>(true);
  const [dynamicZoom, setDynamicZoom] = useState<boolean>(settings?.auto_zoom_effects ?? true);
  const [placedSfx, setPlacedSfx] = useState<ClipSoundEffect[]>([]);
  const [uploadingSfx, setUploadingSfx] = useState(false);
  const [submittingRenderId, setSubmittingRenderId] = useState<string | null>(null);
  const [batchSubmitting, setBatchSubmitting] = useState(false);

  const [analyzingId, setAnalyzingId] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{ kind: 'info' | 'error'; text: string } | null>(null);

  const sourceVideoRef = useRef<HTMLVideoElement>(null);
  const sfxInputRef = useRef<HTMLInputElement>(null);
  const previewAudioRef = useRef<HTMLAudioElement | null>(null);

  const readyVideos = useMemo(() => videos.filter((v) => v.status === 'ready'), [videos]);

  // Map active render_clip jobs by clip_id for live progress indicators
  const activeRenderJobByClip = useMemo(() => {
    const map = new Map<string, JobItem>();
    for (const job of jobs) {
      if (
        job.job_type === 'render_clip' &&
        job.clip_id &&
        (job.status === 'queued' || job.status === 'running')
      ) {
        const existing = map.get(job.clip_id);
        if (!existing || job.updated_at > existing.updated_at) {
          map.set(job.clip_id, job);
        }
      }
    }
    return map;
  }, [jobs]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return clips
      .filter((c) => !videoFilter || c.video_id === videoFilter)
      .filter((c) => {
        if (durationFilter === 'all') return true;
        return Math.abs(c.duration_seconds - Number(durationFilter)) <= 2;
      })
      .filter(
        (c) =>
          !q ||
          c.title.toLowerCase().includes(q) ||
          (c.hook_text || '').toLowerCase().includes(q) ||
          (c.description || '').toLowerCase().includes(q) ||
          c.hashtags.some((h) => h.toLowerCase().includes(q))
      )
      .sort((a, b) =>
        sortBy === 'timeline'
          ? a.start_seconds - b.start_seconds
          : (b.engagement_score ?? 0) - (a.engagement_score ?? 0) || a.start_seconds - b.start_seconds
      );
  }, [clips, videoFilter, durationFilter, search, sortBy]);

  const unrenderedVideoIds = useMemo(() => {
    const ids = new Set<string>();
    for (const c of filtered) {
      if (!c.has_file && !activeRenderJobByClip.has(c.id)) {
        ids.add(c.video_id);
      }
    }
    return Array.from(ids);
  }, [filtered, activeRenderJobByClip]);

  const unrenderedCount = useMemo(
    () => filtered.filter((c) => !c.has_file && !activeRenderJobByClip.has(c.id)).length,
    [filtered, activeRenderJobByClip]
  );

  const selectedClip = useMemo(
    () => clips.find((c) => c.id === selectedClipId) ?? null,
    [clips, selectedClipId]
  );

  const selectedActiveJob = selectedClip ? activeRenderJobByClip.get(selectedClip.id) ?? null : null;
  const isSelectedRendering = Boolean(
    selectedClip &&
      (selectedClip.status === 'rendering' ||
        selectedActiveJob ||
        submittingRenderId === selectedClip.id)
  );

  useEffect(() => {
    if (!selectedClip) return;
    setEditTitle(selectedClip.title);
    setEditHook(selectedClip.hook_text || '');
    setHookOptions(selectedClip.hook_options || []);
    setEditDescription(selectedClip.description || '');
    setEditTags(selectedClip.hashtags.join(' '));
    setEditTranscript(selectedClip.transcript_excerpt || '');
    setRenderLayout(selectedClip.render_layout || settings?.render_layout || 'smart_crop');
    const hasManualCrop = typeof selectedClip.crop_x === 'number';
    setManualCropEnabled(hasManualCrop);
    setCropX(hasManualCrop ? selectedClip.crop_x! : 0.5);
    setBurnSubtitles(settings?.auto_subtitles ?? true);
    setDynamicZoom(settings?.auto_zoom_effects ?? true);
    setIncludeHook(true);
    setPlacedSfx(Array.isArray(selectedClip.sound_effects) ? selectedClip.sound_effects : []);
    setPreviewMode(selectedClip.has_file ? 'rendered' : 'source');
    setFeedback(null);
    // Reset only when switching selected clip ID
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedClipId]);

  // Switch automatically to the rendered vertical preview once a render completes
  const prevHasFileRef = useRef(false);
  useEffect(() => {
    const hasFile = Boolean(selectedClip?.has_file);
    if (hasFile && !prevHasFileRef.current) {
      setPreviewMode('rendered');
    } else if (!hasFile && previewMode === 'rendered') {
      setPreviewMode('source');
    }
    prevHasFileRef.current = hasFile;
  }, [selectedClip?.has_file, previewMode]);

  // Keep inline source preview strictly within [start_seconds, end_seconds]
  useEffect(() => {
    if (previewMode !== 'source') return;
    const el = sourceVideoRef.current;
    if (!el || !selectedClip) return;
    const handleLoaded = () => {
      try {
        el.currentTime = selectedClip.start_seconds;
      } catch {
        // ignore seek error before metadata
      }
    };
    const handleTimeUpdate = () => {
      if (el.currentTime >= selectedClip.end_seconds) {
        el.pause();
        el.currentTime = selectedClip.start_seconds;
      }
    };
    el.addEventListener('loadedmetadata', handleLoaded);
    el.addEventListener('timeupdate', handleTimeUpdate);
    if (el.readyState >= 1) handleLoaded();
    return () => {
      el.removeEventListener('loadedmetadata', handleLoaded);
      el.removeEventListener('timeupdate', handleTimeUpdate);
    };
  }, [selectedClip, previewMode]);

  const handleSaveMetadata = async (e: FormEvent) => {
    e.preventDefault();
    if (!selectedClip) return;
    setSaving(true);
    setFeedback(null);
    try {
      const parsedTags = editTags
        .split(/[\s,]+/)
        .map((t) => t.trim())
        .filter(Boolean);
      await onUpdateClip(selectedClip.id, {
        title: editTitle.trim(),
        hook_text: editHook.trim(),
        description: editDescription.trim(),
        hashtags: parsedTags,
        transcript_excerpt: editTranscript.trim(),
        crop_x: renderLayout === 'smart_crop' && manualCropEnabled ? cropX : null,
        sound_effects: placedSfx,
      });
      setFeedback({ kind: 'info', text: 'Clip metadata, subtitle text, and sound effects saved.' });
    } catch (err) {
      setFeedback({ kind: 'error', text: err instanceof Error ? err.message : 'Save failed.' });
    } finally {
      setSaving(false);
    }
  };

  const handleRenderSingle = async () => {
    if (!selectedClip) return;
    setSubmittingRenderId(selectedClip.id);
    setFeedback(null);
    try {
      const trimmedTranscript = editTranscript.trim();
      const trimmedHook = editHook.trim();
      const prePatch: {
        transcript_excerpt?: string;
        hook_text?: string;
        sound_effects?: ClipSoundEffect[];
      } = {};
      if (trimmedTranscript !== (selectedClip.transcript_excerpt || '').trim()) {
        prePatch.transcript_excerpt = trimmedTranscript;
      }
      if (trimmedHook !== (selectedClip.hook_text || '').trim()) {
        prePatch.hook_text = trimmedHook;
      }
      if (JSON.stringify(placedSfx) !== JSON.stringify(selectedClip.sound_effects || [])) {
        prePatch.sound_effects = placedSfx;
      }
      if (Object.keys(prePatch).length > 0) {
        await onUpdateClip(selectedClip.id, prePatch);
      }
      await onRenderClip(selectedClip.id, {
        layout: renderLayout,
        crop_x: renderLayout === 'smart_crop' && manualCropEnabled ? cropX : null,
        burn_subtitles: burnSubtitles,
        include_hook: includeHook,
        dynamic_zoom: dynamicZoom,
        sound_effects: placedSfx,
      });
      setFeedback({
        kind: 'info',
        text: '9:16 (1080×1920) export queued. Progress will update automatically.',
      });
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not queue clip render.',
      });
    } finally {
      setSubmittingRenderId(null);
    }
  };

  const handleBatchRender = async () => {
    if (unrenderedVideoIds.length === 0) return;
    setBatchSubmitting(true);
    setFeedback(null);
    try {
      const opts: ClipRenderOptions = {
        layout: settings?.render_layout || 'smart_crop',
        burn_subtitles: settings?.auto_subtitles ?? true,
        include_hook: true,
        dynamic_zoom: settings?.auto_zoom_effects ?? true,
      };
      for (const vid of unrenderedVideoIds) {
        await onRenderBatch(vid, opts);
      }
      setFeedback({
        kind: 'info',
        text: `Queued ${unrenderedCount} clip${unrenderedCount === 1 ? '' : 's'} for 1080×1920 vertical rendering.`,
      });
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Batch render failed.',
      });
    } finally {
      setBatchSubmitting(false);
    }
  };

  const handleSuggestHooksClick = async () => {
    if (!selectedClip) return;
    setSuggestingHooks(true);
    setFeedback(null);
    try {
      const res = await onSuggestHooks(selectedClip.id, editTranscript.trim());
      setHookOptions(res.hook_options);
      if (res.hook_options.length > 0 && !editHook.trim()) {
        setEditHook(res.hook_options[0]);
      }
      setFeedback({
        kind: res.hook_options.length > 0 ? 'info' : 'error',
        text: res.message,
      });
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not suggest hooks from transcript.',
      });
    } finally {
      setSuggestingHooks(false);
    }
  };

  const handleUploadSfxFile = async (file: File | undefined) => {
    if (!file) return;
    setUploadingSfx(true);
    setFeedback(null);
    try {
      const asset = await onUploadSfx(file);
      setFeedback({ kind: 'info', text: `Added sound effect "${asset.name}". Click + Place to add it on this clip.` });
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not upload sound effect.',
      });
    } finally {
      setUploadingSfx(false);
      if (sfxInputRef.current) sfxInputRef.current.value = '';
    }
  };

  const handlePreviewSfx = (assetId: string) => {
    try {
      if (previewAudioRef.current) {
        previewAudioRef.current.pause();
      }
      const audio = new Audio(`/api/sfx/${encodeURIComponent(assetId)}/stream`);
      previewAudioRef.current = audio;
      void audio.play();
    } catch {
      setFeedback({ kind: 'error', text: 'Could not preview audio file in browser.' });
    }
  };

  const handlePlaceSfx = (asset: SoundEffectAsset) => {
    if (placedSfx.length >= 10) {
      setFeedback({ kind: 'error', text: 'You can place up to 10 sound effects per clip.' });
      return;
    }
    setPlacedSfx((prev) => [
      ...prev,
      {
        asset_id: asset.id,
        name: asset.name,
        start_seconds: 0,
        volume: 0.4,
      },
    ]);
  };

  const handleDeleteSfxAsset = async (asset: SoundEffectAsset) => {
    try {
      await onDeleteSfx(asset.id);
      setPlacedSfx((prev) => prev.filter((item) => item.asset_id !== asset.id));
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not delete sound effect.',
      });
    }
  };

  const handleToggleApprove = async (clip: ClipItem) => {
    const next = clip.status === 'approved' ? 'draft' : 'approved';
    await onUpdateClip(clip.id, { status: next });
  };

  const handleQuickAnalyze = async (videoId: string) => {
    setAnalyzingId(videoId);
    setFeedback(null);
    try {
      await onRunAnalysis(videoId);
      setFeedback({
        kind: 'info',
        text: 'Highlight detection job queued. New clips will appear here shortly.',
      });
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not start analysis.',
      });
    } finally {
      setAnalyzingId(null);
    }
  };

  const scoreBars = selectedClip?.score_breakdown
    ? [
        { label: 'Hook strength', value: selectedClip.score_breakdown.hook_strength ?? 0 },
        { label: 'Payoff & cadence', value: selectedClip.score_breakdown.payoff_clarity ?? 0 },
        { label: 'Vocal reaction energy', value: selectedClip.score_breakdown.reaction_energy ?? 0 },
        { label: 'Visual scene pacing', value: selectedClip.score_breakdown.visual_dynamics ?? 0 },
      ]
    : [];

  return (
    <div className="space-y-5">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-slate-100">
            Clips Gallery
          </h1>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
            Review ranked highlights and export watermark-free 1080×1920 vertical Shorts and Reels with captions, opening hooks, and dynamic zoom.
          </p>
        </div>

        <div
          role="tablist"
          aria-label="Filter clips by duration"
          className="inline-flex items-center gap-1 p-1 rounded-lg bg-slate-100 dark:bg-[#161920] border border-slate-200 dark:border-[#232732] self-start sm:self-auto"
        >
          {DURATION_FILTERS.map((dur) => (
            <button
              key={dur}
              type="button"
              role="tab"
              aria-selected={durationFilter === dur}
              onClick={() => setDurationFilter(dur)}
              className={`px-2.5 py-1 text-xs font-mono tabular-nums font-medium rounded-md whitespace-nowrap shrink-0 transition-colors ${
                durationFilter === dur
                  ? 'bg-white dark:bg-[#232836] text-slate-900 dark:text-slate-100 shadow-sm'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100'
              }`}
            >
              {dur === 'all' ? 'All' : `${dur}s`}
            </button>
          ))}
        </div>
      </div>

      {/* Filters & Batch Render */}
      <div className="flex flex-wrap items-center gap-2.5">
        <div className="relative flex-1 min-w-[200px] sm:max-w-xs">
          <Search
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400"
            aria-hidden="true"
          />
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search clips or hashtags..."
            aria-label="Search clips"
            className="w-full rounded-lg border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] pl-9 pr-3 py-1.5 text-sm text-slate-900 dark:text-slate-100 placeholder:text-slate-400"
          />
        </div>

        <select
          value={videoFilter}
          onChange={(e) => setVideoFilter(e.target.value)}
          aria-label="Filter by source video"
          className="rounded-lg border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] px-3 py-1.5 text-xs text-slate-900 dark:text-slate-100"
        >
          <option value="">All source videos</option>
          {videos.map((v) => (
            <option key={v.id} value={v.id}>
              {v.title}
            </option>
          ))}
        </select>

        <select
          value={sortBy}
          onChange={(e) => setSortBy(e.target.value as 'score' | 'timeline')}
          aria-label="Sort clips"
          className="rounded-lg border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] px-3 py-1.5 text-xs text-slate-900 dark:text-slate-100"
        >
          <option value="timeline">Timeline order (as in video)</option>
          <option value="score">Highest score first</option>
        </select>

        <div className="sm:ml-auto flex flex-wrap items-center gap-2">
          {unrenderedCount > 0 && (
            <button
              type="button"
              disabled={batchSubmitting}
              onClick={() => void handleBatchRender()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 px-3.5 py-1.5 text-xs font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0 transition-colors"
            >
              {batchSubmitting ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
              ) : (
                <Film className="h-3.5 w-3.5" aria-hidden="true" />
              )}
              Render All ({unrenderedCount})
            </button>
          )}
          {clips.length > 0 && (
            confirmClearAll ? (
              <div className="inline-flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={clearingClips}
                  onClick={async () => {
                    setClearingClips(true);
                    setFeedback(null);
                    try {
                      await onDeleteAllClips(videoFilter || undefined);
                      setSelectedClipId(null);
                      setConfirmClearAll(false);
                      setFeedback({ kind: 'info', text: 'Deleted clips cleanly.' });
                    } catch (err) {
                      setFeedback({ kind: 'error', text: err instanceof Error ? err.message : 'Could not delete clips.' });
                    } finally {
                      setClearingClips(false);
                    }
                  }}
                  className="rounded-lg bg-red-600 hover:bg-red-700 px-2.5 py-1.5 text-xs font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0"
                >
                  {clearingClips ? 'Deleting...' : videoFilter ? 'Confirm delete video clips' : 'Confirm delete all'}
                </button>
                <button
                  type="button"
                  disabled={clearingClips}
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
                {videoFilter ? 'Delete Video Clips' : 'Delete All'}
              </button>
            )
          )}
        </div>
      </div>

      {feedback && (
        <div
          role={feedback.kind === 'error' ? 'alert' : 'status'}
          className={`flex items-start gap-2 rounded-lg border px-4 py-3 text-xs ${
            feedback.kind === 'error'
              ? 'border-red-300 dark:border-red-500/30 bg-red-50 dark:bg-red-500/10 text-red-800 dark:text-red-200'
              : 'border-emerald-300 dark:border-emerald-500/30 bg-emerald-50 dark:bg-emerald-500/10 text-emerald-800 dark:text-emerald-200'
          }`}
        >
          {feedback.kind === 'error' ? (
            <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" />
          ) : (
            <CheckCircle2 className="h-4 w-4 mt-0.5 shrink-0" />
          )}
          <span>{feedback.text}</span>
        </div>
      )}

      {/* Selected clip inline preview + vertical export + metadata editor */}
      {selectedClip && (
        <section
          aria-label="Clip preview and editor"
          className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] overflow-hidden"
        >
          <div className="flex items-start justify-between gap-4 px-5 py-4 border-b border-slate-200 dark:border-[#232732]">
            <div className="min-w-0">
              <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100 truncate">
                {selectedClip.title}
              </h2>
              <div className="mt-1 flex flex-wrap items-center gap-x-2 text-xs text-slate-500 dark:text-slate-400">
                <span className="font-mono tabular-nums">
                  {formatTimecode(selectedClip.start_seconds)} – {formatTimecode(selectedClip.end_seconds)}
                </span>
                <span aria-hidden="true">·</span>
                <span className="font-mono tabular-nums">
                  {formatDuration(selectedClip.duration_seconds)}
                </span>
                {selectedClip.engagement_score != null && (
                  <>
                    <span aria-hidden="true">·</span>
                    <span className="font-mono tabular-nums font-semibold text-blue-600 dark:text-blue-400">
                      Score {Math.round(selectedClip.engagement_score)}/100
                    </span>
                  </>
                )}
                {selectedClip.has_file && selectedClip.resolution && (
                  <>
                    <span aria-hidden="true">·</span>
                    <span className="font-mono tabular-nums text-emerald-600 dark:text-emerald-400">
                      {selectedClip.resolution}
                      {selectedClip.tracking_mode ? ` · ${selectedClip.tracking_mode.replace(/_/g, ' ')}` : ''}
                      {selectedClip.encoder_used ? ` (${selectedClip.encoder_used})` : ''}
                      {selectedClip.file_size_bytes ? ` · ${formatBytes(selectedClip.file_size_bytes)}` : ''}
                    </span>
                  </>
                )}
                {selectedClip.analysis_engine && !selectedClip.has_file && (
                  <>
                    <span aria-hidden="true">·</span>
                    <span>{selectedClip.analysis_engine}</span>
                  </>
                )}
              </div>
            </div>
            <button
              type="button"
              aria-label="Close clip preview"
              onClick={() => setSelectedClipId(null)}
              className="p-1.5 rounded-md text-slate-500 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-[#1F242E]"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div className="grid grid-cols-1 xl:grid-cols-12">
            {/* Left column: Preview player + Score breakdown */}
            <div className="xl:col-span-6 bg-[#0A0C10] flex flex-col justify-between">
              <div className="flex items-center justify-between gap-2 px-4 py-2.5 border-b border-slate-800/80 bg-[#0F1218]">
                <div className="inline-flex items-center gap-1 rounded-md bg-black/40 p-0.5">
                  <button
                    type="button"
                    disabled={!selectedClip.has_file}
                    onClick={() => setPreviewMode('rendered')}
                    className={`px-2.5 py-1 rounded text-xs font-medium whitespace-nowrap shrink-0 transition-colors disabled:opacity-40 disabled:cursor-not-allowed ${
                      previewMode === 'rendered'
                        ? 'bg-blue-600 text-white'
                        : 'text-slate-300 hover:text-white'
                    }`}
                  >
                    Rendered 9:16
                  </button>
                  <button
                    type="button"
                    onClick={() => setPreviewMode('source')}
                    className={`px-2.5 py-1 rounded text-xs font-medium whitespace-nowrap shrink-0 transition-colors ${
                      previewMode === 'source'
                        ? 'bg-blue-600 text-white'
                        : 'text-slate-300 hover:text-white'
                    }`}
                  >
                    Source Segment
                  </button>
                </div>

                {selectedClip.has_file && (
                  <div className="flex items-center gap-2">
                    <a
                      href={`/api/clips/${encodeURIComponent(selectedClip.id)}/download`}
                      download
                      className="inline-flex items-center gap-1 rounded-md bg-emerald-600 hover:bg-emerald-700 px-2.5 py-1 text-xs font-medium text-white whitespace-nowrap shrink-0"
                    >
                      <Download className="h-3.5 w-3.5" aria-hidden="true" />
                      Download MP4
                    </a>
                    {selectedClip.has_subtitles && (
                      <a
                        href={`/api/clips/${encodeURIComponent(selectedClip.id)}/subtitles`}
                        download
                        className="inline-flex items-center gap-1 rounded-md border border-slate-600 hover:bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200 whitespace-nowrap shrink-0"
                      >
                        <FileText className="h-3.5 w-3.5" aria-hidden="true" />
                        SRT
                      </a>
                    )}
                  </div>
                )}
              </div>

              <div className="flex-1 flex items-center justify-center p-4 min-h-[260px]">
                {previewMode === 'rendered' && selectedClip.has_file ? (
                  <video
                    key={`rendered-${selectedClip.id}-${selectedClip.rendered_at || 'v1'}`}
                    controls
                    preload="metadata"
                    src={`/api/clips/${encodeURIComponent(selectedClip.id)}/stream?v=${encodeURIComponent(selectedClip.rendered_at || '1')}`}
                    className="h-[460px] max-h-[60vh] aspect-[9/16] rounded-lg bg-black border border-slate-800"
                  />
                ) : (
                  <div className="relative w-full aspect-video rounded-md overflow-hidden bg-black">
                    <video
                      ref={sourceVideoRef}
                      key={`source-${selectedClip.video_id}-${selectedClip.id}`}
                      controls
                      preload="metadata"
                      src={`/api/videos/${encodeURIComponent(selectedClip.video_id)}/stream`}
                      className="w-full h-full object-contain bg-black"
                    />
                    {renderLayout === 'smart_crop' && (
                      <div
                        aria-hidden="true"
                        className="pointer-events-none absolute inset-y-0 border-2 border-blue-400/90 shadow-[0_0_0_9999px_rgba(0,0,0,0.45)]"
                        style={{
                          width: '31.64%',
                          left: `${(manualCropEnabled ? cropX : 0.5) * (100 - 31.64)}%`,
                        }}
                      >
                        <div className="absolute top-1.5 left-1.5 right-1.5 text-center text-[10px] font-mono text-white/95 bg-black/60 rounded px-1 py-0.5 truncate">
                          {manualCropEnabled ? `Manual ${Math.round(cropX * 100)}%` : 'Auto track'}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>

              {scoreBars.length > 0 && (
                <div className="p-4 bg-white dark:bg-[#12151B] border-t border-slate-200 dark:border-[#232732] space-y-2.5">
                  <div className="text-xs font-medium text-slate-700 dark:text-slate-300">
                    Signal Score Breakdown
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    {scoreBars.map((bar) => (
                      <div key={bar.label} className="space-y-1">
                        <div className="flex items-center justify-between text-xs text-slate-500 dark:text-slate-400">
                          <span>{bar.label}</span>
                          <span className="font-mono tabular-nums text-slate-800 dark:text-slate-200">
                            {Math.round(bar.value)}
                          </span>
                        </div>
                        <div className="h-1.5 rounded-full bg-slate-200 dark:bg-[#232732] overflow-hidden">
                          <div
                            className="h-full bg-blue-600 transition-transform origin-left"
                            style={{ transform: `scaleX(${Math.max(0, Math.min(1, bar.value / 100))})` }}
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                  {selectedClip.reason && (
                    <p className="pt-1 text-xs text-slate-500 dark:text-slate-400">
                      {selectedClip.reason}
                    </p>
                  )}
                </div>
              )}
            </div>

            {/* Right column: Vertical Export controls + Metadata form */}
            <div className="xl:col-span-6 p-5 space-y-5 border-t xl:border-t-0 xl:border-l border-slate-200 dark:border-[#232732]">
              {/* Phase 4 Vertical Export Panel */}
              <div className="rounded-lg border border-slate-200 dark:border-[#232732] bg-slate-50/70 dark:bg-[#0F1115] p-4 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-600 dark:text-slate-400">
                    Vertical Export (1080×1920 MP4)
                  </h3>
                  {selectedClip.has_file && (
                    <span className="text-xs font-medium text-emerald-600 dark:text-emerald-400">
                      Watermark-free · Ready
                    </span>
                  )}
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <label className="block space-y-1">
                    <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                      Framing layout
                    </span>
                    <select
                      value={renderLayout}
                      onChange={(e) => setRenderLayout(e.target.value as RenderLayout)}
                      disabled={isSelectedRendering}
                      className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#161920] px-2.5 py-1.5 text-xs text-slate-900 dark:text-slate-100 disabled:opacity-60"
                    >
                      <option value="smart_crop">Smart Crop 9:16 (talking head)</option>
                      <option value="blur_fit">Blur Fit 9:16 (full width)</option>
                    </select>
                  </label>

                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 sm:pt-5 text-xs text-slate-700 dark:text-slate-300">
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={burnSubtitles}
                        disabled={isSelectedRendering}
                        onChange={(e) => setBurnSubtitles(e.target.checked)}
                        className="h-3.5 w-3.5 accent-blue-600"
                      />
                      Subtitles
                    </label>
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={includeHook}
                        disabled={isSelectedRendering}
                        onChange={(e) => setIncludeHook(e.target.checked)}
                        className="h-3.5 w-3.5 accent-blue-600"
                      />
                      2s Hook
                    </label>
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={dynamicZoom}
                        disabled={isSelectedRendering}
                        onChange={(e) => setDynamicZoom(e.target.checked)}
                        className="h-3.5 w-3.5 accent-blue-600"
                      />
                      Zoom
                    </label>
                  </div>
                </div>

                {renderLayout === 'smart_crop' && (
                  <div className="rounded-md border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-3 space-y-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                      <span className="font-medium text-slate-700 dark:text-slate-300">
                        Crop Framing
                      </span>
                      <div className="inline-flex items-center gap-1 rounded-md bg-slate-100 dark:bg-[#0F1115] p-0.5 border border-slate-200 dark:border-[#232732]">
                        <button
                          type="button"
                          disabled={isSelectedRendering}
                          onClick={() => setManualCropEnabled(false)}
                          className={`px-2 py-0.5 rounded text-xs font-medium whitespace-nowrap shrink-0 transition-colors ${
                            !manualCropEnabled
                              ? 'bg-blue-600 text-white'
                              : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100'
                          }`}
                        >
                          Auto track
                        </button>
                        <button
                          type="button"
                          disabled={isSelectedRendering}
                          onClick={() => setManualCropEnabled(true)}
                          className={`px-2 py-0.5 rounded text-xs font-medium whitespace-nowrap shrink-0 transition-colors ${
                            manualCropEnabled
                              ? 'bg-blue-600 text-white'
                              : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100'
                          }`}
                        >
                          Manual
                        </button>
                      </div>
                    </div>

                    {manualCropEnabled ? (
                      <div className="space-y-1">
                        <div className="flex items-center justify-between text-xs text-slate-500 dark:text-slate-400">
                          <span>Left</span>
                          <span className="font-mono tabular-nums text-slate-800 dark:text-slate-200">
                            {Math.round(cropX * 100)}%
                          </span>
                          <span>Right</span>
                        </div>
                        <input
                          type="range"
                          min={0}
                          max={100}
                          step={1}
                          value={Math.round(cropX * 100)}
                          disabled={isSelectedRendering}
                          onChange={(e) => {
                            setCropX(Number(e.target.value) / 100);
                            if (previewMode === 'rendered') setPreviewMode('source');
                          }}
                          aria-label="Manual horizontal crop position"
                          className="w-full accent-blue-600"
                        />
                        <p className="text-[11px] text-slate-500 dark:text-slate-400">
                          Blue frame on Source Segment previews the exact 9:16 slice exported.
                        </p>
                      </div>
                    ) : (
                      <p className="text-[11px] text-slate-500 dark:text-slate-400">
                        Automatically tracks faces (with OpenCV) or main motion smoothly across the frame. Switch to Blur Fit for full-width scenes.
                      </p>
                    )}
                  </div>
                )}

                {/* Licensed Local Sound Effects */}
                <div className="rounded-md border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-3 space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="inline-flex items-center gap-1.5 font-medium text-slate-700 dark:text-slate-300">
                      <Volume2 className="h-3.5 w-3.5 text-slate-500" aria-hidden="true" />
                      Sound Effects (licensed local audio)
                    </span>
                    <div className="flex items-center gap-2">
                      <input
                        ref={sfxInputRef}
                        type="file"
                        accept=".wav,.mp3,.m4a,.ogg,.flac,.aac"
                        className="sr-only"
                        onChange={(e) => void handleUploadSfxFile(e.target.files?.[0])}
                      />
                      <button
                        type="button"
                        disabled={uploadingSfx || isSelectedRendering}
                        onClick={() => sfxInputRef.current?.click()}
                        className="inline-flex items-center gap-1 rounded border border-slate-300 dark:border-[#2A2F3D] px-2 py-0.5 text-[11px] font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1F242E] disabled:opacity-50"
                      >
                        {uploadingSfx ? (
                          <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                        ) : (
                          <Plus className="h-3 w-3" aria-hidden="true" />
                        )}
                        Add audio
                      </button>
                    </div>
                  </div>
                  <p className="text-[11px] text-slate-500 dark:text-slate-400">
                    Upload your own licensed WAV/MP3/M4A/OGG/FLAC/AAC files. Placed effects auto-duck underneath speech so voices stay clear.
                  </p>

                  {sfxAssets.length > 0 && (
                    <div className="space-y-1 max-h-28 overflow-y-auto pr-1">
                      {sfxAssets.map((asset) => (
                        <div
                          key={asset.id}
                          className="flex items-center justify-between gap-2 rounded bg-slate-50 dark:bg-[#0F1115] px-2 py-1 text-[11px]"
                        >
                          <div className="flex items-center gap-1.5 min-w-0">
                            <button
                              type="button"
                              aria-label={`Preview ${asset.name}`}
                              onClick={() => handlePreviewSfx(asset.id)}
                              className="p-0.5 rounded text-slate-600 dark:text-slate-300 hover:text-blue-600 dark:hover:text-blue-400 shrink-0"
                            >
                              <Play className="h-3 w-3" aria-hidden="true" />
                            </button>
                            <span className="truncate text-slate-800 dark:text-slate-200">{asset.name}</span>
                            {asset.duration_seconds != null && (
                              <span className="font-mono tabular-nums text-slate-400 shrink-0">
                                {asset.duration_seconds.toFixed(1)}s
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-1 shrink-0">
                            <button
                              type="button"
                              disabled={isSelectedRendering}
                              onClick={() => handlePlaceSfx(asset)}
                              className="px-1.5 py-0.5 rounded bg-blue-600 hover:bg-blue-700 text-white font-medium disabled:opacity-50"
                            >
                              + Place
                            </button>
                            <button
                              type="button"
                              disabled={isSelectedRendering}
                              aria-label={`Delete ${asset.name}`}
                              onClick={() => void handleDeleteSfxAsset(asset)}
                              className="p-0.5 rounded text-slate-400 hover:text-red-600 dark:hover:text-red-400 disabled:opacity-50"
                            >
                              <Trash2 className="h-3 w-3" aria-hidden="true" />
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  {placedSfx.length > 0 && (
                    <div className="space-y-2 pt-2 border-t border-slate-200 dark:border-[#232732]">
                      <div className="text-[11px] font-medium text-slate-600 dark:text-slate-400">
                        On this clip timeline ({placedSfx.length})
                      </div>
                      {placedSfx.map((item, idx) => {
                        const maxSec = Math.max(1, selectedClip.duration_seconds || 30);
                        return (
                          <div
                            key={`${item.asset_id}-${idx}`}
                            className="rounded border border-slate-200 dark:border-[#232732] bg-slate-50/70 dark:bg-[#0F1115] p-2 space-y-1.5 text-[11px]"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-medium text-slate-800 dark:text-slate-200 truncate">
                                {item.name || item.asset_id}
                              </span>
                              <button
                                type="button"
                                disabled={isSelectedRendering}
                                aria-label={`Remove sound effect ${item.name || item.asset_id}`}
                                onClick={() => setPlacedSfx((prev) => prev.filter((_, i) => i !== idx))}
                                className="text-slate-400 hover:text-red-600 dark:hover:text-red-400"
                              >
                                <X className="h-3 w-3" aria-hidden="true" />
                              </button>
                            </div>
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                              <label className="space-y-0.5">
                                <div className="flex items-center justify-between text-slate-500 dark:text-slate-400">
                                  <span>Start (s)</span>
                                  <span className="font-mono tabular-nums text-slate-800 dark:text-slate-200">
                                    {item.start_seconds.toFixed(1)}s
                                  </span>
                                </div>
                                <input
                                  type="range"
                                  min={0}
                                  max={Number(maxSec.toFixed(1))}
                                  step={0.1}
                                  value={Math.min(maxSec, item.start_seconds)}
                                  disabled={isSelectedRendering}
                                  onChange={(e) => {
                                    const val = Number(e.target.value);
                                    setPlacedSfx((prev) =>
                                      prev.map((row, i) => (i === idx ? { ...row, start_seconds: val } : row))
                                    );
                                  }}
                                  className="w-full accent-blue-600"
                                />
                              </label>
                              <label className="space-y-0.5">
                                <div className="flex items-center justify-between text-slate-500 dark:text-slate-400">
                                  <span>Volume</span>
                                  <span className="font-mono tabular-nums text-slate-800 dark:text-slate-200">
                                    {Math.round(item.volume * 100)}%
                                  </span>
                                </div>
                                <input
                                  type="range"
                                  min={0}
                                  max={150}
                                  step={5}
                                  value={Math.round(item.volume * 100)}
                                  disabled={isSelectedRendering}
                                  onChange={(e) => {
                                    const val = Number(e.target.value) / 100;
                                    setPlacedSfx((prev) =>
                                      prev.map((row, i) => (i === idx ? { ...row, volume: val } : row))
                                    );
                                  }}
                                  className="w-full accent-blue-600"
                                />
                              </label>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                {isSelectedRendering && (
                  <div className="space-y-1.5 pt-1">
                    <div className="flex items-center justify-between gap-2 text-xs text-blue-700 dark:text-blue-300">
                      <span className="inline-flex items-center gap-1.5 truncate">
                        <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" aria-hidden="true" />
                        {selectedActiveJob?.stage || 'Rendering 1080×1920 MP4...'}
                      </span>
                      <span className="font-mono tabular-nums shrink-0">
                        {Math.round(selectedActiveJob?.progress_percent ?? 5)}%
                      </span>
                    </div>
                    <div className="h-1.5 rounded-full bg-slate-200 dark:bg-[#232732] overflow-hidden">
                      <div
                        className="h-full bg-blue-600 transition-transform origin-left duration-200"
                        style={{
                          transform: `scaleX(${Math.max(0.05, (selectedActiveJob?.progress_percent ?? 5) / 100)})`,
                        }}
                      />
                    </div>
                  </div>
                )}

                {selectedClip.render_error && !isSelectedRendering && (
                  <div
                    role="alert"
                    className="flex items-start gap-2 rounded-md border border-red-300 dark:border-red-500/30 bg-red-50 dark:bg-red-500/10 px-3 py-2 text-xs text-red-800 dark:text-red-200"
                  >
                    <AlertCircle className="h-3.5 w-3.5 mt-0.5 shrink-0" aria-hidden="true" />
                    <span className="break-words">{selectedClip.render_error}</span>
                  </div>
                )}

                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <button
                    type="button"
                    disabled={isSelectedRendering}
                    onClick={() => void handleRenderSingle()}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 px-3.5 py-2 text-xs font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0"
                  >
                    {isSelectedRendering ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                    ) : selectedClip.has_file ? (
                      <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                    ) : (
                      <Film className="h-3.5 w-3.5" aria-hidden="true" />
                    )}
                    {isSelectedRendering
                      ? 'Rendering...'
                      : selectedClip.has_file
                        ? 'Re-render 9:16 MP4'
                        : 'Render 9:16 MP4'}
                  </button>
                  {selectedClip.has_file && (
                    <span className="text-xs text-slate-500 dark:text-slate-400">
                      Save hook/title edits below before re-rendering to burn updated text.
                    </span>
                  )}
                </div>
              </div>

              {/* Pre-export 6-check quality report */}
              {selectedClip.quality_report && (
                <div
                  className={`rounded-lg border p-3.5 space-y-2.5 ${
                    selectedClip.needs_manual_review
                      ? 'border-amber-300 dark:border-amber-500/40 bg-amber-50/70 dark:bg-amber-500/10'
                      : 'border-emerald-300 dark:border-emerald-500/30 bg-emerald-50/50 dark:bg-emerald-500/10'
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="font-semibold text-slate-900 dark:text-slate-100">
                      Quality Checks {selectedClip.needs_manual_review ? '· Manual Review Flagged' : '· All Clear'}
                    </span>
                    <span className="font-mono tabular-nums text-[11px] text-slate-600 dark:text-slate-300">
                      {selectedClip.quality_report.summary}
                    </span>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
                    {selectedClip.quality_report.checks.map((chk) => (
                      <div
                        key={chk.key}
                        title={chk.detail}
                        className="flex items-start gap-2 rounded-md bg-white/80 dark:bg-[#0F1115]/80 border border-slate-200/80 dark:border-[#232732] px-2.5 py-1.5 text-[11px]"
                      >
                        {chk.status === 'pass' ? (
                          <CheckCircle2 className="h-3.5 w-3.5 mt-0.5 text-emerald-600 dark:text-emerald-400 shrink-0" aria-hidden="true" />
                        ) : (
                          <AlertCircle
                            className={`h-3.5 w-3.5 mt-0.5 shrink-0 ${
                              chk.status === 'fail'
                                ? 'text-red-600 dark:text-red-400'
                                : 'text-amber-600 dark:text-amber-400'
                            }`}
                            aria-hidden="true"
                          />
                        )}
                        <div className="min-w-0">
                          <div className="font-medium text-slate-900 dark:text-slate-100">
                            {chk.label}
                          </div>
                          <div className="text-slate-500 dark:text-slate-400 leading-snug">
                            {chk.detail}
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Metadata form */}
              <form onSubmit={handleSaveMetadata} className="space-y-4">
                <label className="block space-y-1.5">
                  <span className="text-xs font-medium text-slate-600 dark:text-slate-400">Title</span>
                  <input
                    type="text"
                    value={editTitle}
                    onChange={(e) => setEditTitle(e.target.value)}
                    className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 text-sm text-slate-900 dark:text-slate-100"
                  />
                </label>

                <div className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <label
                      htmlFor={`clip-hook-${selectedClip.id}`}
                      className="text-xs font-medium text-slate-600 dark:text-slate-400"
                    >
                      Opening hook overlay (0–2s)
                    </label>
                    <button
                      type="button"
                      disabled={suggestingHooks}
                      onClick={() => void handleSuggestHooksClick()}
                      className="text-xs font-medium text-blue-600 dark:text-blue-400 hover:underline disabled:opacity-50"
                    >
                      {suggestingHooks ? 'Suggesting...' : 'Suggest 3 from transcript'}
                    </button>
                  </div>
                  <input
                    id={`clip-hook-${selectedClip.id}`}
                    type="text"
                    value={editHook}
                    onChange={(e) => setEditHook(e.target.value)}
                    placeholder="Short line shown from 0 to 2 seconds (or pick an option below)"
                    className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 text-sm text-slate-900 dark:text-slate-100"
                  />
                  {hookOptions.length > 0 && (
                    <div className="space-y-1.5">
                      <div className="text-[11px] text-slate-500 dark:text-slate-400">
                        Pick a hook extracted from this clip’s transcript:
                      </div>
                      <div className="flex flex-col gap-1.5">
                        {hookOptions.map((opt, i) => {
                          const isChosen = editHook.trim().toLowerCase() === opt.trim().toLowerCase();
                          return (
                            <button
                              key={`${i}-${opt}`}
                              type="button"
                              onClick={() => setEditHook(opt)}
                              className={`text-left rounded-md border px-2.5 py-1.5 text-xs transition-colors ${
                                isChosen
                                  ? 'border-blue-600 dark:border-blue-500 bg-blue-50 dark:bg-blue-500/15 text-blue-800 dark:text-blue-200 font-medium'
                                  : 'border-slate-200 dark:border-[#2A2F3D] bg-slate-50 dark:bg-[#0F1115] text-slate-700 dark:text-slate-300 hover:border-slate-400 dark:hover:border-slate-500'
                              }`}
                            >
                              {i + 1}. {opt}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>

                <label className="block space-y-1.5">
                  <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                    Description
                  </span>
                  <textarea
                    rows={3}
                    value={editDescription}
                    onChange={(e) => setEditDescription(e.target.value)}
                    className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 text-sm text-slate-900 dark:text-slate-100"
                  />
                </label>

                <label className="block space-y-1.5">
                  <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                    Hashtags
                  </span>
                  <input
                    type="text"
                    value={editTags}
                    onChange={(e) => setEditTags(e.target.value)}
                    placeholder="#shorts #podcast #hinglish"
                    className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 font-mono text-xs text-slate-900 dark:text-slate-100"
                  />
                </label>

                <label className="block space-y-1.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                      Subtitle text (burned inside safe area)
                    </span>
                    <span className="text-[11px] font-mono tabular-nums text-slate-500 dark:text-slate-400">
                      {selectedClip.transcript_words && selectedClip.transcript_words.length > 0
                        ? `Word-synced · ${selectedClip.transcript_words.length} words`
                        : editTranscript.trim()
                          ? 'Estimated timing (run faster-whisper for exact sync)'
                          : 'No captions yet'}
                    </span>
                  </div>
                  <textarea
                    rows={3}
                    value={editTranscript}
                    onChange={(e) => setEditTranscript(e.target.value)}
                    placeholder="Edit or paste subtitle text to burn into the exported 9:16 clip..."
                    className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 text-xs text-slate-900 dark:text-slate-100 leading-relaxed"
                  />
                  {selectedClip.transcript_words && selectedClip.transcript_words.length > 0 && (
                    <p className="text-[11px] text-slate-500 dark:text-slate-400">
                      Keep the same word count when fixing spelling to preserve exact per-word highlight timing.
                    </p>
                  )}
                </label>

                <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-slate-200 dark:border-[#232732]">
                  <button
                    type="submit"
                    disabled={saving}
                    className="rounded-lg bg-slate-900 dark:bg-slate-100 hover:bg-slate-800 dark:hover:bg-white px-4 py-2 text-xs font-medium text-white dark:text-slate-900 disabled:opacity-50 whitespace-nowrap shrink-0"
                  >
                    {saving ? 'Saving...' : 'Save Metadata'}
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleToggleApprove(selectedClip)}
                    className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-2 text-xs font-medium whitespace-nowrap shrink-0 ${
                      selectedClip.status === 'approved'
                        ? 'border-emerald-300 dark:border-emerald-500/40 bg-emerald-50 dark:bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                        : 'border-slate-300 dark:border-[#2F3545] text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1F242E]'
                    }`}
                  >
                    <Check className="h-3.5 w-3.5" aria-hidden="true" />
                    {selectedClip.status === 'approved' ? 'Approved' : 'Approve Clip'}
                  </button>
                  {selectedClip.has_file && onScheduleClip && (
                    <button
                      type="button"
                      onClick={() => onScheduleClip(selectedClip.id)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-blue-300 dark:border-blue-500/40 bg-blue-50 dark:bg-blue-500/10 px-3 py-2 text-xs font-medium text-blue-700 dark:text-blue-300 hover:bg-blue-100 dark:hover:bg-blue-500/20 whitespace-nowrap shrink-0"
                    >
                      <CalendarPlus className="h-3.5 w-3.5" aria-hidden="true" />
                      Schedule
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={async () => {
                      const id = selectedClip.id;
                      setSelectedClipId(null);
                      await onDeleteClip(id);
                    }}
                    className="ml-auto inline-flex items-center gap-1.5 rounded-lg px-2.5 py-2 text-xs font-medium text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-500/10 whitespace-nowrap shrink-0"
                  >
                    <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                    Delete
                  </button>
                </div>
              </form>
            </div>
          </div>
        </section>
      )}

      {loading ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4 animate-pulse">
          {[0, 1, 2].map((i) => (
            <div key={i} className="h-36 rounded-xl bg-slate-200 dark:bg-[#161920]" />
          ))}
        </div>
      ) : filtered.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 dark:border-[#2A2F3D] bg-white/60 dark:bg-[#161920]/60 px-6 py-12 text-center space-y-4">
          <Scissors className="mx-auto h-8 w-8 text-slate-400 dark:text-slate-500" aria-hidden="true" />
          <div className="space-y-1.5">
            <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
              {clips.length > 0 ? 'No clips match your filters' : 'No highlight clips detected yet'}
            </h2>
            <p className="mx-auto max-w-lg text-sm text-slate-500 dark:text-slate-400">
              {clips.length > 0
                ? 'Try clearing your search or duration filter.'
                : 'Select a prepared source video to run highlight detection (talking-head weights, Hinglish Whisper on CUDA + Ollama llama3.2:3b locally, and audio/scene energy in preview).'}
            </p>
          </div>
          <div className="flex flex-wrap items-center justify-center gap-3 pt-1">
            {readyVideos.length > 0 ? (
              readyVideos.slice(0, 2).map((rv) => (
                <button
                  key={rv.id}
                  type="button"
                  disabled={analyzingId !== null}
                  onClick={() => void handleQuickAnalyze(rv.id)}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 px-4 py-2 text-xs font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0"
                >
                  {analyzingId === rv.id ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Scissors className="h-3.5 w-3.5" />
                  )}
                  Analyze “{rv.title.slice(0, 24)}”
                </button>
              ))
            ) : (
              <button
                type="button"
                onClick={onGoToLibrary}
                className="rounded-lg bg-blue-600 hover:bg-blue-700 px-4 py-2 text-xs font-medium text-white whitespace-nowrap shrink-0"
              >
                Open Source Library ({readyVideoCount} ready)
              </button>
            )}
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {filtered.map((clip, rank) => {
            const isSelected = selectedClipId === clip.id;
            const renderJob = activeRenderJobByClip.get(clip.id);
            const isCardRendering = Boolean(renderJob || clip.status === 'rendering');
            return (
              <div
                key={clip.id}
                role="button"
                tabIndex={0}
                onClick={() => setSelectedClipId(clip.id)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    setSelectedClipId(clip.id);
                  }
                }}
                className={`cursor-pointer text-left rounded-xl border bg-white dark:bg-[#161920] p-4 flex flex-col justify-between gap-3 transition-colors ${
                  isSelected
                    ? 'border-blue-600 dark:border-blue-500'
                    : 'border-slate-200 dark:border-[#232732] hover:border-slate-300 dark:hover:border-[#343B4D]'
                }`}
              >
                <div className="flex gap-3 w-full">
                  {clip.has_thumbnail && (
                    <img
                      src={`/api/clips/${encodeURIComponent(clip.id)}/thumbnail?v=${encodeURIComponent(clip.rendered_at || '1')}`}
                      alt=""
                      loading="lazy"
                      className="w-16 aspect-[9/16] rounded-md object-cover bg-slate-900 shrink-0 border border-slate-200 dark:border-[#232732]"
                    />
                  )}
                  <div className="space-y-1.5 min-w-0 flex-1">
                    <div className="flex items-center justify-between gap-2 text-xs">
                      <span className="font-mono tabular-nums text-slate-500 dark:text-slate-400">
                        #{rank + 1} · {formatTimecode(clip.start_seconds)}–{formatTimecode(clip.end_seconds)}
                      </span>
                      {clip.engagement_score != null && (
                        <span className="font-mono tabular-nums font-semibold text-blue-600 dark:text-blue-400 shrink-0">
                          {Math.round(clip.engagement_score)}/100
                        </span>
                      )}
                    </div>
                    <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100 line-clamp-2">
                      {clip.title}
                    </h3>
                    {clip.reason && (
                      <p className="text-xs text-slate-500 dark:text-slate-400 line-clamp-2">
                        {clip.reason}
                      </p>
                    )}
                    {clip.render_error && !isCardRendering && (
                      <p className="text-xs text-red-600 dark:text-red-400 line-clamp-1">
                        Render failed — open to retry
                      </p>
                    )}
                  </div>
                </div>

                <div className="flex items-center justify-between gap-2 pt-2.5 border-t border-slate-100 dark:border-[#202430] text-xs w-full">
                  {isCardRendering ? (
                    <span className="inline-flex items-center gap-1.5 text-blue-600 dark:text-blue-400 font-medium font-mono tabular-nums">
                      <Loader2 className="h-3 w-3 animate-spin shrink-0" aria-hidden="true" />
                      Rendering {Math.round(renderJob?.progress_percent ?? 5)}%
                    </span>
                  ) : clip.has_file ? (
                    <span
                      className={`font-medium font-mono tabular-nums truncate ${
                        clip.needs_manual_review
                          ? 'text-amber-600 dark:text-amber-400'
                          : 'text-emerald-600 dark:text-emerald-400'
                      }`}
                    >
                      {clip.needs_manual_review ? 'Review' : '9:16 Ready'} · {formatDuration(clip.duration_seconds)}
                      {clip.file_size_bytes ? ` · ${formatBytes(clip.file_size_bytes)}` : ''}
                    </span>
                  ) : (
                    <span
                      className={
                        clip.status === 'approved'
                          ? 'text-emerald-600 dark:text-emerald-400 font-medium'
                          : 'text-slate-500 dark:text-slate-400'
                      }
                    >
                      {clip.status === 'approved' ? 'Approved' : 'Draft'} · {formatDuration(clip.duration_seconds)}
                    </span>
                  )}
                  <div className="flex items-center gap-2 shrink-0">
                    <button
                      type="button"
                      aria-label={`Delete clip ${clip.title}`}
                      onClick={async (e) => {
                        e.stopPropagation();
                        try {
                          if (selectedClipId === clip.id) setSelectedClipId(null);
                          await onDeleteClip(clip.id);
                        } catch (err) {
                          setFeedback({
                            kind: 'error',
                            text: err instanceof Error ? err.message : 'Could not delete clip.',
                          });
                        }
                      }}
                      className="p-1 rounded text-slate-400 hover:text-red-600 dark:hover:text-red-400 hover:bg-red-50 dark:hover:bg-red-500/10"
                    >
                      <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                    <span className="inline-flex items-center gap-1 font-medium text-blue-600 dark:text-blue-400">
                      <Play className="h-3 w-3" aria-hidden="true" />
                      {clip.has_file ? 'Watch' : 'Preview'}
                    </span>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
