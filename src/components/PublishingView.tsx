import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  CalendarPlus,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  ExternalLink,
  Link2,
  Loader2,
  Lock,
  Send,
  ShieldCheck,
  Sparkles,
  Trash2,
  Unlink,
} from 'lucide-react';
import { api } from '../api/client';
import type {
  AppSettings,
  ClipItem,
  PublishingOverview,
  PublishScheduleItem,
} from '../types/clipagent';

interface PublishingViewProps {
  settings: AppSettings | null;
  overview: PublishingOverview | null;
  clips: ClipItem[];
  preselectedClipId?: string | null;
  onClearPreselectedClip?: () => void;
  onUpdateSettings: (patch: Partial<AppSettings>) => Promise<void>;
  onRefreshOverview: () => Promise<void>;
}

const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

function defaultScheduleDateTimeLocal(): string {
  const dt = new Date(Date.now() + 24 * 60 * 60 * 1000);
  dt.setMinutes(0, 0, 0);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}T${pad(dt.getHours())}:00`;
}

export function PublishingView({
  settings,
  overview,
  clips,
  preselectedClipId,
  onClearPreselectedClip,
  onUpdateSettings,
  onRefreshOverview,
}: PublishingViewProps) {
  const [monthCursor, setMonthCursor] = useState(() => {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), 1);
  });
  const [savingPolicy, setSavingPolicy] = useState(false);
  const [connectingPlatform, setConnectingPlatform] = useState<'youtube' | 'instagram' | null>(null);
  const [showSetup, setShowSetup] = useState(false);
  const [copiedUri, setCopiedUri] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{ kind: 'info' | 'error'; text: string } | null>(null);

  const [selectedClipId, setSelectedClipId] = useState<string>('');
  const [platform, setPlatform] = useState<'youtube_shorts' | 'instagram_reels'>('youtube_shorts');
  const [scheduledAt, setScheduledAt] = useState<string>(defaultScheduleDateTimeLocal);
  const [approveOnCreate, setApproveOnCreate] = useState<boolean>(false);
  const [creatingSchedule, setCreatingSchedule] = useState(false);

  const [proposeYouTube, setProposeYouTube] = useState(true);
  const [proposeInstagram, setProposeInstagram] = useState(false);
  const [proposing, setProposing] = useState(false);

  const [privacyStatus, setPrivacyStatus] = useState<'private' | 'unlisted' | 'public'>('private');
  const [busyScheduleId, setBusyScheduleId] = useState<string | null>(null);

  const popupRef = useRef<Window | null>(null);
  const pollRef = useRef<number | null>(null);

  const ytCallbackUri =
    typeof window !== 'undefined'
      ? `${window.location.origin}/auth/callback/youtube`
      : '/auth/callback/youtube';
  const igCallbackUri =
    typeof window !== 'undefined'
      ? `${window.location.origin}/auth/callback/instagram`
      : '/auth/callback/instagram';

  useEffect(() => {
    if (preselectedClipId) {
      setSelectedClipId(preselectedClipId);
      onClearPreselectedClip?.();
    } else if (!selectedClipId && clips.length > 0) {
      const firstRendered = clips.find((c) => c.has_file) ?? clips[0];
      setSelectedClipId(firstRendered.id);
    }
  }, [preselectedClipId, clips, selectedClipId, onClearPreselectedClip]);

  // Listen for same-origin OAuth popup completion messages
  useEffect(() => {
    const handleMessage = (event: MessageEvent) => {
      if (event.origin !== window.location.origin) return;
      if (popupRef.current && event.source !== popupRef.current) return;
      const data = event.data as { type?: string; platform?: string; error?: string } | null;
      if (!data?.type) return;

      if (data.type === 'OAUTH_AUTH_SUCCESS') {
        setConnectingPlatform(null);
        if (pollRef.current) {
          window.clearInterval(pollRef.current);
          pollRef.current = null;
        }
        popupRef.current = null;
        setFeedback({
          kind: 'info',
          text: `${data.platform === 'instagram' ? 'Instagram' : 'YouTube'} account connected.`,
        });
        void onRefreshOverview();
      } else if (data.type === 'OAUTH_AUTH_ERROR') {
        setConnectingPlatform(null);
        if (pollRef.current) {
          window.clearInterval(pollRef.current);
          pollRef.current = null;
        }
        popupRef.current = null;
        setFeedback({
          kind: 'error',
          text: data.error || 'Account authorization failed.',
        });
      }
    };

    window.addEventListener('message', handleMessage);
    return () => {
      window.removeEventListener('message', handleMessage);
      if (pollRef.current) window.clearInterval(pollRef.current);
    };
  }, [onRefreshOverview]);

  const calendarDays = useMemo(() => {
    const year = monthCursor.getFullYear();
    const month = monthCursor.getMonth();
    const firstDay = new Date(year, month, 1).getDay();
    const daysInMonth = new Date(year, month + 1, 0).getDate();
    const cells: Array<number | null> = [];
    for (let i = 0; i < firstDay; i += 1) cells.push(null);
    for (let d = 1; d <= daysInMonth; d += 1) cells.push(d);
    while (cells.length % 7 !== 0) cells.push(null);
    return cells;
  }, [monthCursor]);

  const schedulesByDay = useMemo(() => {
    const map = new Map<number, PublishScheduleItem[]>();
    const year = monthCursor.getFullYear();
    const month = monthCursor.getMonth();
    for (const sc of overview?.schedules || []) {
      const dt = new Date(sc.scheduled_for);
      if (Number.isNaN(dt.getTime())) continue;
      if (dt.getFullYear() === year && dt.getMonth() === month) {
        const d = dt.getDate();
        const existing = map.get(d) || [];
        existing.push(sc);
        map.set(d, existing);
      }
    }
    return map;
  }, [overview?.schedules, monthCursor]);

  const monthLabel = monthCursor.toLocaleString(undefined, { month: 'long', year: 'numeric' });
  const today = new Date();
  const isCurrentMonth =
    today.getFullYear() === monthCursor.getFullYear() && today.getMonth() === monthCursor.getMonth();

  const toggleMode = async (mode: 'review' | 'automatic') => {
    setSavingPolicy(true);
    try {
      await onUpdateSettings({ publishing_mode: mode });
    } finally {
      setSavingPolicy(false);
    }
  };

  const toggleFirstApproval = async () => {
    if (!settings) return;
    setSavingPolicy(true);
    try {
      await onUpdateSettings({
        require_first_upload_approval: !settings.require_first_upload_approval,
      });
    } finally {
      setSavingPolicy(false);
    }
  };

  const handleCopy = async (uri: string, key: string) => {
    try {
      await navigator.clipboard.writeText(uri);
      setCopiedUri(key);
      window.setTimeout(() => setCopiedUri(null), 1800);
    } catch {
      // clipboard unavailable
    }
  };

  const handleConnect = async (target: 'youtube' | 'instagram') => {
    setConnectingPlatform(target);
    setFeedback(null);
    try {
      const { url } = await api.getOAuthAuthUrl(target);
      const popup = window.open(url, 'clipagent_oauth', 'width=600,height=700');
      if (!popup) {
        setConnectingPlatform(null);
        setFeedback({
          kind: 'error',
          text: 'Popup was blocked by your browser. Allow popups for this site and try again.',
        });
        return;
      }
      popupRef.current = popup;
      if (pollRef.current) window.clearInterval(pollRef.current);
      pollRef.current = window.setInterval(() => {
        if (popup.closed) {
          if (pollRef.current) {
            window.clearInterval(pollRef.current);
            pollRef.current = null;
          }
          popupRef.current = null;
          setConnectingPlatform(null);
          void onRefreshOverview();
        }
      }, 600);
    } catch (err) {
      setConnectingPlatform(null);
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Unable to start OAuth authorization.',
      });
      setShowSetup(true);
    }
  };

  const handleDisconnect = async (target: 'youtube' | 'instagram') => {
    setFeedback(null);
    try {
      await api.disconnectOAuthAccount(target);
      await onRefreshOverview();
      setFeedback({
        kind: 'info',
        text: `${target === 'instagram' ? 'Instagram' : 'YouTube'} account disconnected.`,
      });
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not disconnect account.',
      });
    }
  };

  const handleCreateSchedule = async (e: FormEvent) => {
    e.preventDefault();
    if (!selectedClipId || !scheduledAt) return;
    setCreatingSchedule(true);
    setFeedback(null);
    try {
      await api.createSchedule({
        clip_id: selectedClipId,
        platform,
        scheduled_for: new Date(scheduledAt).toISOString(),
        approved_by_user: approveOnCreate,
      });
      await onRefreshOverview();
      setFeedback({ kind: 'info', text: 'Clip added to publishing schedule.' });
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not schedule clip.',
      });
    } finally {
      setCreatingSchedule(false);
    }
  };

  const handleProposeSchedule = async () => {
    const platforms: Array<'youtube_shorts' | 'instagram_reels'> = [];
    if (proposeYouTube) platforms.push('youtube_shorts');
    if (proposeInstagram) platforms.push('instagram_reels');
    if (platforms.length === 0) {
      setFeedback({ kind: 'error', text: 'Select at least one platform to propose slots.' });
      return;
    }
    setProposing(true);
    setFeedback(null);
    try {
      const { count } = await api.proposeSchedules({ platforms });
      await onRefreshOverview();
      setFeedback({
        kind: 'info',
        text:
          count > 0
            ? `Proposed ${count} upcoming slot${count === 1 ? '' : 's'} (awaiting your approval).`
            : 'All eligible clips are already scheduled for the selected platform(s).',
      });
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not propose schedule.',
      });
    } finally {
      setProposing(false);
    }
  };

  const handleToggleApprove = async (sc: PublishScheduleItem) => {
    setBusyScheduleId(sc.id);
    setFeedback(null);
    try {
      await api.updateSchedule(sc.id, { approved_by_user: !sc.approved_by_user });
      await onRefreshOverview();
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not update approval.',
      });
    } finally {
      setBusyScheduleId(null);
    }
  };

  const handlePublishNow = async (sc: PublishScheduleItem) => {
    setBusyScheduleId(sc.id);
    setFeedback(null);
    try {
      const { remote_post_id } = await api.publishScheduleNow(sc.id, privacyStatus);
      await onRefreshOverview();
      setFeedback({
        kind: 'info',
        text: `Published successfully! Post ID: ${remote_post_id}`,
      });
    } catch (err) {
      await onRefreshOverview();
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Publish request failed.',
      });
    } finally {
      setBusyScheduleId(null);
    }
  };

  const handleDeleteSchedule = async (scId: string) => {
    setBusyScheduleId(scId);
    setFeedback(null);
    try {
      await api.deleteSchedule(scId);
      await onRefreshOverview();
    } catch (err) {
      setFeedback({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not delete schedule item.',
      });
    } finally {
      setBusyScheduleId(null);
    }
  };

  const ytAccount = overview?.accounts.youtube;
  const igAccount = overview?.accounts.instagram;
  const schedules = overview?.schedules || [];
  const hasPriorPublished = Boolean(overview?.has_prior_published_upload);

  const publishBlockReason = (sc: PublishScheduleItem): string | null => {
    if (sc.status === 'published') return 'Already published';
    if (!sc.clip_has_file) return 'Render 1080×1920 MP4 first';
    if (settings?.publishing_mode === 'review' && !sc.approved_by_user) {
      return 'Approve before publishing (Review mode)';
    }
    if (settings?.require_first_upload_approval && !hasPriorPublished && !sc.approved_by_user) {
      return 'Approve before first upload';
    }
    const acct = sc.platform === 'youtube_shorts' ? ytAccount : igAccount;
    if (!acct?.connected) {
      return `Connect ${sc.platform === 'youtube_shorts' ? 'YouTube' : 'Instagram'} first`;
    }
    return null;
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-slate-100">
            Publish & Calendar
          </h1>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
            Authorize official YouTube Shorts and Instagram Reels accounts, review proposed slots, and publish only with explicit approval.
          </p>
        </div>

        <button
          type="button"
          onClick={() => setShowSetup((v) => !v)}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] px-3 py-2 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1E222B] self-start sm:self-auto whitespace-nowrap shrink-0"
        >
          <Link2 className="h-3.5 w-3.5" aria-hidden="true" />
          {showSetup ? 'Hide OAuth Callback URLs' : 'OAuth Callback URLs'}
        </button>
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

      {showSetup && (
        <section className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 space-y-3">
          <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
            Authorized Redirect URIs & Secret Names
          </h2>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Register these exact callback URLs in Google Cloud Console and Meta for Developers, then add{' '}
            <span className="font-mono text-slate-700 dark:text-slate-300">
              YOUTUBE_CLIENT_ID
            </span>
            ,{' '}
            <span className="font-mono text-slate-700 dark:text-slate-300">
              YOUTUBE_CLIENT_SECRET
            </span>
            ,{' '}
            <span className="font-mono text-slate-700 dark:text-slate-300">
              INSTAGRAM_APP_ID
            </span>
            , and{' '}
            <span className="font-mono text-slate-700 dark:text-slate-300">
              INSTAGRAM_APP_SECRET
            </span>{' '}
            in Settings → Secrets (or your local <span className="font-mono">.env</span> on Windows).
          </p>
          <div className="space-y-2">
            {[
              { label: 'YouTube callback URL', key: 'yt', uri: ytCallbackUri },
              { label: 'Instagram callback URL', key: 'ig', uri: igCallbackUri },
            ].map((item) => (
              <div
                key={item.key}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 dark:border-[#232732] bg-slate-50 dark:bg-[#0F1115] px-3 py-2"
              >
                <div className="min-w-0">
                  <div className="text-[11px] font-medium text-slate-500 dark:text-slate-400">
                    {item.label}
                  </div>
                  <div className="font-mono text-xs text-slate-800 dark:text-slate-200 truncate">
                    {item.uri}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => void handleCopy(item.uri, item.key)}
                  className="inline-flex items-center gap-1 rounded-md border border-slate-300 dark:border-[#2A2F3D] px-2.5 py-1 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1E222B] whitespace-nowrap shrink-0"
                >
                  {copiedUri === item.key ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                  {copiedUri === item.key ? 'Copied' : 'Copy'}
                </button>
              </div>
            ))}
          </div>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Note: Instagram Graph API Reels publishing also requires a publicly reachable HTTPS{' '}
            <span className="font-mono">PUBLIC_MEDIA_BASE_URL</span> serving rendered MP4 files.
          </p>
        </section>
      )}

      {/* Authorization policy & Connected OAuth Accounts */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <section className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 space-y-4">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-blue-600 dark:text-blue-400" aria-hidden="true" />
            <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
              Authorization Policy
            </h2>
          </div>

          <div className="space-y-3">
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 border-b border-slate-100 dark:border-[#202430]">
              <div>
                <div className="text-sm font-medium text-slate-900 dark:text-slate-100">
                  Publishing mode
                </div>
                <div className="text-xs text-slate-500 dark:text-slate-400">
                  Review mode requires explicit approval for every clip before upload.
                </div>
              </div>
              <div className="inline-flex items-center gap-1 p-1 rounded-lg bg-slate-100 dark:bg-[#0F1115] border border-slate-200 dark:border-[#232732] self-start sm:self-auto">
                <button
                  type="button"
                  disabled={savingPolicy || !settings}
                  onClick={() => void toggleMode('review')}
                  className={`px-3 py-1 text-xs font-medium rounded-md whitespace-nowrap shrink-0 ${
                    settings?.publishing_mode === 'review'
                      ? 'bg-white dark:bg-[#232836] text-slate-900 dark:text-slate-100 shadow-sm'
                      : 'text-slate-600 dark:text-slate-400'
                  }`}
                >
                  Review
                </button>
                <button
                  type="button"
                  disabled={savingPolicy || !settings}
                  onClick={() => void toggleMode('automatic')}
                  className={`px-3 py-1 text-xs font-medium rounded-md whitespace-nowrap shrink-0 ${
                    settings?.publishing_mode === 'automatic'
                      ? 'bg-white dark:bg-[#232836] text-slate-900 dark:text-slate-100 shadow-sm'
                      : 'text-slate-600 dark:text-slate-400'
                  }`}
                >
                  Automatic
                </button>
              </div>
            </div>

            <label className="flex items-start justify-between gap-4 cursor-pointer pb-3 border-b border-slate-100 dark:border-[#202430]">
              <div>
                <div className="text-sm font-medium text-slate-900 dark:text-slate-100">
                  Require approval before first upload
                </div>
                <div className="text-xs text-slate-500 dark:text-slate-400">
                  ClipAgent AI never uploads without explicit authorization.
                </div>
              </div>
              <input
                type="checkbox"
                checked={Boolean(settings?.require_first_upload_approval ?? true)}
                disabled={savingPolicy || !settings}
                onChange={() => void toggleFirstApproval()}
                className="mt-1 h-4 w-4 accent-blue-600 rounded shrink-0"
              />
            </label>

            <label className="flex items-center justify-between gap-4">
              <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                Default YouTube upload visibility
              </span>
              <select
                value={privacyStatus}
                onChange={(e) =>
                  setPrivacyStatus(e.target.value as 'private' | 'unlisted' | 'public')
                }
                className="rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-2.5 py-1.5 text-xs text-slate-900 dark:text-slate-100"
              >
                <option value="private">Private (safest)</option>
                <option value="unlisted">Unlisted</option>
                <option value="public">Public</option>
              </select>
            </label>
          </div>
        </section>

        <section className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 space-y-4">
          <div className="flex items-center gap-2">
            <Lock className="h-4 w-4 text-slate-500 dark:text-slate-400" aria-hidden="true" />
            <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
              Connected Accounts
            </h2>
          </div>

          <div className="divide-y divide-slate-100 dark:divide-[#202430]">
            {[
              {
                key: 'youtube' as const,
                title: 'YouTube Data API v3 (Shorts)',
                account: ytAccount,
              },
              {
                key: 'instagram' as const,
                title: 'Instagram Graph API (Reels)',
                account: igAccount,
              },
            ].map(({ key, title, account }) => (
              <div key={key} className="py-3 flex flex-wrap items-center justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-medium text-slate-900 dark:text-slate-100">
                    {title}
                  </div>
                  <div
                    className={`text-xs ${
                      account?.connected
                        ? 'text-emerald-600 dark:text-emerald-400'
                        : 'text-slate-500 dark:text-slate-400'
                    }`}
                  >
                    {account?.note || 'Not configured.'}
                  </div>
                </div>

                {account?.connected ? (
                  <button
                    type="button"
                    onClick={() => void handleDisconnect(key)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 dark:border-[#2A2F3D] px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1E222B] whitespace-nowrap shrink-0"
                  >
                    <Unlink className="h-3.5 w-3.5" aria-hidden="true" />
                    Disconnect
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={connectingPlatform !== null}
                    onClick={() => void handleConnect(key)}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0"
                  >
                    {connectingPlatform === key ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                    ) : (
                      <Link2 className="h-3.5 w-3.5" aria-hidden="true" />
                    )}
                    {connectingPlatform === key
                      ? 'Connecting...'
                      : account?.configured
                        ? 'Connect'
                        : 'Connect (Setup Required)'}
                  </button>
                )}
              </div>
            ))}
          </div>
        </section>
      </div>

      {/* Schedule Creator & Auto-Propose */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <form
          onSubmit={handleCreateSchedule}
          className="lg:col-span-7 rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 space-y-4"
        >
          <div className="flex items-center gap-2">
            <CalendarPlus className="h-4 w-4 text-blue-600 dark:text-blue-400" aria-hidden="true" />
            <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
              Schedule a Clip
            </h2>
          </div>

          {clips.length === 0 ? (
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Analyze and render at least one clip in the Clips Gallery before scheduling uploads.
            </p>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
              <label className="block space-y-1 sm:col-span-2">
                <span className="font-medium text-slate-600 dark:text-slate-400">Clip</span>
                <select
                  value={selectedClipId}
                  onChange={(e) => setSelectedClipId(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 text-xs text-slate-900 dark:text-slate-100"
                >
                  {clips.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.title} {c.has_file ? '(9:16 Rendered)' : '(Not rendered yet)'}
                    </option>
                  ))}
                </select>
              </label>

              <label className="block space-y-1">
                <span className="font-medium text-slate-600 dark:text-slate-400">Platform</span>
                <select
                  value={platform}
                  onChange={(e) =>
                    setPlatform(e.target.value as 'youtube_shorts' | 'instagram_reels')
                  }
                  className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 text-xs text-slate-900 dark:text-slate-100"
                >
                  <option value="youtube_shorts">YouTube Shorts</option>
                  <option value="instagram_reels">Instagram Reels</option>
                </select>
              </label>

              <label className="block space-y-1">
                <span className="font-medium text-slate-600 dark:text-slate-400">
                  Publish date & time
                </span>
                <input
                  type="datetime-local"
                  value={scheduledAt}
                  onChange={(e) => setScheduledAt(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] bg-white dark:bg-[#0F1115] px-3 py-2 font-mono text-xs text-slate-900 dark:text-slate-100"
                />
              </label>

              <div className="sm:col-span-2 flex flex-wrap items-center justify-between gap-3 pt-1">
                <label className="inline-flex items-center gap-2 cursor-pointer text-slate-700 dark:text-slate-300">
                  <input
                    type="checkbox"
                    checked={approveOnCreate}
                    onChange={(e) => setApproveOnCreate(e.target.checked)}
                    className="h-3.5 w-3.5 accent-blue-600"
                  />
                  Approve this upload explicitly now
                </label>

                <button
                  type="submit"
                  disabled={creatingSchedule || !selectedClipId}
                  className="rounded-lg bg-blue-600 hover:bg-blue-700 px-4 py-2 text-xs font-medium text-white disabled:opacity-50 whitespace-nowrap shrink-0"
                >
                  {creatingSchedule ? 'Scheduling...' : 'Add to Calendar'}
                </button>
              </div>
            </div>
          )}
        </form>

        <section className="lg:col-span-5 rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 flex flex-col justify-between gap-4">
          <div className="space-y-3">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-blue-600 dark:text-blue-400" aria-hidden="true" />
              <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
                Auto-Propose Schedule
              </h2>
            </div>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Staggers your highest-scoring clips across upcoming peak days as drafts awaiting your explicit approval.
            </p>
            <div className="flex flex-wrap items-center gap-4 text-xs text-slate-700 dark:text-slate-300">
              <label className="inline-flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={proposeYouTube}
                  onChange={(e) => setProposeYouTube(e.target.checked)}
                  className="h-3.5 w-3.5 accent-blue-600"
                />
                YouTube Shorts
              </label>
              <label className="inline-flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={proposeInstagram}
                  onChange={(e) => setProposeInstagram(e.target.checked)}
                  className="h-3.5 w-3.5 accent-blue-600"
                />
                Instagram Reels
              </label>
            </div>
          </div>

          <button
            type="button"
            disabled={proposing || clips.length === 0}
            onClick={() => void handleProposeSchedule()}
            className="w-full rounded-lg border border-slate-300 dark:border-[#2A2F3D] hover:bg-slate-50 dark:hover:bg-[#1E222B] px-4 py-2 text-xs font-medium text-slate-800 dark:text-slate-100 disabled:opacity-50 whitespace-nowrap shrink-0"
          >
            {proposing ? 'Generating slots...' : 'Generate Proposed Schedule'}
          </button>
        </section>
      </div>

      {/* Scheduled Queue List */}
      <section className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 space-y-4">
        <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
          Scheduled Publishing Queue ({schedules.length})
        </h2>

        {schedules.length === 0 ? (
          <p className="text-xs text-slate-500 dark:text-slate-400">
            No uploads scheduled yet. Add a clip above or generate a proposed schedule.
          </p>
        ) : (
          <div className="divide-y divide-slate-100 dark:divide-[#202430]">
            {schedules.map((sc) => {
              const blockReason = publishBlockReason(sc);
              const busy = busyScheduleId === sc.id;
              const dtLabel = new Date(sc.scheduled_for).toLocaleString(undefined, {
                month: 'short',
                day: 'numeric',
                hour: '2-digit',
                minute: '2-digit',
              });
              const platformLabel =
                sc.platform === 'youtube_shorts' ? 'YouTube Shorts' : 'Instagram Reels';

              return (
                <div
                  key={sc.id}
                  className="py-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="text-sm font-medium text-slate-900 dark:text-slate-100 truncate">
                      {sc.clip_title || 'Untitled Clip'}
                    </div>
                    <div className="flex flex-wrap items-center gap-x-2 text-xs text-slate-500 dark:text-slate-400">
                      <span className="font-mono tabular-nums">{dtLabel}</span>
                      <span aria-hidden="true">·</span>
                      <span>{platformLabel}</span>
                      <span aria-hidden="true">·</span>
                      <span
                        className={
                          sc.status === 'published'
                            ? 'text-emerald-600 dark:text-emerald-400 font-medium'
                            : sc.status === 'failed'
                              ? 'text-red-600 dark:text-red-400 font-medium'
                              : sc.approved_by_user
                                ? 'text-blue-600 dark:text-blue-400 font-medium'
                                : 'text-amber-600 dark:text-amber-400 font-medium'
                        }
                      >
                        {sc.status === 'published'
                          ? 'Published'
                          : sc.status === 'failed'
                            ? 'Failed'
                            : sc.status === 'uploading'
                              ? 'Uploading...'
                              : sc.approved_by_user
                                ? 'Approved'
                                : 'Awaiting approval'}
                      </span>
                      {!sc.clip_has_file && sc.status !== 'published' && (
                        <>
                          <span aria-hidden="true">·</span>
                          <span className="text-amber-600 dark:text-amber-400">Not rendered</span>
                        </>
                      )}
                    </div>
                    {sc.error_message && (
                      <div className="text-xs text-red-600 dark:text-red-400 break-words">
                        {sc.error_message}
                      </div>
                    )}
                    {sc.remote_post_id && sc.platform === 'youtube_shorts' && (
                      <a
                        href={`https://youtube.com/shorts/${encodeURIComponent(sc.remote_post_id)}`}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 text-xs text-blue-600 dark:text-blue-400 hover:underline"
                      >
                        View Short <ExternalLink className="h-3 w-3" aria-hidden="true" />
                      </a>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    {sc.status !== 'published' && (
                      <>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handleToggleApprove(sc)}
                          className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-xs font-medium whitespace-nowrap shrink-0 ${
                            sc.approved_by_user
                              ? 'border-emerald-300 dark:border-emerald-500/40 bg-emerald-50 dark:bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                              : 'border-slate-300 dark:border-[#2A2F3D] text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1E222B]'
                          }`}
                        >
                          <Check className="h-3.5 w-3.5" aria-hidden="true" />
                          {sc.approved_by_user ? 'Approved' : 'Approve'}
                        </button>
                        <button
                          type="button"
                          disabled={busy || Boolean(blockReason)}
                          title={blockReason || 'Upload now'}
                          onClick={() => void handlePublishNow(sc)}
                          className="inline-flex items-center gap-1 rounded-lg bg-blue-600 hover:bg-blue-700 px-2.5 py-1.5 text-xs font-medium text-white disabled:opacity-40 whitespace-nowrap shrink-0"
                        >
                          {busy ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                          ) : (
                            <Send className="h-3.5 w-3.5" aria-hidden="true" />
                          )}
                          Publish Now
                        </button>
                      </>
                    )}
                    <button
                      type="button"
                      disabled={busy}
                      aria-label="Remove schedule"
                      onClick={() => void handleDeleteSchedule(sc.id)}
                      className="p-1.5 rounded-lg text-slate-500 hover:text-red-600 dark:hover:text-red-400 hover:bg-red-50 dark:hover:bg-red-500/10"
                    >
                      <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Scheduling calendar */}
      <section className="rounded-xl border border-slate-200 dark:border-[#232732] bg-white dark:bg-[#161920] p-5 space-y-4">
        <div className="flex items-center justify-between gap-4">
          <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
            Scheduling Calendar
          </h2>
          <div className="flex items-center gap-2">
            <button
              type="button"
              aria-label="Previous month"
              onClick={() =>
                setMonthCursor((prev) => new Date(prev.getFullYear(), prev.getMonth() - 1, 1))
              }
              className="p-1.5 rounded-lg border border-slate-200 dark:border-[#232732] text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-[#1E222B]"
            >
              <ChevronLeft className="h-4 w-4" />
            </button>
            <span className="min-w-[140px] text-center text-sm font-medium text-slate-900 dark:text-slate-100">
              {monthLabel}
            </span>
            <button
              type="button"
              aria-label="Next month"
              onClick={() =>
                setMonthCursor((prev) => new Date(prev.getFullYear(), prev.getMonth() + 1, 1))
              }
              className="p-1.5 rounded-lg border border-slate-200 dark:border-[#232732] text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-[#1E222B]"
            >
              <ChevronRight className="h-4 w-4" />
            </button>
          </div>
        </div>

        <div className="grid grid-cols-7 border-t border-l border-slate-200 dark:border-[#232732]">
          {WEEKDAYS.map((day) => (
            <div
              key={day}
              className="border-r border-b border-slate-200 dark:border-[#232732] bg-slate-50 dark:bg-[#12151B] py-2 text-center text-xs font-medium text-slate-500 dark:text-slate-400"
            >
              {day}
            </div>
          ))}
          {calendarDays.map((day, idx) => {
            const isToday = isCurrentMonth && day === today.getDate();
            const entries = day != null ? schedulesByDay.get(day) || [] : [];
            return (
              <div
                key={idx}
                className="min-h-[90px] border-r border-b border-slate-200 dark:border-[#232732] p-2 bg-white dark:bg-[#161920] space-y-1"
              >
                {day != null && (
                  <span
                    className={`inline-flex h-6 w-6 items-center justify-center rounded-full font-mono text-xs tabular-nums ${
                      isToday
                        ? 'bg-blue-600 text-white font-semibold'
                        : 'text-slate-600 dark:text-slate-400'
                    }`}
                  >
                    {day}
                  </span>
                )}
                {entries.slice(0, 3).map((ev) => (
                  <div
                    key={ev.id}
                    className={`truncate rounded px-1.5 py-0.5 text-[10px] font-medium ${
                      ev.status === 'published'
                        ? 'bg-emerald-100 dark:bg-emerald-500/20 text-emerald-800 dark:text-emerald-200'
                        : ev.platform === 'youtube_shorts'
                          ? 'bg-red-100 dark:bg-red-500/20 text-red-800 dark:text-red-200'
                          : 'bg-purple-100 dark:bg-purple-500/20 text-purple-800 dark:text-purple-200'
                    }`}
                    title={`${ev.platform === 'youtube_shorts' ? 'YouTube Shorts' : 'Instagram Reels'}: ${ev.clip_title || 'Clip'}`}
                  >
                    {ev.platform === 'youtube_shorts' ? 'YT' : 'IG'} · {ev.clip_title || 'Clip'}
                  </div>
                ))}
                {entries.length > 3 && (
                  <div className="text-[10px] font-mono text-slate-500 dark:text-slate-400">
                    +{entries.length - 3} more
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </section>
    </div>
  );
}
