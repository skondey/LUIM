/**
 * Uploads this browser's Display_Name once per dashboard start (Req 6.7, 6.10).
 *
 * When the server holds no Display_Name for the user, the local value (`luim.pref.display_name.<uid>`)
 * is sent with one `PUT /api/me/display-name`. A failed save is not retried in this start. The next
 * page load tries again, because the guard below is in memory only.
 */
import { apiFetch } from '../api/client';
import { WRITE_TIMEOUT_MS, withTimeout } from '../api/timeout';
import { isRecord } from '../branding/util';
import { uploadCandidate } from './identity';

export const DISPLAY_NAME_PATH = '/api/me/display-name';

export type DisplayNameSaveResult = { ok: true; name: string } | { ok: false };

/** Sends one save and resolves with the name the server stored. */
export type PutDisplayName = (name: string) => Promise<string>;

/** The real save: `PUT /api/me/display-name` with a 10 s timeout. */
export const putDisplayName: PutDisplayName = async (name) => {
  const body = await withTimeout(WRITE_TIMEOUT_MS, (signal) =>
    apiFetch<unknown>(DISPLAY_NAME_PATH, {
      method: 'PUT',
      body: JSON.stringify({ display_name: name }),
      signal,
    }),
  );
  return isRecord(body) && typeof body.display_name === 'string' ? body.display_name : name;
};

/** Users whose upload already started during this page load. */
const startedUsers = new Set<string>();

/**
 * Starts the upload for `userId` if it is due. Returns `null` when no request is sent: the server
 * already holds a name, the local value is not a valid name, or an upload already started for this
 * user in this page load. Otherwise returns the promise of the save result.
 */
export function startDisplayNameSync(args: {
  userId: string;
  storedOnServer: boolean;
  localName: string | null;
  put?: PutDisplayName;
}): Promise<DisplayNameSaveResult> | null {
  if (args.storedOnServer || startedUsers.has(args.userId)) return null;
  const name = uploadCandidate(args.localName);
  if (name === null) return null;
  startedUsers.add(args.userId);
  const put = args.put ?? putDisplayName;
  return new Promise<string>((resolve) => resolve(put(name))).then(
    (stored): DisplayNameSaveResult => ({ ok: true, name: stored }),
    (): DisplayNameSaveResult => ({ ok: false }),
  );
}
