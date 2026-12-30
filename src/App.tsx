import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertCircle, Loader2, Menu, Moon, Sun } from 'lucide-react';
import { api } from './api/client';
import { ClipsView } from './components/ClipsView';
import { IngestPanel } from './components/IngestPanel';
import { JobsView } from './components/JobsView';
import { LibrarySection } from './components/LibrarySection';
import { PublishingView } from './components/PublishingView';
import { SettingsView } from './components/SettingsView';
import { Sidebar } from './components/Sidebar';
import { VideoPreviewPane } from './components/VideoPreviewPane';
import type {
  AppSettings,
  ClipItem,
  ClipRenderOptions,
  ClipSoundEffect,
  JobItem,
  NavSection,
  PublishingOverview,
  SoundEffectAsset,
  SystemCapabilities,
  VideoItem,
} from './types/clipagent';

const SECTION_TITLES: Record<NavSection, string> = {
  library: 'Ingest & Library',
  jobs: 'Processing Queue',
  clips: 'Clips Gallery',
  publishing: 'Publish & Calendar',
  settings: 'System & Settings',
};

export default function App() {
  const [darkMode, setDarkMode] = useState(true);
  const [section, setSection] = useState<NavSection>('library');
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const [capabilities, setCapabilities] = useState<SystemCapabilities | null>(null);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [videos, setVideos] = useState<VideoItem[]>([]);
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [clips, setClips] = useState<ClipItem[]>([]);
  const [sfxAssets, setSfxAssets] = useState<SoundEffectAsset[]>([]);
  const [publishing, setPublishing] = useState<PublishingOverview | null>(null);

  const [loadingVideos, setLoadingVideos] = useState(true);
  const [loadingJobs, setLoadingJobs] = useState(true);
  const [loadingClips, setLoadingClips] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [selectedVideoId, setSelectedVideoId] = useState<string | null>(null);
  const [scheduleClipId, setScheduleClipId] = useState<string | null>(null);
  const ingestAnchorRef = useRef<HTMLDivElement>(null);

  // Apply Tailwind v4 dark class to <html>
  useEffect(() => {
    document.documentElement.classList.toggle('dark', darkMode);
  }, [darkMode]);

  const loadVideos = useCallback(async (q = search, st = statusFilter) => {
    try {
      const res = await api.listVideos({ search: q, status: st });
      setVideos(res.videos);
      setLoadError(null);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Unable to load video library.');
    } finally {
      setLoadingVideos(false);
    }
  }, [search, statusFilter]);

  const loadJobs = useCallback(async () => {
    try {
      const res = await api.listJobs();
      setJobs(res.jobs);
    } catch {
      // ignore transient poll errors
    } finally {
      setLoadingJobs(false);
    }
  }, []);

  const loadClips = useCallback(async () => {
    try {
      const res = await api.listClips();
      setClips(res.clips);
    } catch {
      // ignore transient error
    } finally {
      setLoadingClips(false);
    }
  }, []);

  const loadCapabilities = useCallback(async () => {
    try {
      setCapabilities(await api.getCapabilities());
    } catch {
      // ignore
    }
  }, []);

  const loadPublishing = useCallback(async () => {
    try {
      setPublishing(await api.getPublishingOverview());
    } catch {
      // ignore
    }
  }, []);

  const loadSfx = useCallback(async () => {
    try {
      const res = await api.listSfx();
      setSfxAssets(res.sfx);
    } catch {
      // ignore transient error
    }
  }, []);

  const loadStaticData = useCallback(async () => {
    const [capRes, setRes, pubRes] = await Promise.allSettled([
      api.getCapabilities(),
      api.getSettings(),
      api.getPublishingOverview(),
    ]);
    if (capRes.status === 'fulfilled') setCapabilities(capRes.value);
    if (setRes.status === 'fulfilled') setSettings(setRes.value);
    if (pubRes.status === 'fulfilled') setPublishing(pubRes.value);
  }, []);

  useEffect(() => {
    void loadStaticData();
    void loadJobs();
    void loadClips();
    void loadSfx();
  }, [loadStaticData, loadJobs, loadClips, loadSfx]);

  useEffect(() => {
    const timer = setTimeout(() => {
      void loadVideos(search, statusFilter);
    }, 120);
    return () => clearTimeout(timer);
  }, [search, statusFilter, loadVideos]);

  const activeJobs = useMemo(
    () => jobs.filter((j) => j.status === 'queued' || j.status === 'running'),
    [jobs]
  );

  // Poll strictly when there are active jobs in flight
  useEffect(() => {
    if (activeJobs.length === 0) return;
    const interval = setInterval(() => {
      void loadJobs();
      void loadVideos(search, statusFilter);
      void loadClips();
    }, 1200);
    return () => clearInterval(interval);
  }, [activeJobs.length, loadJobs, loadVideos, loadClips, search, statusFilter]);

  const selectedVideo = useMemo(
    () => videos.find((v) => v.id === selectedVideoId) ?? null,
    [videos, selectedVideoId]
  );

  const readyVideoCount = useMemo(
    () => videos.filter((v) => v.status === 'ready').length,
    [videos]
  );

  const handleIngested = (video: VideoItem, job: JobItem) => {
    setVideos((prev) => [video, ...prev.filter((v) => v.id !== video.id)]);
    setJobs((prev) => [job, ...prev.filter((j) => j.id !== job.id)]);
    setSelectedVideoId(video.id);
    setTimeout(() => {
      void loadJobs();
      void loadVideos(search, statusFilter);
    }, 600);
  };

  const handleRetryJob = async (jobId: string) => {
    await api.retryJob(jobId);
    await Promise.all([loadJobs(), loadVideos(search, statusFilter)]);
  };

  const handleCancelJob = async (jobId: string) => {
    await api.cancelJob(jobId);
    await Promise.all([loadJobs(), loadVideos(search, statusFilter)]);
  };

  const handleDeleteJob = async (jobId: string) => {
    await api.deleteJob(jobId);
    setJobs((prev) => prev.filter((j) => j.id !== jobId));
  };

  const handleClearFinishedJobs = async () => {
    await api.clearFinishedJobs();
    setJobs((prev) => prev.filter((j) => j.status === 'queued' || j.status === 'running'));
  };

  const handleReprocessVideo = async (videoId: string) => {
    const { job } = await api.reprocessVideo(videoId);
    setJobs((prev) => [job, ...prev]);
    await loadVideos(search, statusFilter);
  };

  const handleDeleteVideo = async (videoId: string) => {
    await api.deleteVideo(videoId);
    setSelectedVideoId((prev) => (prev === videoId ? null : prev));
    await Promise.all([loadVideos(search, statusFilter), loadJobs(), loadClips()]);
  };

  const handleClearFinishedVideos = async () => {
    await api.clearFinishedVideos();
    setSelectedVideoId((prev) => {
      const stillActive = videos.find((v) => v.id === prev && (v.status === 'queued' || v.status === 'processing'));
      return stillActive ? prev : null;
    });
    await Promise.all([loadVideos(search, statusFilter), loadJobs(), loadClips()]);
  };

  const handleRunAnalysis = async (videoId: string) => {
    const { job } = await api.triggerAnalysis(videoId);
    setJobs((prev) => [job, ...prev]);
    setTimeout(() => {
      void loadJobs();
      void loadClips();
    }, 800);
  };

  const handleUpdateClip = async (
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
  ) => {
    const { clip } = await api.updateClip(clipId, patch);
    setClips((prev) => prev.map((c) => (c.id === clipId ? clip : c)));
  };

  const handleUploadSfx = async (file: File, name?: string) => {
    const { sfx } = await api.uploadSfx(file, name);
    setSfxAssets((prev) => [sfx, ...prev.filter((a) => a.id !== sfx.id)]);
    return sfx;
  };

  const handleDeleteSfx = async (assetId: string) => {
    await api.deleteSfx(assetId);
    setSfxAssets((prev) => prev.filter((a) => a.id !== assetId));
    setClips((prev) =>
      prev.map((c) => ({
        ...c,
        sound_effects: (c.sound_effects || []).filter((item) => item.asset_id !== assetId),
      }))
    );
  };

  const handleSuggestHooks = async (clipId: string, transcriptExcerpt?: string) => {
    const result = await api.suggestHooks(clipId, transcriptExcerpt);
    if (result.hook_options.length > 0) {
      setClips((prev) =>
        prev.map((c) => (c.id === clipId ? { ...c, hook_options: result.hook_options } : c))
      );
    }
    return result;
  };

  const handleDeleteClip = async (clipId: string) => {
    await api.deleteClip(clipId);
    setClips((prev) => prev.filter((c) => c.id !== clipId));
  };

  const handleDeleteAllClips = async (videoId?: string) => {
    await api.deleteAllClips(videoId);
    setClips((prev) => (videoId ? prev.filter((c) => c.video_id !== videoId) : []));
  };

  const handleRenderClip = async (clipId: string, opts: ClipRenderOptions) => {
    const { job } = await api.renderClip(clipId, opts);
    setJobs((prev) => [job, ...prev.filter((j) => j.id !== job.id)]);
    setTimeout(() => {
      void loadJobs();
      void loadClips();
    }, 600);
  };

  const handleRenderBatch = async (videoId: string, opts: ClipRenderOptions) => {
    const { jobs: queuedJobs } = await api.renderBatchClips(videoId, opts);
    if (queuedJobs.length > 0) {
      const queuedIds = new Set(queuedJobs.map((j) => j.id));
      setJobs((prev) => [...queuedJobs, ...prev.filter((j) => !queuedIds.has(j.id))]);
      setTimeout(() => {
        void loadJobs();
        void loadClips();
      }, 600);
    }
  };

  const handleUpdateSettings = async (patch: Partial<AppSettings>) => {
    const updated = await api.updateSettings(patch);
    setSettings(updated);
    const pub = await api.getPublishingOverview();
    setPublishing(pub);
  };

  const jumpToIngest = () => {
    setSection('library');
    setTimeout(() => {
      ingestAnchorRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 50);
  };

  return (
    <div className="min-h-screen flex bg-[#F8F9FB] dark:bg-[#0F1115] text-slate-900 dark:text-slate-100">
      <Sidebar
        active={section}
        onSelect={setSection}
        activeJobCount={activeJobs.length}
        videoCount={videos.length}
        clipCount={clips.length}
        runtimeLabel={capabilities?.runtime || 'preview-node-bridge'}
        mobileOpen={mobileMenuOpen}
        onCloseMobile={() => setMobileMenuOpen(false)}
      />

      <div className="flex-1 min-w-0 flex flex-col">
        {/* Clean single-row Top Bar */}
        <header className="sticky top-0 z-30 h-14 flex items-center justify-between gap-4 px-4 sm:px-6 lg:px-8 border-b border-slate-200 dark:border-[#232732] bg-white/95 dark:bg-[#0F1115]/95 backdrop-blur-sm">
          <div className="flex items-center gap-3 min-w-0">
            <button
              type="button"
              onClick={() => setMobileMenuOpen(true)}
              aria-label="Open navigation menu"
              className="lg:hidden p-2 -ml-2 rounded-md text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1B1F28]"
            >
              <Menu className="h-5 w-5" />
            </button>
            <div className="flex items-center gap-2 text-sm min-w-0">
              <span className="hidden sm:inline text-slate-500 dark:text-slate-400 whitespace-nowrap">
                Workspace
              </span>
              <span className="hidden sm:inline text-slate-300 dark:text-slate-600">/</span>
              <span className="font-medium text-slate-900 dark:text-slate-100 truncate">
                {SECTION_TITLES[section]}
              </span>
            </div>
          </div>

          <div className="flex items-center gap-2.5 shrink-0">
            <button
              type="button"
              onClick={() => setDarkMode((prev) => !prev)}
              aria-label={darkMode ? 'Switch to light theme' : 'Switch to dark theme'}
              className="p-2 rounded-lg border border-slate-200 dark:border-[#232732] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1B1F28] transition-colors"
            >
              {darkMode ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
            <button
              type="button"
              onClick={jumpToIngest}
              className="rounded-lg bg-blue-600 hover:bg-blue-700 px-3.5 py-2 text-xs font-medium text-white whitespace-nowrap shrink-0 transition-colors"
            >
              Add Video
            </button>
          </div>
        </header>

        <main className="flex-1 w-full max-w-[1280px] mx-auto px-4 sm:px-6 lg:px-8 py-6 space-y-6">
          {loadError && (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-lg border border-red-300 dark:border-red-500/30 bg-red-50 dark:bg-red-500/10 px-4 py-3 text-sm text-red-800 dark:text-red-200"
            >
              <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" aria-hidden="true" />
              <span>{loadError}</span>
            </div>
          )}

          {/* Active background processing banner */}
          {activeJobs.length > 0 && section === 'library' && (
            <div className="rounded-xl border border-blue-200 dark:border-blue-500/30 bg-blue-50/80 dark:bg-blue-500/10 px-4 py-3 space-y-2">
              <div className="flex items-center justify-between gap-4 text-xs">
                <span className="inline-flex items-center gap-2 font-medium text-blue-900 dark:text-blue-200">
                  <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" aria-hidden="true" />
                  {activeJobs[0].stage} — {activeJobs[0].video_title || 'Processing video'}
                </span>
                <button
                  type="button"
                  onClick={() => setSection('jobs')}
                  className="font-mono tabular-nums font-medium text-blue-700 dark:text-blue-300 hover:underline whitespace-nowrap shrink-0"
                >
                  {Math.round(activeJobs[0].progress_percent)}% · View queue
                </button>
              </div>
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-blue-200/70 dark:bg-blue-900/40">
                <div
                  className="h-full bg-blue-600 transition-transform origin-left duration-200"
                  style={{ transform: `scaleX(${Math.max(0.03, activeJobs[0].progress_percent / 100)})` }}
                />
              </div>
            </div>
          )}

          {section === 'library' && (
            <div className="space-y-6">
              <div>
                <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-slate-100">
                  Video Ingest & Library
                </h1>
                <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
                  Retrieve YouTube videos or upload local recordings to inspect streams, render thumbnails, and split 16 kHz audio chunks for long-form analysis.
                </p>
              </div>

              <div ref={ingestAnchorRef}>
                <IngestPanel
                  defaultDuration={settings?.default_clip_duration || 30}
                  defaultChunkMinutes={settings?.chunk_minutes || 15}
                  ytDlpAvailable={Boolean(capabilities?.tools.yt_dlp.available)}
                  onIngested={handleIngested}
                  onOpenSettings={() => setSection('settings')}
                />
              </div>

              {selectedVideo && (
                <VideoPreviewPane
                  video={selectedVideo}
                  onClose={() => setSelectedVideoId(null)}
                  onAnalyze={handleRunAnalysis}
                  onReprocess={handleReprocessVideo}
                  onDelete={handleDeleteVideo}
                />
              )}

              <LibrarySection
                videos={videos}
                loading={loadingVideos}
                search={search}
                onSearchChange={setSearch}
                statusFilter={statusFilter}
                onStatusFilterChange={setStatusFilter}
                selectedId={selectedVideoId}
                onSelect={(video) => setSelectedVideoId(video.id)}
                onDelete={handleDeleteVideo}
                onClearFinished={handleClearFinishedVideos}
              />
            </div>
          )}

          {section === 'jobs' && (
            <JobsView
              jobs={jobs}
              loading={loadingJobs}
              onRefresh={() => void loadJobs()}
              onRetry={handleRetryJob}
              onCancel={handleCancelJob}
              onDelete={handleDeleteJob}
              onClearFinished={handleClearFinishedJobs}
              onOpenVideo={(vid) => {
                setSelectedVideoId(vid);
                setSection('library');
              }}
            />
          )}

          {section === 'clips' && (
            <ClipsView
              clips={clips}
              sfxAssets={sfxAssets}
              videos={videos}
              jobs={jobs}
              settings={settings}
              readyVideoCount={readyVideoCount}
              loading={loadingClips}
              onGoToLibrary={() => setSection('library')}
              onRunAnalysis={handleRunAnalysis}
              onRenderClip={handleRenderClip}
              onRenderBatch={handleRenderBatch}
              onUpdateClip={handleUpdateClip}
              onSuggestHooks={handleSuggestHooks}
              onUploadSfx={handleUploadSfx}
              onDeleteSfx={handleDeleteSfx}
              onDeleteClip={handleDeleteClip}
              onDeleteAllClips={handleDeleteAllClips}
              onScheduleClip={(clipId) => {
                setScheduleClipId(clipId);
                setSection('publishing');
              }}
            />
          )}

          {section === 'publishing' && (
            <PublishingView
              settings={settings}
              overview={publishing}
              clips={clips}
              preselectedClipId={scheduleClipId}
              onClearPreselectedClip={() => setScheduleClipId(null)}
              onUpdateSettings={handleUpdateSettings}
              onRefreshOverview={loadPublishing}
            />
          )}

          {section === 'settings' && (
            <SettingsView
              capabilities={capabilities}
              settings={settings}
              onRefreshCapabilities={() => void loadCapabilities()}
              onUpdateSettings={handleUpdateSettings}
            />
          )}
        </main>
      </div>
    </div>
  );
}
