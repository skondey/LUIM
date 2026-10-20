/**
 * Per-user UI preferences kept in localStorage (no server-side preference store yet).
 * Keys are scoped by user id so two accounts on one browser do not share defaults.
 * Every accessor tolerates a missing/blocked storage (private mode, tests) and returns null.
 */

const PREFIX = 'ddi-ai.pref';

export const prefKey = (name: string, userId?: string | null) => `${PREFIX}.${name}.${userId || 'anon'}`;

function storage(): Storage | null {
  try {
    return typeof window !== 'undefined' ? window.localStorage : null;
  } catch {
    return null;
  }
}

function read(key: string): string | null {
  try {
    return storage()?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

function write(key: string, value: string | null): void {
  try {
    const s = storage();
    if (!s) return;
    if (value) s.setItem(key, value);
    else s.removeItem(key);
  } catch {
    /* storage full or blocked: preferences are best effort */
  }
}

/** Default narration voice for new programs ('' / null = stock voice). */
export function getDefaultVoiceId(userId?: string | null): string | null {
  return read(prefKey('default_voice', userId));
}

export function setDefaultVoiceId(userId: string | null | undefined, voiceId: string | null): void {
  write(prefKey('default_voice', userId), voiceId);
}

/** Most recent generation run started or opened by this user (sidebar "Runs" link). */
export function getLastRunId(userId?: string | null): string | null {
  return read(prefKey('last_run', userId));
}

export function setLastRunId(userId: string | null | undefined, runId: string | null): void {
  write(prefKey('last_run', userId), runId);
}

/** Display name (Profile page); falls back to the email's local part. */
export function getDisplayName(userId?: string | null): string | null {
  return read(prefKey('display_name', userId));
}

export function setDisplayName(userId: string | null | undefined, name: string | null): void {
  write(prefKey('display_name', userId), name ? name.trim().slice(0, 80) || null : null);
}

export function fallbackDisplayName(email: string | undefined | null): string {
  if (!email) return '';
  const local = email.split('@')[0] ?? '';
  return local
    .split(/[._-]+/)
    .filter(Boolean)
    .map((p) => p.charAt(0).toUpperCase() + p.slice(1))
    .join(' ');
}

/** Run id from a path like /runs/<id> (null for anything else). */
export function runIdFromPath(pathname: string): string | null {
  const m = /^\/runs\/([^/]+)\/?$/.exec(pathname);
  if (!m) return null;
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return null;
  }
}
