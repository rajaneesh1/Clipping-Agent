import { useEffect, useState, type FormEvent } from 'react';
import { Check, CheckCircle2, Copy, HardDrive, RefreshCw, Trash2, XCircle } from 'lucide-react';
import { api } from '../api/client';
import type {
  AppSettings,
  ClipDuration,
  StorageBreakdown,
  SystemCapabilities,
} from '../types/clipagent';
import { formatBytes } from '../utils/format';

interface SettingsViewProps {
  capabilities: SystemCapabilities | null;
  settings: AppSettings | null;
  onRefreshCapabilities: () => void;
  onUpdateSettings: (patch: Partial<AppSettings>) => Promise<void>;
}

const WINDOWS_SETUP_CMD = `cd ClipAgentAI
py -3.11 -m venv .venv
.\\.venv\\Scripts\\Activate.ps1
pip install -r backend\\requirements.txt
winget install Gyan.FFmpeg
uvicorn backend.main:app --host 127.0.0.1 --port 8000`;

export function SettingsView({
  capabilities,
  settings,
  onRefreshCapabilities,
  onUpdateSettings,
}: SettingsViewProps) {
  const [draft, setDraft] = useState<AppSettings | null>(settings);
  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [storage, setStorage] = useState<StorageBreakdown | null>(null);
  const [cleaning, setCleaning] = useState(false);
  const [cleanupNote, setCleanupNote] = useState<string | null>(null);

  useEffect(() => {
    setDraft(settings);
  }, [settings]);

  useEffect(() => {
    let active = true;
    void api
      .getStorage()
      .then((res) => {
        if (active) setStorage(res);
      })
      .catch(() => {
        // ignore transient error
      });
    return () => {
      active = false;
    };
  }, []);

  const handleCleanupChunks = async () => {
    setCleaning(true);
    setCleanupNote(null);
    try {
      const res = await api.cleanupTempChunks();
      setStorage(res.storage);
      setCleanupNote(
        res.removed_files > 0
          ? `Removed ${res.removed_files} temp file(s) and reclaimed ${formatBytes(res.reclaimed_bytes)}.`
          : 'No temporary audio chunks or partial renders to clean.'
      );
      onRefreshCapabilities();
    } catch (err) {
      setCleanupNote(err instanceof Error ? err.message : 'Cleanup failed.');
    } finally {
      setCleaning(false);
    }
  };

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    if (!draft) return;
    setSaving(true);
    setError(null);
    setSavedNotice(null);
    try {
      await onUpdateSettings(draft);
      setSavedNotice('Settings saved locally.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save settings.');
    } finally {
      setSaving(false);
    }
  };

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(WINDOWS_SETUP_CMD);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // clipboard unavailable
    }
  };

  const toolRows = [
    {
      name: 'FFmpeg',
      ok: Boolean(capabilities?.tools.ffmpeg.available),
      detail: capabilities?.tools.ffmpeg.version || 'Not found in PATH',
    },
    {
      name: 'FFprobe',
      ok: Boolean(capabilities?.tools.ffprobe.available),
      detail: capabilities?.tools.ffprobe.version || 'Not found in PATH',
    },
    {
      name: 'yt-dlp',
      ok: Boolean(capabilities?.tools.yt_dlp.available),
      detail: capabilities?.tools.yt_dlp.version || 'Install in local Windows backend',
    },
    {
      name: 'faster-whisper',
      ok: Boolean(capabilities?.tools.faster_whisper.available),
      detail: capabilities?.tools.faster_whisper.version || 'Optional — Phase 3 speech analysis',
    },
    {
      name: 'Ollama Local AI',
      ok: Boolean(capabilities?.tools.ollama.reachable),
      detail: capabilities?.tools.ollama.reachable
        ? `${capabilities.tools.ollama.models.length} model(s) loaded`
        : 'Not reachable — Phase 3 highlight ranking',
    },
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-slate-100">
            System & Settings
          </h1>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
            Hardware acceleration, memory-safe chunking defaults, and local Windows setup instructions.
          </p>
        </div>
        <button
          type="button"
          onClick={onRefreshCapabilities}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] px-3 py-2 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1E222B] self-start sm:self-auto whitespace-nowrap shrink-0"
        >
          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          Recheck Hardware
        </button>
      </div>

      {/* Hardware diagnostics */}
      <section className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 space-y-5">
        <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
          Host Hardware & Toolchain
        </h2>

        <dl className="grid grid-cols-2 lg:grid-cols-4 gap-4 pb-5 border-b border-slate-200 dark:border-[#232732]">
          <div>
            <dt className="text-xs text-slate-500 dark:text-slate-400">CPU cores</dt>
            <dd className="mt-1 font-mono text-lg font-semibold tabular-nums text-slate-900 dark:text-slate-100">
              {capabilities?.cpu_cores ?? '—'}
            </dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500 dark:text-slate-400">System memory</dt>
            <dd className="mt-1 font-mono text-lg font-semibold tabular-nums text-slate-900 dark:text-slate-100">
              {capabilities?.memory_gb ? `${capabilities.memory_gb} GB` : '—'}
            </dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500 dark:text-slate-400">Free storage</dt>
            <dd className="mt-1 font-mono text-lg font-semibold tabular-nums text-slate-900 dark:text-slate-100">
              {capabilities?.disk.free_bytes ? formatBytes(capabilities.disk.free_bytes) : '—'}
            </dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500 dark:text-slate-400">GPU acceleration</dt>
            <dd className="mt-1 text-sm font-semibold text-slate-900 dark:text-slate-100 truncate">
              {capabilities?.gpu.available
                ? capabilities.gpu.name || 'NVIDIA CUDA'
                : 'CPU mode'}
            </dd>
          </div>
        </dl>

        <div className="divide-y divide-slate-100 dark:divide-[#202430]">
          {toolRows.map((row) => (
            <div key={row.name} className="py-2.5 flex items-center justify-between gap-4 text-sm">
              <div className="min-w-0">
                <div className="font-medium text-slate-900 dark:text-slate-100">{row.name}</div>
                <div className="text-xs font-mono text-slate-500 dark:text-slate-400 truncate">
                  {row.detail}
                </div>
              </div>
              <span
                className={`inline-flex items-center gap-1.5 text-xs font-medium whitespace-nowrap shrink-0 ${
                  row.ok
                    ? 'text-emerald-600 dark:text-emerald-400'
                    : 'text-slate-500 dark:text-slate-400'
                }`}
              >
                {row.ok ? (
                  <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                ) : (
                  <XCircle className="h-4 w-4" aria-hidden="true" />
                )}
                {row.ok ? 'Detected' : 'Not detected'}
              </span>
            </div>
          ))}
        </div>
      </section>

      {/* Local Storage & Cleanup */}
      {storage && (
        <section className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 space-y-4">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-2">
              <HardDrive className="h-4 w-4 text-slate-500 dark:text-slate-400" aria-hidden="true" />
              <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
                Local Storage & Temp Cleanup
              </h2>
            </div>
            <button
              type="button"
              disabled={cleaning}
              onClick={() => void handleCleanupChunks()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 dark:border-[#2A2F3D] px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1E222B] disabled:opacity-50 self-start sm:self-auto whitespace-nowrap shrink-0"
            >
              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
              {cleaning
                ? 'Cleaning...'
                : `Clean Temp Chunks (${formatBytes(storage.reclaimable_bytes)})`}
            </button>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-4 text-xs">
            {[
              { label: 'Uploaded sources', data: storage.categories.uploads },
              { label: 'YouTube downloads', data: storage.categories.downloads },
              { label: 'Rendered 9:16 clips', data: storage.categories.clips },
              { label: 'Temp audio chunks', data: storage.categories.chunks },
              { label: 'Thumbnails', data: storage.categories.thumbnails },
            ].map((item) => (
              <div key={item.label} className="space-y-1">
                <div className="text-slate-500 dark:text-slate-400">{item.label}</div>
                <div className="font-mono tabular-nums text-sm font-semibold text-slate-900 dark:text-slate-100">
                  {formatBytes(item.data.bytes)}
                </div>
                <div className="font-mono tabular-nums text-[11px] text-slate-500 dark:text-slate-400">
                  {item.data.files} file{item.data.files === 1 ? '' : 's'}
                </div>
              </div>
            ))}
          </div>

          <p className="text-xs text-slate-500 dark:text-slate-400">
            Cleaning temp chunks removes 16 kHz analysis WAV files and leftover partial renders while keeping your source videos and finished 1080×1920 clips intact.
          </p>
          {cleanupNote && (
            <div className="text-xs font-medium text-emerald-600 dark:text-emerald-400">
              {cleanupNote}
            </div>
          )}
        </section>
      )}

      {/* Editable settings form */}
      {draft && (
        <form
          onSubmit={handleSave}
          className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 space-y-5"
        >
          <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
            Processing Defaults (Acer Nitro V15 Profile)
          </h2>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4 text-sm">
            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                Hardware mode
              </span>
              <select
                value={draft.hardware_mode}
                onChange={(e) =>
                  setDraft({ ...draft, hardware_mode: e.target.value as AppSettings['hardware_mode'] })
                }
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 text-sm text-slate-900 dark:text-slate-100"
              >
                <option value="auto">Auto (prefer NVIDIA GPU)</option>
                <option value="cpu">CPU only</option>
                <option value="nvidia_cuda">NVIDIA CUDA / NVENC</option>
              </select>
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                Chunk length (minutes)
              </span>
              <input
                type="number"
                min={2}
                max={60}
                value={draft.chunk_minutes}
                onChange={(e) =>
                  setDraft({ ...draft, chunk_minutes: Number(e.target.value) || 15 })
                }
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 font-mono tabular-nums text-sm text-slate-900 dark:text-slate-100"
              />
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                Default clip duration
              </span>
              <select
                value={draft.default_clip_duration}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    default_clip_duration: Number(e.target.value) as ClipDuration,
                  })
                }
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 font-mono tabular-nums text-sm text-slate-900 dark:text-slate-100"
              >
                <option value={15}>15 seconds</option>
                <option value={30}>30 seconds</option>
                <option value={45}>45 seconds</option>
                <option value={60}>60 seconds</option>
              </select>
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                Max clips per video (5–20)
              </span>
              <input
                type="number"
                min={5}
                max={20}
                value={draft.max_clips_per_video}
                onChange={(e) =>
                  setDraft({ ...draft, max_clips_per_video: Number(e.target.value) || 10 })
                }
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 font-mono tabular-nums text-sm text-slate-900 dark:text-slate-100"
              />
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                Content style (highlight weights)
              </span>
              <select
                value={draft.content_style}
                onChange={(e) =>
                  setDraft({ ...draft, content_style: e.target.value as AppSettings['content_style'] })
                }
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 text-sm text-slate-900 dark:text-slate-100"
              >
                <option value="talking_head">Talking head, podcasts & commentary</option>
                <option value="gaming">Gaming clutches & action</option>
                <option value="livestream">Livestream VODs & laughter</option>
                <option value="balanced">Balanced mix</option>
              </select>
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                Whisper language mode
              </span>
              <select
                value={draft.whisper_language}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    whisper_language: e.target.value as AppSettings['whisper_language'],
                  })
                }
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 text-sm text-slate-900 dark:text-slate-100"
              >
                <option value="en">English (translate Hindi/Hinglish speech to English)</option>
                <option value="hinglish">Hindi & English (as spoken / original script)</option>
                <option value="hi">Hindi only</option>
                <option value="auto">Auto-detect original language</option>
              </select>
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                CUDA precision (VRAM)
              </span>
              <select
                value={draft.whisper_compute_type}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    whisper_compute_type: e.target.value as AppSettings['whisper_compute_type'],
                  })
                }
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 font-mono text-sm text-slate-900 dark:text-slate-100"
              >
                <option value="int8_float16">int8_float16 (best for 4 GB VRAM)</option>
                <option value="float16">float16 (6–8 GB+ VRAM)</option>
                <option value="int8">int8 (lowest memory)</option>
              </select>
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                FFmpeg threads (0 = auto)
              </span>
              <input
                type="number"
                min={0}
                max={32}
                value={draft.ffmpeg_threads}
                onChange={(e) =>
                  setDraft({ ...draft, ffmpeg_threads: Number(e.target.value) || 0 })
                }
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 font-mono tabular-nums text-sm text-slate-900 dark:text-slate-100"
              />
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                Vertical framing layout (9:16)
              </span>
              <select
                value={draft.render_layout || 'smart_crop'}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    render_layout: e.target.value as AppSettings['render_layout'],
                  })
                }
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 text-sm text-slate-900 dark:text-slate-100"
              >
                <option value="smart_crop">Smart Crop 9:16 (talking heads)</option>
                <option value="blur_fit">Blur Fit 9:16 (preserve wide view)</option>
              </select>
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                faster-whisper model
              </span>
              <select
                value={draft.whisper_model}
                onChange={(e) =>
                  setDraft({ ...draft, whisper_model: e.target.value as AppSettings['whisper_model'] })
                }
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 font-mono text-sm text-slate-900 dark:text-slate-100"
              >
                <option value="tiny">tiny (fastest)</option>
                <option value="base">base</option>
                <option value="small">small (recommended)</option>
                <option value="medium">medium (6–8 GB VRAM)</option>
                <option value="large-v3">large-v3 (8 GB+ VRAM)</option>
              </select>
            </label>

            <label className="block space-y-1.5 sm:col-span-2">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                Local Ollama endpoint
              </span>
              <input
                type="url"
                value={draft.ollama_base_url}
                onChange={(e) => setDraft({ ...draft, ollama_base_url: e.target.value })}
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 font-mono text-sm text-slate-900 dark:text-slate-100"
              />
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                Ollama model
              </span>
              <input
                type="text"
                value={draft.ollama_model}
                onChange={(e) => setDraft({ ...draft, ollama_model: e.target.value })}
                className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 font-mono text-sm text-slate-900 dark:text-slate-100"
              />
            </label>
          </div>

          <div className="flex flex-wrap items-center gap-6 pt-1 text-sm">
            <label className="inline-flex items-center gap-2 cursor-pointer text-slate-700 dark:text-slate-300">
              <input
                type="checkbox"
                checked={draft.auto_subtitles}
                onChange={(e) => setDraft({ ...draft, auto_subtitles: e.target.checked })}
                className="h-4 w-4 accent-blue-600"
              />
              Auto-burn subtitles (.ass / .srt)
            </label>
            <label className="inline-flex items-center gap-2 cursor-pointer text-slate-700 dark:text-slate-300">
              <input
                type="checkbox"
                checked={draft.auto_zoom_effects}
                onChange={(e) => setDraft({ ...draft, auto_zoom_effects: e.target.checked })}
                className="h-4 w-4 accent-blue-600"
              />
              Subtle dynamic zoom effect
            </label>
          </div>

          <div className="flex flex-wrap items-center gap-3 pt-2 border-t border-slate-200 dark:border-[#232732]">
            <button
              type="submit"
              disabled={saving}
              className="rounded-lg bg-blue-600 hover:bg-blue-700 px-5 py-2 text-sm font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0"
            >
              {saving ? 'Saving...' : 'Save Settings'}
            </button>
            {savedNotice && (
              <span className="text-xs font-medium text-emerald-600 dark:text-emerald-400">
                {savedNotice}
              </span>
            )}
            {error && <span className="text-xs font-medium text-red-600 dark:text-red-400">{error}</span>}
          </div>
        </form>
      )}

      {/* Windows Setup Guide */}
      <section className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 space-y-3">
        <div className="flex items-center justify-between gap-4">
          <div>
            <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
              Run Full Local Backend on Windows
            </h2>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              Use PowerShell to start the Python FastAPI + SQLite + yt-dlp backend with 12 GB upload support and full 4+ hour YouTube retrieval.
            </p>
          </div>
          <button
            type="button"
            onClick={handleCopy}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 dark:border-[#2A2F3D] px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1E222B] whitespace-nowrap shrink-0"
          >
            {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
            {copied ? 'Copied' : 'Copy'}
          </button>
        </div>
        <pre className="overflow-x-auto rounded-lg border border-slate-200 dark:border-[#232732] bg-slate-950 p-4 font-mono text-xs text-slate-200 leading-relaxed">
          <code>{WINDOWS_SETUP_CMD}</code>
        </pre>
      </section>
    </div>
  );
}
