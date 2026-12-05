import { ApiError, apiFetch, getAccessToken } from '../../api/client';
import { apiUrl } from '../../api/origin';

/**
 * Typed calls for the privacy routes (luim/api/routers/privacy.py, prefix `/api/privacy`).
 *
 * Export and deletion requests need a re-authentication within the last 5 minutes in this
 * Session; without one the server answers 403 `reauth_required` (see `isReauthRequired`).
 */

const BASE = '/api/privacy';

export interface ReauthResult {
  status: 'reauthenticated';
  method: string;
  expires_in: number;
  expires_at: string;
}

export interface PrivacyCategory {
  id: string;
  label: string;
  purpose: string | null;
  retention: string | null;
  retention_key: string | null;
  retention_hours: number | null;
}

export type RequestStatus = 'pending' | 'in_progress' | 'completed' | 'failed' | (string & {});

export interface ExportRequest {
  id: string;
  kind: 'export';
  status: RequestStatus;
  requested_at: string;
  completed_at: string | null;
  expires_at: string | null;
  downloadable: boolean;
}

export interface DeletionRequest {
  id: string;
  kind: 'deletion';
  status: RequestStatus;
  requested_at: string;
  completed_at: string | null;
}

export interface ExportList {
  exports: ExportRequest[];
  export_allowed: boolean;
}

export interface DeletionCreated {
  deletion: DeletionRequest;
  signed_out: boolean;
}

/** `POST /reauth`: password plus the MFA code where MFA is enrolled. */
export function reauthenticate(password: string, code?: string): Promise<ReauthResult> {
  const body: { password: string; code?: string } = { password };
  const trimmed = code?.trim();
  if (trimmed) body.code = trimmed;
  return apiFetch<ReauthResult>(`${BASE}/reauth`, { method: 'POST', body: JSON.stringify(body) });
}

/** `GET /categories`: PII categories with purpose and retention. */
export async function getCategories(): Promise<PrivacyCategory[]> {
  const res = await apiFetch<{ categories: PrivacyCategory[] }>(`${BASE}/categories`);
  return res.categories ?? [];
}

/** `GET /exports`: the caller's exports, newest first, and whether a new one may start. */
export async function listExports(): Promise<ExportList> {
  const res = await apiFetch<ExportList>(`${BASE}/exports`);
  return { exports: res.exports ?? [], export_allowed: Boolean(res.export_allowed) };
}

/** `POST /exports` (needs recent re-authentication). */
export async function requestExport(): Promise<ExportRequest> {
  const res = await apiFetch<{ export: ExportRequest }>(`${BASE}/exports`, { method: 'POST' });
  return res.export;
}

/** `GET /deletions`: the caller's deletion requests, newest first. */
export async function listDeletions(): Promise<DeletionRequest[]> {
  const res = await apiFetch<{ deletions: DeletionRequest[] }>(`${BASE}/deletions`);
  return res.deletions ?? [];
}

/** `POST /deletions` (needs recent re-authentication). Every Session is revoked on success. */
export function requestDeletion(): Promise<DeletionCreated> {
  return apiFetch<DeletionCreated>(`${BASE}/deletions`, {
    method: 'POST',
    body: JSON.stringify({ confirm_irreversible: true }),
  });
}

/** True for the 403 `reauth_required` answer of export and deletion requests. */
export function isReauthRequired(err: unknown): boolean {
  return err instanceof ApiError && err.status === 403 && err.code === 'reauth_required';
}

const DEFAULT_FILENAME = 'ddi-ai-export.zip';

/** Filename from a `Content-Disposition` header, stripped of any path parts. */
export function filenameFromDisposition(header: string | null): string {
  if (!header) return DEFAULT_FILENAME;
  let name: string | undefined;
  const star = /filename\*\s*=\s*(?:UTF-8'[^']*')?([^;]+)/i.exec(header);
  if (star) {
    try {
      name = decodeURIComponent(star[1].trim().replace(/^"|"$/g, ''));
    } catch {
      name = undefined;
    }
  }
  if (!name) {
    const plain = /filename\s*=\s*("([^"]*)"|[^;]+)/i.exec(header);
    name = plain ? (plain[2] ?? plain[1]).trim() : undefined;
  }
  const base = name?.split(/[\\/]/).pop()?.trim();
  return base || DEFAULT_FILENAME;
}

/**
 * `GET /exports/{id}/download`: fetches the archive (bearer token + cookies) and saves it
 * through a temporary object URL. Throws `ApiError` on a failed response.
 */
export async function downloadExport(id: string): Promise<void> {
  const headers = new Headers();
  const token = getAccessToken();
  if (token) headers.set('Authorization', `Bearer ${token}`);
  let response: Response;
  try {
    response = await fetch(apiUrl(`${BASE}/exports/${encodeURIComponent(id)}/download`), {
      method: 'GET',
      headers,
      credentials: 'include',
    });
  } catch {
    throw new ApiError(0, 'Could not reach the server. Check that the backend is running.');
  }
  if (!response.ok) {
    let body: unknown = null;
    try {
      const text = await response.text();
      body = text ? JSON.parse(text) : null;
    } catch {
      body = null;
    }
    throw new ApiError(
      response.status,
      `Download failed with status ${response.status}`,
      body,
      response.headers.get('Retry-After'),
    );
  }
  const blob = await response.blob();
  const filename = filenameFromDisposition(response.headers.get('Content-Disposition'));
  const url = URL.createObjectURL(blob);
  try {
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.rel = 'noopener';
    link.style.display = 'none';
    document.body.appendChild(link);
    link.click();
    link.remove();
  } finally {
    // Give the browser a moment to start the download before releasing the blob.
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}
