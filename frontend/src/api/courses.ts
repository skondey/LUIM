import { ApiError, apiFetch, getAccessToken } from './client';
import { normaliseCost, type RunSnapshot } from '../runs/runEvents';

// Voice profiles live in ./voice; re-exported here for the course form.
export { listVoices, type VoiceProfileSummary as VoiceSummary } from './voice';

// ------------------------------------------------------------ generation runs
// Backend: ddi_ai/api/routers/courses.py (POST /api/courses/generate) and runs.py.

/** `plan` is the API alias of `plan-only`; the server echoes the canonical name. */
export type RunMode = 'plan' | 'plan-only' | 'auto' | 'review';
export type CourseLevel = 'beginner' | 'intermediate' | 'advanced';

export type DemoEmphasis = 'balanced' | 'demo_heavy';
export type VisualStyle = 'brand_gradient' | 'photo' | 'solid';

/** Narrator of a course: Luim's voice, one of the caller's voice profiles, or an ElevenLabs library voice. */
export type VoiceMode = 'luim' | 'profile' | 'provider';

/** `voice` of the generate request. Sent instead of `voice_profile_id`. */
export interface VoiceChoice {
  mode: VoiceMode;
  profile_id?: string;
  provider?: 'elevenlabs';
  provider_voice_id?: string;
}

/** `certification` of the generate request. */
export interface CertificationOptions {
  enabled: boolean;
  exam_name: string | null;
}

/** Server-side limits of the program options (ddi_ai/api/routers/courses.py). */
export const PROGRAM_LIMITS = {
  program: 200,
  audience: 200,
  prerequisites: 500,
  goals: 10,
  goalLength: 200,
  topics: 20,
  topicLength: 120,
  hours: 500,
  examName: 200,
} as const;

/** Mirrors `GenerateRequest` (extra fields are rejected with 422). */
export interface GenerateCourseRequest {
  program: string;
  level?: CourseLevel;
  /** ISO code, e.g. "en" or "pt-BR". */
  language?: string;
  hours?: number;
  mode?: RunMode;
  /** Legacy narrator field. The Create form sends `voice` instead. */
  voice_profile_id?: string;
  /** USD; may only lower the configured per-run ceiling. */
  cost_cap?: number;
  // Program options, stored in run.params for the researcher/architect.
  audience?: string;
  goals?: string[];
  prerequisites?: string;
  focus_topics?: string[];
  exclude_topics?: string[];
  /** Server default: true. */
  include_quizzes?: boolean;
  /** Server default: true. */
  include_labs?: boolean;
  /** Server default: 'demo_heavy'. */
  demo_emphasis?: DemoEmphasis;
  /** Server default: 'brand_gradient'. */
  visual_style?: VisualStyle;
  // Course options (run params). Never send `voice` together with `voice_profile_id`.
  /** Animated style for children's courses. Server default: false. */
  children_animation?: boolean;
  /** Server default: `{ mode: 'luim' }`. */
  voice?: VoiceChoice;
  /** Server default: disabled. */
  certification?: CertificationOptions;
  /** Server default: true. false skips the sandbox labs and demo recordings for this run. */
  labs?: boolean;
  /** Sub-options of `labs`. Each defaults to true on the server and applies only while `labs` is on. */
  lab_options?: LabOptions;
}

/** `lab_options` of the generate request. Only the keys `sandboxes` and `demos`. */
export interface LabOptions {
  sandboxes?: boolean;
  demos?: boolean;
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
  /** Current_Run outline flags. Null means the course has no completed current run. */
  current_run_sandbox_labs?: boolean | null;
  current_run_certification?: boolean | null;
  exam_settings?: {
    question_count: number;
    pass_mark: number;
  } | null;
  /** Per lesson id; `available: false` (failed quality checks) carries a message to show instead (Req 32.6). */
  lesson_availability?: Record<string, LessonAvailability>;
}

export interface LessonAvailability {
  available: boolean;
  status: string;
  message?: string;
}

export function listCourses(signal?: AbortSignal): Promise<CourseSummary[]> {
  return apiFetch<CourseSummary[]>('/api/courses', { signal });
}

export function getCourse(slug: string, signal?: AbortSignal): Promise<CourseDetail> {
  return apiFetch<CourseDetail>(`/api/courses/${encodeURIComponent(slug)}`, { signal });
}

// ------------------------------------------------------------ course metadata edit

/** Editable metadata (GET /api/courses/{slug}/meta, PATCH /api/courses/{slug} response). */
export interface CourseMeta {
  slug: string;
  title: string;
  subtitle: string | null;
  description: string | null;
  level: CourseLevel | null;
  language: string;
  program_name?: string;
  updated_at?: string;
}

