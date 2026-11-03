/**
 * The caller's Video_Player preferences (ddi_ai/api/routers/me.py):
 * `GET /api/me/preferences` and `PUT /api/me/preferences`, body
 * `{"playback_speed": 0.75 | 1 | 1.25}`. Nothing saved reads as 1x (Req 4.1, 4.5).
 */
import { initialSpeed, type Speed } from '../courses/speed';
import { apiFetch } from './client';

export const PREFERENCES_PATH = '/api/me/preferences';

interface PreferencesBody {
  playback_speed?: unknown;
}

/** The saved playback speed; any missing or unknown value becomes 1. */
export async function getPlaybackSpeed(): Promise<Speed> {
  const body = await apiFetch<PreferencesBody | null>(PREFERENCES_PATH);
  return initialSpeed(body?.playback_speed);
}

/** Save the playback speed for this account; resolves to the speed the server stored. */
export async function savePlaybackSpeed(speed: Speed): Promise<Speed> {
  const body = await apiFetch<PreferencesBody | null>(PREFERENCES_PATH, {
    method: 'PUT',
    body: JSON.stringify({ playback_speed: speed }),
  });
  return initialSpeed(body?.playback_speed ?? speed);
}
