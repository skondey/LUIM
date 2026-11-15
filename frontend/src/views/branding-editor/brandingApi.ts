/**
 * Typed client for the branding endpoints the Branding_Editor uses (design Part D). Reads use the
 * 5 s limit and writes the 10 s limit of `api/timeout.ts`. Responses are returned as received: the
 * caller checks them with the branding parsers before using them.
 */
import { apiFetch, ApiError } from '../../api/client';
import { READ_TIMEOUT_MS, REQUEST_TIMEOUT_CODE, WRITE_TIMEOUT_MS, withTimeout } from '../../api/timeout';
import { EFFECTIVE_PATH } from '../../branding/BrandingProvider';
import { PUBLIC_BRANDING_PATH } from '../../branding/PublicBrandingProvider';
import { isRecord } from '../../branding/util';

export const ME_BRANDING_PATH = '/api/me/branding';
export const ADMIN_BRANDING_PATH = '/api/admin/branding';

export type AssetRole = 'logo' | 'brand_mark' | 'hero_art';

/** Reads the signed-in user's Effective_Branding (`GET /api/branding/effective`). */
export function readEffective(): Promise<unknown> {
  return withTimeout(READ_TIMEOUT_MS, (signal) => apiFetch<unknown>(EFFECTIVE_PATH, { signal }));
}

/** Reads the public fields, Org_Branding else Default_Branding (`GET /api/branding/public`). */
export function readPublic(): Promise<unknown> {
  return withTimeout(READ_TIMEOUT_MS, (signal) => apiFetch<unknown>(PUBLIC_BRANDING_PATH, { signal }));
}

/** Reads the stored Org_Branding for an Admin (`GET /api/admin/branding`). */
export function readAdmin(): Promise<unknown> {
  return withTimeout(READ_TIMEOUT_MS, (signal) => apiFetch<unknown>(ADMIN_BRANDING_PATH, { signal }));
}

function send(method: 'PATCH' | 'POST', path: string, body: unknown): Promise<unknown> {
  return withTimeout(WRITE_TIMEOUT_MS, (signal) =>
    apiFetch<unknown>(path, { method, body: JSON.stringify(body), signal }),
  );
}

function upload(basePath: string, role: AssetRole, file: File, version: number): Promise<unknown> {
  const form = new FormData();
  form.append('file', file);
  form.append('version', String(version));
  return withTimeout(WRITE_TIMEOUT_MS, (signal) =>
    apiFetch<unknown>(`${basePath}/${role}`, { method: 'POST', body: form, signal }),
  );
}

/** Saves a partial User_Branding_Override. `null` clears a field. */
export function saveMine(version: number, fields: Readonly<Record<string, unknown>>): Promise<unknown> {
  return send('PATCH', ME_BRANDING_PATH, { version, fields });
}

/** Resets the user's override to the organisation branding. */
export function resetMine(version: number): Promise<unknown> {
  return send('POST', `${ME_BRANDING_PATH}/reset`, { version });
}

/** Uploads the user's Logo, Brand_Mark or Hero_Art. The server saves the field at once. */
export function uploadMine(role: AssetRole, file: File, version: number): Promise<unknown> {
  return upload(`${ME_BRANDING_PATH}/assets`, role, file, version);
}

/** Saves a partial Org_Branding submission, `locked_fields` included. */
export function saveAdmin(version: number, fields: Readonly<Record<string, unknown>>): Promise<unknown> {
  return send('PATCH', ADMIN_BRANDING_PATH, { version, fields });
}

/** Resets Org_Branding to the LUIM defaults. */
export function resetAdmin(version: number): Promise<unknown> {
  return send('POST', `${ADMIN_BRANDING_PATH}/reset`, { version });
}

/** Uploads an Org Logo, Brand_Mark or Hero_Art. The server saves the field at once. */
export function uploadAdmin(role: AssetRole, file: File, version: number): Promise<unknown> {
  return upload(`${ADMIN_BRANDING_PATH}/assets`, role, file, version);
}

/** True for the 409 answer: the stored version moved on. */
export function isVersionConflict(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409;
}

/** True when the client gave up waiting (the 10 s or 5 s limit). */
export function isTimedOut(error: unknown): boolean {
  return error instanceof ApiError && error.code === REQUEST_TIMEOUT_CODE;
}

/** One failing field of a 422 answer. */
export interface RejectedField {
  name: string;
  message: string;
}

/** One failing Contrast_Pair of a 422 answer, with the server's rounded ratio. */
export interface RejectedPair {
  foreground: string;
  background: string;
  ratio: number;
  required: number;
}

/** The field and pair failures of a 422 answer, or `null` for any other error. */
export function rejectionOf(error: unknown): { fields: RejectedField[]; pairs: RejectedPair[] } | null {
  if (!(error instanceof ApiError) || error.status !== 422 || !isRecord(error.detail)) return null;
  const body = error.detail;
  const fields: RejectedField[] = [];
  if (Array.isArray(body.fields)) {
    for (const item of body.fields) {
      if (isRecord(item) && typeof item.name === 'string') {
        fields.push({ name: item.name, message: typeof item.message === 'string' ? item.message : 'Not valid.' });
      }
    }
  }
  const pairs: RejectedPair[] = [];
  if (Array.isArray(body.pairs)) {
    for (const item of body.pairs) {
      if (
        isRecord(item) &&
        typeof item.foreground === 'string' &&
        typeof item.background === 'string' &&
        typeof item.ratio === 'number' &&
        typeof item.required === 'number'
      ) {
        pairs.push({
          foreground: item.foreground,
          background: item.background,
          ratio: item.ratio,
          required: item.required,
        });
      }
    }
  }
  return { fields, pairs };
}
