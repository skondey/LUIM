/**
 * Display_Name, initials and text helpers for the Dashboard_Shell (Req 20.3, 20.4, 6.10).
 */
import { fallbackDisplayName } from '../profile/preferences';

/** Display_Name length limit, counted in Unicode code points (Req 20.2). */
export const DISPLAY_NAME_MAX = 80;

/** The rule a Display_Name breaks when it cannot be saved (Req 20.8). */
export type DisplayNameProblem = 'empty' | 'too_long' | 'control_characters';

export type DisplayNameCheck = { name: string } | { problem: DisplayNameProblem };

/**
 * Checks a Display_Name for saving: trimmed and NFC-normalised, 1 to 80 code points, with no control
 * characters (Req 20.2, 20.8). Returns the name to store, or the first rule it breaks.
 */
export function checkDisplayName(value: string | null | undefined): DisplayNameCheck {
  if (typeof value !== 'string') return { problem: 'empty' };
  const trimmed = value.normalize('NFC').trim();
  if (trimmed === '') return { problem: 'empty' };
  if (/[\u0000-\u001f\u007f-\u009f]/.test(trimmed)) return { problem: 'control_characters' };
  if (Array.from(trimmed).length > DISPLAY_NAME_MAX) return { problem: 'too_long' };
  return { name: trimmed };
}

/**
 * The value that may be saved as a Display_Name: trimmed and NFC-normalised, 1 to 80 code points,
 * with no control characters. Returns `null` when the value fails any rule.
 */
export function uploadCandidate(value: string | null | undefined): string | null {
  const checked = checkDisplayName(value);
  return 'name' in checked ? checked.name : null;
}

/**
 * The Display_Name to show. A name saved on the server wins. Otherwise a valid name in this browser
 * wins (Req 6.10), and the email's local part is the last choice (Req 20.3).
 */
export function resolveDisplayName(input: {
  serverName: string | null;
  stored: boolean;
  localName: string | null;
  email: string;
}): string {
  if (input.stored && input.serverName) return input.serverName;
  const local = uploadCandidate(input.localName);
  if (local !== null) return local;
  return input.serverName || fallbackDisplayName(input.email);
}

/**
 * Avatar initials: the uppercased first character of each of the first two words of the name (one
 * character for a one-word name). Req 20.4.
 */
export function initials(displayName: string): string {
  const words = displayName.trim().split(/\s+/).filter((word) => word !== '').slice(0, 2);
  return words.map((word) => Array.from(word)[0].toUpperCase()).join('');
}

/** A branding text value, or an empty string when the value is not text. */
export function textValue(values: Readonly<Record<string, unknown>>, name: string): string {
  const value = values[name];
  return typeof value === 'string' ? value : '';
}
