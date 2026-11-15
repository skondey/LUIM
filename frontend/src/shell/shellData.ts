/**
 * `GET /api/me/shell`: the data the Dashboard_Shell needs at start (ddi_ai/api/routers/me.py,
 * ShellOut). Reads time out after 5 s (Req 8.5, 20.3).
 */
import { apiFetch } from '../api/client';
import { READ_TIMEOUT_MS, withTimeout } from '../api/timeout';
import { isRecord } from '../branding/util';

export const SHELL_PATH = '/api/me/shell';

export interface ShellBody {
  display_name: string;
  display_name_stored: boolean;
  /** `app.environment`, or `null` when it is exactly `production` (Req 7.10, 7.11). */
  environment: string | null;
  nav: { allowed: string[] };
  latest_run_id: string | null;
}

/** Checks a `/api/me/shell` body. Returns `null` when any field has the wrong type. */
export function parseShellBody(body: unknown): ShellBody | null {
  if (!isRecord(body)) return null;
  const nav = body.nav;
  if (typeof body.display_name !== 'string') return null;
  if (typeof body.display_name_stored !== 'boolean') return null;
  if (body.environment !== null && typeof body.environment !== 'string') return null;
  if (!isRecord(nav) || !Array.isArray(nav.allowed)) return null;
  if (!nav.allowed.every((item) => typeof item === 'string')) return null;
  if (body.latest_run_id !== null && typeof body.latest_run_id !== 'string') return null;
  return {
    display_name: body.display_name,
    display_name_stored: body.display_name_stored,
    environment: body.environment,
    nav: { allowed: [...(nav.allowed as string[])] },
    latest_run_id: body.latest_run_id,
  };
}

/** Loads the shell data. Rejects on a failed, timed-out or malformed response. */
export async function fetchShell(): Promise<ShellBody> {
  const body = await withTimeout(READ_TIMEOUT_MS, (signal) => apiFetch<unknown>(SHELL_PATH, { signal }));
  const parsed = parseShellBody(body);
  if (parsed === null) throw new Error('malformed shell response');
  return parsed;
}
