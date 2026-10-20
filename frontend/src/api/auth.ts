import { apiFetch } from './client';
import type { AuthUser } from '../auth/AuthContext';

// Backend: ddi_ai/api/routers/auth.py

/** Mirrors ddi_ai.api.auth.MIN_PASSWORD_LENGTH / MAX_PASSWORD_LENGTH. */
export const MIN_PASSWORD_LENGTH = 10;
export const MAX_PASSWORD_LENGTH = 256;

export interface ChangePasswordRequest {
  current_password: string;
  new_password: string;
}

/** GET /api/auth/me */
export function getMe(signal?: AbortSignal): Promise<AuthUser> {
  return apiFetch<AuthUser>('/api/auth/me', { signal });
}

/**
 * POST /api/auth/change-password (204). A wrong current password is a 400,
 * a too-short / unchanged new password a 422, too many attempts a 429.
 */
export async function changePassword(body: ChangePasswordRequest): Promise<void> {
  await apiFetch<null>('/api/auth/change-password', { method: 'POST', body: JSON.stringify(body) });
}

export interface PasswordFormValues {
  current: string;
  next: string;
  confirm: string;
}

export type PasswordFormErrors = Partial<Record<keyof PasswordFormValues, string>>;

/** Client-side checks matching the backend rules. */
export function validatePasswordForm(v: PasswordFormValues): PasswordFormErrors {
  const errors: PasswordFormErrors = {};
  if (!v.current) errors.current = 'Enter your current password.';
  if (v.next.length < MIN_PASSWORD_LENGTH) {
    errors.next = `Use at least ${MIN_PASSWORD_LENGTH} characters.`;
  } else if (v.next.length > MAX_PASSWORD_LENGTH) {
    errors.next = `Use at most ${MAX_PASSWORD_LENGTH} characters.`;
  } else if (v.current && v.next === v.current) {
    errors.next = 'The new password must differ from the current one.';
  }
  if (!errors.next && v.confirm !== v.next) errors.confirm = 'The passwords do not match.';
  return errors;
}
