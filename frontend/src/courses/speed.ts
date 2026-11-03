/**
 * Video_Player playback speeds (Req 4.1, 4.5).
 * Mirrors PLAYBACK_SPEEDS in ddi_ai/accounts/preferences.py.
 */

export const SPEEDS = [0.75, 1, 1.25] as const;

export type Speed = (typeof SPEEDS)[number];

export const DEFAULT_SPEED: Speed = 1;

/** True only for a number exactly equal to one of SPEEDS (no string or near-miss coercion). */
export function isSpeed(x: unknown): x is Speed {
  return typeof x === 'number' && (SPEEDS as readonly number[]).includes(x);
}

/** The stored speed when it is one of SPEEDS; otherwise 1x (Req 4.1). */
export function initialSpeed(stored: unknown): Speed {
  return isSpeed(stored) ? stored : DEFAULT_SPEED;
}

/** Display label, e.g. "0.75×", "1×", "1.25×". */
export function speedLabel(s: Speed): string {
  return `${s}×`;
}
