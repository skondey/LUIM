/**
 * Typed client for the learning routes (design Part D and E): `/api/learning/*`,
 * `/api/search/courses` and `/api/me/notifications`.
 *
 * Types follow `ddi_ai/api/routers/learning.py`, `search.py` and `me.py` and the services they
 * call. Reads time out after 5 s and writes after 10 s (`api/timeout.ts`). A timeout rejects with
 * `ApiError` code `request_timeout`. Other failures reject with the `ApiError` from `api/client.ts`.
 */
import { apiFetch } from '../api/client';
import { READ_TIMEOUT_MS, WRITE_TIMEOUT_MS, withTimeout } from '../api/timeout';

// ------------------------------------------------------------------ types

/** Milestone_Text source: the learner's own text, the Default, or unavailable when it cannot be read. */
export type MilestoneSource = 'user' | 'default' | 'unavailable';

/** Card fields of a course (`LearningCourse.card()`, Req 12.5). */
export interface CourseCard {
  slug: string;
  title: string;
  level: string | null;
  hours: number | null;
  seasons: number;
  icon: string;
}

/** One course of `GET /api/learning/courses`. */
export interface LearningCourseItem extends CourseCard {
  progress: number;
  last_event_at: string | null;
  saved: boolean;
  completed_on: string | null;
}

export interface MyLearningResponse {
  courses: LearningCourseItem[];
}

/** `GET /api/learning/courses/{slug}`. */
export interface CourseProgressResponse {
  progress: number;
  completed_lesson_ids: string[];
  saved: boolean;
  completed_on: string | null;
}

export interface WeekStats {
  days: number;
  goal: number;
  milestone_text: string;
  milestone_source: MilestoneSource;
}

/** `GET /api/learning/stats`. */
export interface LearningStatsResponse {
  streak: number;
  courses_total: number;
  courses_completed: number;
  week: WeekStats;
}

/** `PUT /api/learning/courses/{slug}/lessons/{lesson_id}/completion`. */
export interface CompletionResponse {
  completed_at: string | null;
  created: boolean;
  progress: number;
  completed_on: string | null;
}

export type LearningEventKind = 'lab_passed' | 'quiz_submitted';

export interface LearningEventInput {
  kind: LearningEventKind;
  lesson_id?: string;
  season?: number;
}

/** `POST /api/learning/courses/{slug}/events` (201). */
export interface LearningEventResponse {
  occurred_at: string | null;
}

/** `PATCH /api/learning/goals`. An absent field is left unchanged. */
export interface GoalsInput {
  weekly_goal?: number;
  milestone_text?: string;
}

export interface GoalsResponse {
  weekly_goal: number;
  milestone_text: string;
}

/** `PUT` and `DELETE /api/learning/saved/{slug}`. */
export interface SavedResponse {
  saved: boolean;
}

export interface CertificateItem {
  course_slug: string;
  title: string;
  /** ISO calendar date, `YYYY-MM-DD`. */
  completed_on: string;
}

/** `GET /api/learning/certificates`. */
export interface CertificatesResponse {
  branding: {
    product_name: string;
    wordmark_dot: boolean;
    tagline: string;
  };
  certificates: CertificateItem[];
  display_name: string;
}

/** A published Catalogue course in search results (`public_summary`, Req 19.1). */
export interface CatalogueCourseItem {
  slug: string;
  title: string;
  summary: string;
  level: string | null;
  lesson_count: number;
  duration_minutes: number | null;
  thumbnail: { path: string; alt_text: string } | null;
  plan_id: string;
  price: string;
  currency: string;
  saved: boolean;
}

/** A My learning course in search results: card fields with progress and saved state. */
export interface SearchMineItem extends CourseCard {
  progress: number;
  saved: boolean;
}

/** `GET /api/search/courses`. */
export interface SearchCoursesResponse {
  query: string;
  mine: SearchMineItem[];
  catalogue: CatalogueCourseItem[];
}

export type NotificationStatus = 'awaiting_approval' | 'completed' | 'failed';

/** `GET /api/me/notifications`: up to 20 of the caller's runs changed in the last 168 h. */
export interface NotificationsResponse {
  runs: { id: string; status: NotificationStatus; changed_at: string }[];
}

// ------------------------------------------------------------------ helpers

/** The browser's IANA time zone, or an empty string when the browser does not report one. The server treats an empty value as UTC. */
export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone ?? '';
  } catch {
    return '';
  }
}

function withTz(path: string, tz: string): string {
  return `${path}?${new URLSearchParams({ tz }).toString()}`;
}

function courseBase(slug: string): string {
  return `/api/learning/courses/${encodeURIComponent(slug)}`;
}

function read<T>(path: string): Promise<T> {
  return withTimeout(READ_TIMEOUT_MS, (signal) => apiFetch<T>(path, { signal }));
}

function write<T>(path: string, method: 'POST' | 'PUT' | 'PATCH' | 'DELETE', body?: unknown): Promise<T> {
  return withTimeout(WRITE_TIMEOUT_MS, (signal) =>
    apiFetch<T>(path, {
      method,
      signal,
      body: body === undefined ? undefined : JSON.stringify(body),
    }),
  );
}

// ------------------------------------------------------------------ reads

export function getMyLearning(tz: string = browserTimeZone()): Promise<MyLearningResponse> {
  return read<MyLearningResponse>(withTz('/api/learning/courses', tz));
}

export function getCourseProgress(slug: string, tz: string = browserTimeZone()): Promise<CourseProgressResponse> {
  return read<CourseProgressResponse>(withTz(courseBase(slug), tz));
}

export function getLearningStats(tz: string = browserTimeZone()): Promise<LearningStatsResponse> {
  return read<LearningStatsResponse>(withTz('/api/learning/stats', tz));
}

export function getCertificates(tz: string = browserTimeZone()): Promise<CertificatesResponse> {
  return read<CertificatesResponse>(withTz('/api/learning/certificates', tz));
}

export function searchCourses(query: string): Promise<SearchCoursesResponse> {
  return read<SearchCoursesResponse>(`/api/search/courses?${new URLSearchParams({ q: query }).toString()}`);
}

export function getNotifications(): Promise<NotificationsResponse> {
  return read<NotificationsResponse>('/api/me/notifications');
}

// ------------------------------------------------------------------ writes

/** Records a Lesson_Completion. The first completion keeps its time; a repeat returns `created: false`. */
export function completeLesson(
  slug: string,
  lessonId: string,
  tz: string = browserTimeZone(),
): Promise<CompletionResponse> {
  const path = `${courseBase(slug)}/lessons/${encodeURIComponent(lessonId)}/completion`;
  return write<CompletionResponse>(path, 'PUT', { tz });
}

/** Records a lab pass or a quiz submission. */
export function recordLearningEvent(slug: string, input: LearningEventInput): Promise<LearningEventResponse> {
  return write<LearningEventResponse>(`${courseBase(slug)}/events`, 'POST', input);
}

/** Saves the Weekly_Goal and/or Milestone_Text. Any invalid field changes nothing on the server. */
export function updateGoals(input: GoalsInput): Promise<GoalsResponse> {
  return write<GoalsResponse>('/api/learning/goals', 'PATCH', input);
}

export function saveCourse(slug: string): Promise<SavedResponse> {
  return write<SavedResponse>(`/api/learning/saved/${encodeURIComponent(slug)}`, 'PUT');
}

export function unsaveCourse(slug: string): Promise<SavedResponse> {
  return write<SavedResponse>(`/api/learning/saved/${encodeURIComponent(slug)}`, 'DELETE');
}
