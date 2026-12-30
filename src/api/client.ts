import type {
  AppSettings,
  ClipDuration,
  ClipItem,
  ClipRenderOptions,
  ClipSoundEffect,
  JobItem,
  PublishingOverview,
  PublishScheduleItem,
  SoundEffectAsset,
  StorageBreakdown,
  SystemCapabilities,
  VideoItem,
  YouTubeInspectResult,
} from '../types/clipagent';

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    credentials: 'include',
    ...init,
    headers: {
      ...(init?.body && !(init.body instanceof FormData) ? { 'Content-Type': 'application/json' } : {}),
      ...init?.headers,
    },
  });
  if (!resp.ok) {
    let detail = `Request failed (${resp.status})`;
    try {
      const data = (await resp.json()) as { detail?: string; error?: string; message?: string };
      detail = data.detail || data.error || data.message || detail;
    } catch {
      // keep default detail
    }
    throw new Error(detail);
  }
  return (await resp.json()) as T;
}

export const api = {
  getCapabilities(): Promise<SystemCapabilities> {
    return requestJson<SystemCapabilities>('/api/system/capabilities');
  },

  getStorage(): Promise<StorageBreakdown> {
    return requestJson<StorageBreakdown>('/api/system/storage');
  },

  cleanupTempChunks(): Promise<{
    reclaimed_bytes: number;
    removed_files: number;
    updated_videos: number;
    storage: StorageBreakdown;
  }> {
    return requestJson('/api/system/storage/cleanup-chunks', {
      method: 'POST',
    });
  },

  getSettings(): Promise<AppSettings> {
    return requestJson<AppSettings>('/api/settings');
  },

  updateSettings(patch: Partial<AppSettings>): Promise<AppSettings> {
    return requestJson<AppSettings>('/api/settings', {
      method: 'PUT',
      body: JSON.stringify(patch),
    });
  },

  listVideos(params?: { search?: string; status?: string }): Promise<{ videos: VideoItem[] }> {
    const q = new URLSearchParams();
    if (params?.search) q.set('search', params.search);
    if (params?.status) q.set('status', params.status);
    const qs = q.toString();
    return requestJson<{ videos: VideoItem[] }>(`/api/videos${qs ? `?${qs}` : ''}`);
  },

  getVideo(id: string): Promise<VideoItem> {
    return requestJson<VideoItem>(`/api/videos/${encodeURIComponent(id)}`);
  },

  inspectYouTube(url: string): Promise<YouTubeInspectResult> {
    return requestJson<YouTubeInspectResult>('/api/videos/inspect', {
      method: 'POST',
      body: JSON.stringify({ url }),
    });
  },

  ingestYouTube(payload: {
    url: string;
    target_clip_duration: ClipDuration;
    chunk_minutes?: number;
    title?: string;
    channel_name?: string;
    duration_seconds?: number | null;
  }): Promise<{ video: VideoItem; job: JobItem }> {
    return requestJson<{ video: VideoItem; job: JobItem }>('/api/videos/ingest/youtube', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  uploadLocalVideo(
    file: File,
    opts: { title?: string; target_clip_duration: ClipDuration; chunk_minutes?: number },
    onProgress: (percent: number) => void
  ): Promise<{ video: VideoItem; job: JobItem }> {
    return new Promise((resolve, reject) => {
      const formData = new FormData();
      formData.append('file', file);
      if (opts.title?.trim()) formData.append('title', opts.title.trim());
      formData.append('target_clip_duration', String(opts.target_clip_duration));
      if (opts.chunk_minutes) formData.append('chunk_minutes', String(opts.chunk_minutes));

      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/videos/upload');
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && event.total > 0) {
          onProgress(Math.round((event.loaded / event.total) * 100));
        }
      };
      xhr.onload = () => {
        let body: { detail?: string; video?: VideoItem; job?: JobItem } = {};
        try {
          body = JSON.parse(xhr.responseText || '{}');
        } catch {
          // ignore parse error
        }
        if (xhr.status >= 200 && xhr.status < 300 && body.video && body.job) {
          resolve({ video: body.video, job: body.job });
        } else {
          reject(new Error(body.detail || `Upload failed (${xhr.status})`));
        }
      };
      xhr.onerror = () => reject(new Error('Network error during file upload.'));
      xhr.onabort = () => reject(new Error('Upload was cancelled.'));
      xhr.send(formData);
    });
  },

  reprocessVideo(id: string): Promise<{ video: VideoItem; job: JobItem }> {
    return requestJson<{ video: VideoItem; job: JobItem }>(`/api/videos/${encodeURIComponent(id)}/reprocess`, {
      method: 'POST',
    });
  },

  deleteVideo(id: string): Promise<{ deleted: boolean; id: string }> {
    return requestJson<{ deleted: boolean; id: string }>(`/api/videos/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    });
  },

  clearFinishedVideos(): Promise<{ deleted_count: number }> {
    return requestJson<{ deleted_count: number }>('/api/videos', {
      method: 'DELETE',
    });
  },

  listJobs(status?: string): Promise<{ jobs: JobItem[] }> {
    const qs = status ? `?status=${encodeURIComponent(status)}` : '';
    return requestJson<{ jobs: JobItem[] }>(`/api/jobs${qs}`);
  },

  retryJob(id: string): Promise<{ job: JobItem }> {
    return requestJson<{ job: JobItem }>(`/api/jobs/${encodeURIComponent(id)}/retry`, {
      method: 'POST',
    });
  },

  cancelJob(id: string): Promise<{ cancelled: boolean; id: string }> {
    return requestJson<{ cancelled: boolean; id: string }>(`/api/jobs/${encodeURIComponent(id)}/cancel`, {
      method: 'POST',
    });
  },

  deleteJob(id: string): Promise<{ deleted: boolean; id: string }> {
    return requestJson<{ deleted: boolean; id: string }>(`/api/jobs/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    });
  },

  clearFinishedJobs(): Promise<{ deleted_count: number }> {
    return requestJson<{ deleted_count: number }>('/api/jobs', {
      method: 'DELETE',
    });
  },

  listClips(params?: {
    video_id?: string;
    duration?: number;
    min_score?: number;
    search?: string;
    sort?: 'score' | 'timeline';
  }): Promise<{ clips: ClipItem[]; phase_status: string; note: string }> {
    const q = new URLSearchParams();
    if (params?.video_id) q.set('video_id', params.video_id);
    if (params?.duration) q.set('duration', String(params.duration));
    if (params?.min_score) q.set('min_score', String(params.min_score));
    if (params?.search) q.set('search', params.search);
    if (params?.sort) q.set('sort', params.sort);
    const qs = q.toString();
    return requestJson<{ clips: ClipItem[]; phase_status: string; note: string }>(
      `/api/clips${qs ? `?${qs}` : ''}`
    );
  },

  triggerAnalysis(videoId: string): Promise<{ video_id: string; job: JobItem }> {
    return requestJson<{ video_id: string; job: JobItem }>(
      `/api/clips/analyze/${encodeURIComponent(videoId)}`,
      { method: 'POST' }
    );
  },

  updateClip(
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
  ): Promise<{ clip: ClipItem }> {
    return requestJson<{ clip: ClipItem }>(`/api/clips/${encodeURIComponent(clipId)}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    });
  },

  suggestHooks(
    clipId: string,
    transcriptExcerpt?: string
  ): Promise<{ clip_id: string; hook_options: string[]; message: string }> {
    return requestJson<{ clip_id: string; hook_options: string[]; message: string }>(
      `/api/clips/${encodeURIComponent(clipId)}/suggest-hooks`,
      {
        method: 'POST',
        body: JSON.stringify(
          transcriptExcerpt !== undefined ? { transcript_excerpt: transcriptExcerpt } : {}
        ),
      }
    );
  },

  deleteClip(clipId: string): Promise<{ deleted: boolean; id: string }> {
    return requestJson<{ deleted: boolean; id: string }>(
      `/api/clips/${encodeURIComponent(clipId)}`,
      { method: 'DELETE' }
    );
  },

  deleteAllClips(videoId?: string): Promise<{ deleted_count: number }> {
    const qs = videoId ? `?video_id=${encodeURIComponent(videoId)}` : '';
    return requestJson<{ deleted_count: number }>(`/api/clips${qs}`, {
      method: 'DELETE',
    });
  },

  renderClip(
    clipId: string,
    opts?: ClipRenderOptions
  ): Promise<{ clip_id: string; job: JobItem }> {
    return requestJson<{ clip_id: string; job: JobItem }>(
      `/api/clips/${encodeURIComponent(clipId)}/render`,
      {
        method: 'POST',
        body: JSON.stringify(opts || {}),
      }
    );
  },

  renderBatchClips(
    videoId: string,
    opts?: ClipRenderOptions
  ): Promise<{ video_id: string; jobs: JobItem[]; message?: string }> {
    return requestJson<{ video_id: string; jobs: JobItem[]; message?: string }>(
      `/api/clips/render-batch/${encodeURIComponent(videoId)}`,
      {
        method: 'POST',
        body: JSON.stringify(opts || {}),
      }
    );
  },

  listSfx(): Promise<{ sfx: SoundEffectAsset[] }> {
    return requestJson<{ sfx: SoundEffectAsset[] }>('/api/sfx');
  },

  uploadSfx(file: File, name?: string): Promise<{ sfx: SoundEffectAsset }> {
    const formData = new FormData();
    formData.append('file', file);
    if (name?.trim()) formData.append('name', name.trim());
    return requestJson<{ sfx: SoundEffectAsset }>('/api/sfx/upload', {
      method: 'POST',
      body: formData,
    });
  },

  deleteSfx(assetId: string): Promise<{ deleted: boolean; id: string }> {
    return requestJson<{ deleted: boolean; id: string }>(
      `/api/sfx/${encodeURIComponent(assetId)}`,
      { method: 'DELETE' }
    );
  },

  getPublishingOverview(): Promise<PublishingOverview> {
    return requestJson<PublishingOverview>('/api/publishing/overview');
  },

  getOAuthAuthUrl(platform: 'youtube' | 'instagram'): Promise<{ url: string; redirect_uri: string }> {
    return requestJson<{ url: string; redirect_uri: string }>(
      `/api/publishing/accounts/${platform}/auth-url`
    );
  },

  disconnectOAuthAccount(platform: 'youtube' | 'instagram'): Promise<{ disconnected: boolean; platform: string }> {
    return requestJson<{ disconnected: boolean; platform: string }>(
      `/api/publishing/accounts/${platform}/disconnect`,
      { method: 'POST' }
    );
  },

  createSchedule(payload: {
    clip_id: string;
    platform: 'youtube_shorts' | 'instagram_reels';
    scheduled_for: string;
    approved_by_user: boolean;
  }): Promise<{ schedule: PublishScheduleItem }> {
    return requestJson<{ schedule: PublishScheduleItem }>('/api/publishing/schedules', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  proposeSchedules(payload: {
    platforms: Array<'youtube_shorts' | 'instagram_reels'>;
    video_id?: string;
  }): Promise<{ created: PublishScheduleItem[]; count: number }> {
    return requestJson<{ created: PublishScheduleItem[]; count: number }>(
      '/api/publishing/schedules/propose',
      {
        method: 'POST',
        body: JSON.stringify(payload),
      }
    );
  },

  updateSchedule(
    scheduleId: string,
    patch: {
      scheduled_for?: string;
      approved_by_user?: boolean;
      status?: 'awaiting_approval' | 'approved' | 'cancelled';
    }
  ): Promise<{ schedule: PublishScheduleItem }> {
    return requestJson<{ schedule: PublishScheduleItem }>(
      `/api/publishing/schedules/${encodeURIComponent(scheduleId)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(patch),
      }
    );
  },

  deleteSchedule(scheduleId: string): Promise<{ deleted: boolean; id: string }> {
    return requestJson<{ deleted: boolean; id: string }>(
      `/api/publishing/schedules/${encodeURIComponent(scheduleId)}`,
      { method: 'DELETE' }
    );
  },

  publishScheduleNow(
    scheduleId: string,
    privacyStatus: 'private' | 'unlisted' | 'public' = 'private'
  ): Promise<{ schedule: PublishScheduleItem; remote_post_id: string }> {
    return requestJson<{ schedule: PublishScheduleItem; remote_post_id: string }>(
      `/api/publishing/schedules/${encodeURIComponent(scheduleId)}/publish`,
      {
        method: 'POST',
        body: JSON.stringify({ privacy_status: privacyStatus }),
      }
    );
  },
};
