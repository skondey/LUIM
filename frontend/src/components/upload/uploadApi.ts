/** Upload enrollment API (task 31.2). Backend: luim/api/routers/voice_upload.py */
import { ApiError, apiFetch, getAccessToken } from '../../api/client';
import { apiUrl } from '../../api/origin';

export const ACCEPTED_EXTENSIONS = ['.mp4', '.m4a', '.mp3', '.wav', '.flac', '.ogg'];
/** File picker filter; MP4 video is accepted (the audio track is extracted server-side). */
export const ACCEPT_ATTR = ['audio/*', 'video/mp4', ...ACCEPTED_EXTENSIONS].join(',');
export const ACCEPTED_FORMATS_TEXT =
  'MP4, M4A, MP3, WAV, FLAC or OGG — at least 1 minute of clear speech, ideally 3–5 minutes, only your voice';

/** 403 from the consent check: the id is unknown or belongs to another account. */
export function isConsentNotFoundError(err: unknown): boolean {
  return (
    err instanceof ApiError &&
    err.status === 403 &&
    err.message.toLowerCase().startsWith('no signed consent found')
  );
}

export interface UploadClip {
  id: string;
  start_s: number;
  end_s: number;
  duration_s: number;
  quality_score: number;
  snr_db: number;
  speaker_similarity: number | null;
  flagged: boolean;
  recommended: boolean;
  warnings: string[];
  audio_url: string;
}

export interface UploadResult {
  upload_id: string;
  profile_name: string;
  status: string;
  format: string;
  decoder: string;
  duration_seconds: number;
  vad: string;
  speaker_check: string;
  clips: UploadClip[];
  warnings: string[];
  profile_id?: string | null;
}

export interface ApproveResult {
  profile_id: string;
  status: string;
  cloned: boolean;
  quality_score: number | null;
  duration_seconds: number;
  warnings: string[];
}

export function hasAcceptedExtension(name: string): boolean {
  const lower = name.toLowerCase();
  return ACCEPTED_EXTENSIONS.some((ext) => lower.endsWith(ext));
}

/** Multipart upload via XHR so upload progress (0..1) can be reported. */
export function uploadRecording(
  file: File,
  consentId: string,
  profileName: string,
  onProgress: (fraction: number) => void,
): Promise<UploadResult> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append('file', file, file.name);
    form.append('consent_id', consentId);
    form.append('profile_name', profileName);
    const xhr = new XMLHttpRequest();
    xhr.open('POST', apiUrl('/api/voice/enroll/upload'));
    xhr.setRequestHeader('Accept', 'application/json');
    const token = getAccessToken();
    if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded / e.total);
    };
    xhr.onerror = () => reject(new ApiError(0, 'Could not reach the server. Check that the backend is running.'));
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = xhr.responseText ? JSON.parse(xhr.responseText) : null;
      } catch {
        body = xhr.responseText;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(body as UploadResult);
        return;
      }
      const detail = body && typeof body === 'object' && 'detail' in body ? (body as { detail: unknown }).detail : null;
      reject(new ApiError(xhr.status, typeof detail === 'string' ? detail : `Upload failed (${xhr.status})`, body));
    };
    xhr.send(form);
  });
}

/** Clip audio needs the Authorization header, so it is fetched as a blob for <audio>. */
export async function fetchClipAudioUrl(path: string, signal?: AbortSignal): Promise<string> {
  const headers = new Headers();
  const token = getAccessToken();
  if (token) headers.set('Authorization', `Bearer ${token}`);
  const res = await fetch(apiUrl(path), { headers, signal });
  if (!res.ok) throw new ApiError(res.status, `Could not load clip audio (${res.status})`);
  return URL.createObjectURL(await res.blob());
}

/** `attestOwnVoice`: the speaker ticked "This is my own voice…"; the backend clones and activates right away. */
export function approveClips(
  uploadId: string,
  clipIds: string[],
  includeFlagged: boolean,
  attestOwnVoice = false,
): Promise<ApproveResult> {
  return apiFetch<ApproveResult>(`/api/voice/uploads/${encodeURIComponent(uploadId)}/approve`, {
    method: 'POST',
    body: JSON.stringify({ clip_ids: clipIds, include_flagged: includeFlagged, attest_own_voice: attestOwnVoice }),
  });
}
