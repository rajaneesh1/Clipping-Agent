/**
 * Server-side OAuth 2.0 state, nonce, session, and callback HTML helpers
 * tailored for AI Studio iframe preview constraints and local Windows execution.
 */
import crypto from 'node:crypto';

const STATE_TTL_MS = 10 * 60 * 1000; // 10 minutes
const MAX_PENDING_STATES = 1000;

export type PublishingPlatform = 'youtube' | 'instagram';

interface PendingStateEntry {
  platform: PublishingPlatform;
  nonceHash: string;
  expiresAt: number;
}

export interface PlatformTokenBundle {
  accessToken: string;
  refreshToken: string | null;
  expiresAt: number | null; // epoch ms
  accountId: string | null;
  accountName: string | null;
  scope: string | null;
  connectedAt: string;
}

const globalStore = globalThis as typeof globalThis & {
  __clipagentOAuthStates?: Map<string, PendingStateEntry>;
  __clipagentOAuthTokens?: Map<string, PlatformTokenBundle>; // key: `${sessionId}:${platform}`
};

const pendingStates = (globalStore.__clipagentOAuthStates ??= new Map());
const sessionTokens = (globalStore.__clipagentOAuthTokens ??= new Map());

export const STATE_COOKIE_NAME = 'clipagent_oauth_state_nonce';
export const SESSION_COOKIE_NAME = 'clipagent_oauth_session';

export function getAppUrl(): string {
  const raw = process.env['APP_URL'] || `http://localhost:${process.env['PORT'] || 3000}`;
  return raw.replace(/\/+$/, '');
}

export function getExpectedOrigin(): string {
  return new URL(getAppUrl()).origin;
}

export function isAllowedRequestOrigin(originHeader: string | undefined): boolean {
  if (!originHeader) return false;
  try {
    return new URL(originHeader).origin === getExpectedOrigin();
  } catch {
    return false;
  }
}

export function getRedirectUri(platform: PublishingPlatform): string {
  return `${getAppUrl()}/auth/callback/${platform}`;
}

function sha256Hex(value: string): string {
  return crypto.createHash('sha256').update(value, 'utf8').digest('hex');
}

export function createOAuthState(platform: PublishingPlatform): { state: string; nonce: string } {
  const now = Date.now();
  for (const [key, entry] of pendingStates.entries()) {
    if (entry.expiresAt <= now) pendingStates.delete(key);
  }
  while (pendingStates.size >= MAX_PENDING_STATES) {
    const oldestKey = pendingStates.keys().next().value;
    if (!oldestKey) break;
    pendingStates.delete(oldestKey);
  }
  const state = crypto.randomBytes(32).toString('hex');
  const nonce = crypto.randomBytes(32).toString('hex');
  pendingStates.set(state, {
    platform,
    nonceHash: sha256Hex(nonce),
    expiresAt: now + STATE_TTL_MS,
  });
  return { state, nonce };
}

export function consumeOAuthState(
  expectedPlatform: PublishingPlatform,
  incomingState: string | undefined,
  cookieNonce: string | undefined
): boolean {
  if (!incomingState || !cookieNonce) return false;
  const entry = pendingStates.get(incomingState);
  if (!entry) return false;
  pendingStates.delete(incomingState); // Single-use
  if (entry.platform !== expectedPlatform) return false;
  if (entry.expiresAt <= Date.now()) return false;

  const expectedBuf = Buffer.from(entry.nonceHash, 'utf8');
  const actualBuf = Buffer.from(sha256Hex(cookieNonce), 'utf8');
  return (
    expectedBuf.length === actualBuf.length &&
    crypto.timingSafeEqual(expectedBuf, actualBuf)
  );
}

export function createSessionId(): string {
  return crypto.randomBytes(32).toString('hex');
}

export function savePlatformTokens(
  sessionId: string,
  platform: PublishingPlatform,
  bundle: PlatformTokenBundle
): void {
  if (sessionTokens.size >= 5000) {
    const oldestKey = sessionTokens.keys().next().value;
    if (oldestKey) sessionTokens.delete(oldestKey);
  }
  sessionTokens.set(`${sessionId}:${platform}`, bundle);
}

export function getPlatformTokens(
  sessionId: string | undefined,
  platform: PublishingPlatform
): PlatformTokenBundle | null {
  if (!sessionId) return null;
  return sessionTokens.get(`${sessionId}:${platform}`) ?? null;
}

export function deletePlatformTokens(
  sessionId: string | undefined,
  platform: PublishingPlatform
): boolean {
  if (!sessionId) return false;
  return sessionTokens.delete(`${sessionId}:${platform}`);
}

export function isPlatformConfigured(platform: PublishingPlatform): boolean {
  if (platform === 'youtube') {
    return Boolean(
      process.env['YOUTUBE_CLIENT_ID']?.trim() &&
        process.env['YOUTUBE_CLIENT_SECRET']?.trim()
    );
  }
  return Boolean(
    process.env['INSTAGRAM_APP_ID']?.trim() &&
      process.env['INSTAGRAM_APP_SECRET']?.trim()
  );
}

export function renderOAuthCallbackHtml(
  platform: PublishingPlatform,
  success: boolean,
  errorMessage?: string
): string {
  const payload = success
    ? { type: 'OAUTH_AUTH_SUCCESS', platform }
    : {
        type: 'OAUTH_AUTH_ERROR',
        platform,
        error: errorMessage || 'Authorization failed.',
      };
  const safeJson = JSON.stringify(payload).replace(/</g, '\\u003c');
  const label = platform === 'youtube' ? 'YouTube' : 'Instagram';
  const statusText = success
    ? `${label} account connected. This window will close automatically.`
    : `${label} authorization failed. You can close this window and try again.`;

  return `<!doctype html>
<html>
  <head><meta charset="utf-8" /><title>${label} Authorization</title></head>
  <body style="font-family:system-ui,sans-serif;background:#0f1115;color:#e2e8f0;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:24px;text-align:center;">
    <script>
      (function () {
        var msg = ${safeJson};
        if (window.opener) {
          window.opener.postMessage(msg, window.location.origin);
          window.close();
        } else {
          window.location.href = '/';
        }
      })();
    </script>
    <p>${statusText}</p>
  </body>
</html>`;
}