/** Only the fields present are changed; `null`/'' clears subtitle/description. */
export interface CourseUpdateRequest {
  title?: string;
  subtitle?: string | null;
  description?: string | null;
  level?: CourseLevel;
  language?: string;
}

export const COURSE_META_LIMITS = { title: 500, subtitle: 300, description: 5000 } as const;

export function getCourseMeta(slug: string, signal?: AbortSignal): Promise<CourseMeta> {
  return apiFetch<CourseMeta>(`/api/courses/${encodeURIComponent(slug)}/meta`, { signal });
}

/** PATCH /api/courses/{slug} (admin/lecturer). */
export function updateCourse(slug: string, body: CourseUpdateRequest): Promise<CourseMeta> {
  return apiFetch<CourseMeta>(`/api/courses/${encodeURIComponent(slug)}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  });
}

/** Only the fields that differ from `original` (trimmed); empty object = nothing to save. */
export function diffCourseMeta(
  original: Pick<CourseMeta, 'title' | 'subtitle' | 'description' | 'level' | 'language'>,
  edited: { title: string; subtitle: string; description: string; level: string; language: string },
): CourseUpdateRequest {
  const out: CourseUpdateRequest = {};
  const title = edited.title.trim();
  if (title !== (original.title ?? '')) out.title = title;
  const subtitle = edited.subtitle.trim();
  if (subtitle !== (original.subtitle ?? '')) out.subtitle = subtitle || null;
  const description = edited.description.trim();
  if (description !== (original.description ?? '')) out.description = description || null;
  if (edited.level && edited.level !== (original.level ?? '')) out.level = edited.level as CourseLevel;
  const language = edited.language.trim();
  if (language && language !== (original.language ?? '')) out.language = language;
  return out;
}

// ------------------------------------------------------------ course edits after creation
// Backend: ddi_ai/api/routers/courses.py and ddi_ai/api/course_edits.py (owner or Admin only).

/** `narration/narrator.json` of the course: a stock voice or a voice profile. */
export interface NarratorInfo {
  kind?: string;
  voice_profile_id?: string;
  name?: string;
  version?: number;
  provider?: string;
  voice_id?: string;
  label?: string;
}

/** GET /api/courses/{slug}/voice */
export interface CourseVoiceInfo {
  slug: string;
  narrator: NarratorInfo | null;
  run_voice_profile_id: string | null;
  /** The caller owns the course or is an Admin. */
  can_edit: boolean;
  /** Why no edit can start right now (a run in progress, no generation run, Custom_Course). */
  edit_blocked_reason: string | null;
}

export interface TalkOnlyCheck {
  checked: boolean;
  lesson_ids: string[];
  llm_usd?: string;
  elevenlabs_credits?: number;
  /** Type this to rewrite the talk-only hands-on scripts first. */
  confirmation_phrase?: string;
  declined_reason?: string;
}

/** POST /api/courses/{slug}/voice without `confirm` (200). Nothing is queued yet. */
export interface VoiceChangeEstimate {
  estimate_id: string;
  voice_profile_id: string;
  voice_name: string;
  voice_version: number;
  provider: string;
  current_narrator: NarratorInfo | null;
  characters: number;
  elevenlabs_credits: number;
  /** Decimal string; null when no price is configured (none is assumed). */
  usd: string | null;
  usd_known: boolean;
  credit_cap: number | null;
  within_credit_cap: boolean;
  lessons: number;
  lessons_with_scripts: number;
  lessons_without_scripts: string[];
  talk_only_hands_on: TalkOnlyCheck;
  expires_at: string;
}

/** 202 answer of every edit that starts a run. */
export interface CourseEditRun {
  run_id: string;
  status: string;
  status_url: string;
  events_url: string;
  slug: string;
  lesson_ids?: string[];
  voice_profile_id?: string;
  force_scripts?: boolean;
  talk_only_declined?: string[];
}

export type LessonTypeName = 'intro' | 'theory' | 'hands-on' | 'demo' | 'lab' | 'review' | 'summary';

export const LESSON_TYPES: { value: LessonTypeName; label: string }[] = [
  { value: 'theory', label: 'Theory' },
  { value: 'hands-on', label: 'Hands-on' },
  { value: 'demo', label: 'Demo' },
  { value: 'lab', label: 'Lab' },
  { value: 'intro', label: 'Introduction' },
  { value: 'review', label: 'Review' },
  { value: 'summary', label: 'Summary' },
];

export const COURSE_EDIT_LIMITS = {
  lessonTitle: 500,
  lessonSummary: 2000,
  instructionsMin: 10,
  instructionsMax: 4000,
  lessonsPerSection: 8,
  minLessonsNewSection: 4,
} as const;

export interface LessonDraft {
  title: string;
  summary?: string;
  type?: LessonTypeName;
  duration_minutes?: number;
}

/** POST /api/courses/{slug}/lessons: `section_id` (existing section number) or `new_section` (4-8 lessons). */
export interface AddLessonsRequest extends Partial<LessonDraft> {
  section_id?: number;
  new_section?: { title: string; summary?: string };
  lessons?: LessonDraft[];
}

export interface AddLessonsResponse extends CourseEditRun {
  lesson_ids: string[];
  lesson_id: string | null;
  section: number;
}

const coursePath = (slug: string) => `/api/courses/${encodeURIComponent(slug)}`;

export function getCourseVoice(slug: string, signal?: AbortSignal): Promise<CourseVoiceInfo> {
  return apiFetch<CourseVoiceInfo>(`${coursePath(slug)}/voice`, { signal });
}

/** Step 1: the estimate (characters, ElevenLabs credits, USD when priced). */
export function estimateVoiceChange(slug: string, voiceProfileId: string): Promise<VoiceChangeEstimate> {
  return apiFetch<VoiceChangeEstimate>(`${coursePath(slug)}/voice`, {
    method: 'POST',
    body: JSON.stringify({ voice_profile_id: voiceProfileId }),
  });
}

/** Step 2: confirm the estimate; queues a run that re-narrates the course in this voice (202). */
export function confirmVoiceChange(
  slug: string,
  voiceProfileId: string,
  estimateId: string,
  rewriteTalkOnlyPhrase?: string,
): Promise<CourseEditRun> {
  const body: Record<string, unknown> = { voice_profile_id: voiceProfileId, confirm: true, estimate_id: estimateId };
  if (rewriteTalkOnlyPhrase) body.rewrite_talk_only_phrase = rewriteTalkOnlyPhrase;
  return apiFetch<CourseEditRun>(`${coursePath(slug)}/voice`, { method: 'POST', body: JSON.stringify(body) });
}

export function addLessons(slug: string, body: AddLessonsRequest): Promise<AddLessonsResponse> {
  return apiFetch<AddLessonsResponse>(`${coursePath(slug)}/lessons`, { method: 'POST', body: JSON.stringify(body) });
}

/** POST /api/courses/{slug}/lessons/{lessonId}/content: extend one lesson (only it is regenerated). */
export function extendLesson(slug: string, lessonId: string, instructions: string): Promise<CourseEditRun> {
  return apiFetch<CourseEditRun>(`${coursePath(slug)}/lessons/${encodeURIComponent(lessonId)}/content`, {
    method: 'POST',
    body: JSON.stringify({ instructions }),
  });
}

/** "Voice name v1" / "Stock voice (piper)" for a narrator record. */
export function describeNarrator(n: NarratorInfo | null | undefined): string {
  if (!n) return 'No narration yet';
  if (n.kind === 'profile') {
    const name = n.name ?? n.voice_profile_id ?? 'Voice profile';
    return n.version ? `${name} v${n.version}` : name;
  }
  const what = n.label ?? n.voice_id;
  const provider = n.provider ? ` (${n.provider})` : '';
  return `Stock voice${what ? `: ${what}` : ''}${provider}`;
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

// ------------------------------------------------------------ quiz grading
// Backend: ddi_ai/api/routers/quiz_grading.py. The server scores the responses with the
// quiz's Answer_Key; the answers and explanations come back only in this response.

/** Responses by question id: option ids (single/multiple), item order (ordering) or typed text (text). */
export type QuizSubmissionAnswers = Record<string, string | string[]>;

/** One question of a graded quiz. `correct_answer` and `explanation` appear only after submission. */
export interface QuizQuestionResult {
  question_id: string;
  answered: boolean;
  correct: boolean;
  earned: number;
  points: number;
  /** Short answers: the keyword score is a first pass only. */
  needs_review: boolean;
  /** Correct option ids, or the correct item order for an ordering question. */
  correct_answer: string[] | null;
  explanation: string | null;
}

/** Response of POST /api/courses/{slug}/quizzes/{quizId}/submissions. */
export interface QuizScore {
  quiz_id: string;
  earned: number;
  total: number;
  /** 0..1 */
  score: number;
  passed: boolean;
  pass_threshold: number;
  results: QuizQuestionResult[];
  unknown_question_ids: string[];
}

/** Grades a quiz on the server. Resolves with the score, per-question results and review answers. */
export function submitQuizResponses(
  slug: string,
  quizId: string,
  answers: QuizSubmissionAnswers,
): Promise<QuizScore> {
  return apiFetch<QuizScore>(`${coursePath(slug)}/quizzes/${encodeURIComponent(quizId)}/submissions`, {
    method: 'POST',
    body: JSON.stringify({ answers }),
  });
}
