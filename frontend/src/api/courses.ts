import { ApiError, apiFetch, getAccessToken } from './client';
import { normaliseCost, type RunSnapshot } from '../runs/runEvents';

// Voice profiles live in ./voice; re-exported here for the course form.
export { listVoices, type VoiceProfileSummary as VoiceSummary } from './voice';

// ------------------------------------------------------------ generation runs
// Backend: ddi_ai/api/routers/courses.py (POST /api/courses/generate) and runs.py.

/** `plan` is the API alias of `plan-only`; the server echoes the canonical name. */
export type RunMode = 'plan' | 'plan-only' | 'auto' | 'review';
export type CourseLevel = 'beginner' | 'intermediate' | 'advanced';

/** Mirrors `GenerateRequest` (extra fields are rejected with 422). */
export interface GenerateCourseRequest {
  program: string;
  level?: CourseLevel;
  /** ISO code, e.g. "en" or "pt-BR". */
  language?: string;
  hours?: number;
  mode?: RunMode;
  voice_profile_id?: string;
  /** USD; may only lower the configured per-run ceiling. */
  cost_cap?: number;
}

export interface GenerateCourseResponse {
  run_id: string;
  status: string;
  mode: Exclude<RunMode, 'plan'>;
  status_url: string;
  events_url: string;
}

export interface ApproveRunResponse {
  run_id: string;
  status: string;
  events_url: string;
}

/** POST /api/courses/generate (202) */
export function generateCourse(body: GenerateCourseRequest): Promise<GenerateCourseResponse> {
  return apiFetch<GenerateCourseResponse>('/api/courses/generate', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

/** GET /api/runs/{id}. The server sends `cost_usd` as a decimal string; it is normalised to a number. */
export async function getRun(runId: string, signal?: AbortSignal): Promise<RunSnapshot> {
  const raw = await apiFetch<Omit<RunSnapshot, 'cost_usd'> & { cost_usd: string | number | null }>(
    `/api/runs/${encodeURIComponent(runId)}`,
    { signal },
  );
  return { ...raw, cost_usd: normaliseCost(raw.cost_usd) };
}

/** POST /api/runs/{id}/approve (review mode; 409 when the run is not awaiting approval). */
export function approveRun(runId: string): Promise<ApproveRunResponse> {
  return apiFetch<ApproveRunResponse>(`/api/runs/${encodeURIComponent(runId)}/approve`, { method: 'POST' });
}

/**
 * WS /api/runs/{id}/events. Browsers cannot set headers on WebSocket, so the
 * access token goes in the `token` query param (what the backend reads).
 * Same origin as the page; the Vite dev proxy forwards /api with ws: true.
 */
export function runEventsUrl(
  runId: string,
  token?: string | null,
  location: Pick<Location, 'protocol' | 'host'> = window.location,
): string {
  const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const query = token ? `?token=${encodeURIComponent(token)}` : '';
  return `${scheme}//${location.host}/api/runs/${encodeURIComponent(runId)}/events${query}`;
}

// ------------------------------------------------------------ course catalogue

export interface CourseSummary {
  slug: string;
  title: string;
  program_name: string;
  level: string;
  language: string;
  status: string;
  seasons: number;
  updated_at: string;
}

export interface Lesson {
  id: string;
  title: string;
  duration_minutes?: number;
  summary?: string;
}

export interface Season {
  number: number;
  title: string;
  lessons: Lesson[];
}

export interface CourseDetail {
  course: {
    slug: string;
    title: string;
    seasons: Season[];
    capstone?: { title?: string; brief?: string } | null;
  };
  assets: { key: string; path: string }[];
}

export function listCourses(signal?: AbortSignal): Promise<CourseSummary[]> {
  return apiFetch<CourseSummary[]>('/api/courses', { signal });
}

export function getCourse(slug: string, signal?: AbortSignal): Promise<CourseDetail> {
  return apiFetch<CourseDetail>(`/api/courses/${encodeURIComponent(slug)}`, { signal });
}

/** URL of a stored course file; `path` segments are encoded individually. */
export function courseFileUrl(slug: string, path: string): string {
  const encoded = path.split('/').map(encodeURIComponent).join('/');
  return `/api/courses/${encodeURIComponent(slug)}/files/${encoded}`;
}

/** JSON course file (quizzes, widgets) through the regular authed client. */
export function getCourseJson<T>(slug: string, path: string, signal?: AbortSignal): Promise<T> {
  return apiFetch<T>(courseFileUrl(slug, path), { signal });
}

/**
 * Binary course file (video, captions) as a Blob with the bearer header.
 * Tokens are never put in the URL, so <video>/<track> get an object URL instead.
 * Note: this downloads the whole file before playback. For long lectures the same
 * endpoint supports HTTP Range requests, so a fetch + MediaSource streaming player
 * can be swapped in later without backend changes.
 */
export async function fetchCourseFileBlob(slug: string, path: string, signal?: AbortSignal): Promise<Blob> {
  const token = getAccessToken();
  const headers = new Headers();
  if (token) headers.set('Authorization', `Bearer ${token}`);
  let response: Response;
  try {
    response = await fetch(courseFileUrl(slug, path), { headers, signal });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err;
    throw new ApiError(0, 'Could not reach the server. Check that the backend is running.');
  }
  if (!response.ok) {
    throw new ApiError(response.status, response.status === 404 ? 'File not found.' : `Request failed with status ${response.status}`);
  }
  return response.blob();
}
