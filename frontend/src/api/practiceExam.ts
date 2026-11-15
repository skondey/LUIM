import { ApiError, apiFetch } from './client';

// Backend: ddi_ai/api/routers/practice_exam.py. The server owns question selection,
// grading, and review data. Before submission it sends learner projections only.

// ------------------------------------------------------------ types

export type PracticeExamRunStatus = 'open' | 'submitted' | 'void';

export type PracticeExamQuestionType = 'multiple_choice' | 'true_false' | 'code_output' | 'ordering' | 'short_answer';

/** `single` takes one option id; `multiple` takes several. Ordering and short answers ignore it. */
export type PracticeExamSelect = 'single' | 'multiple';

export interface PracticeExamOption {
  id: string;
  text: string;
}

export interface PracticeExamCode {
  code: string;
  language: string;
}

/** A question as the learner sees it before submission. It holds no answer field. */
export interface PracticeExamQuestion {
  id: string;
  type: PracticeExamQuestionType;
  select: PracticeExamSelect;
  prompt: string;
  code: PracticeExamCode | null;
  /** Choices for choice questions, or the items to put in order for ordering questions. */
  options: PracticeExamOption[];
}

/** Per-question result returned after the server scores a submission. */
export interface PracticeExamQuestionResult {
  question_id: string;
  answered: boolean;
  correct: boolean;
  earned: number;
  points: number;
  /** Correct option ids, or the correct order. Null for short-answer questions. */
  correct_answer: string[] | null;
  explanation: string;
  /** Returned for short-answer questions after submission. */
  reference_answer?: string | null;
}

/** An open Exam_Run: the start response (201), or a reload while the run is open (200). */
export interface PracticeExamRun {
  run_id: string;
  status: 'open';
  question_count: number;
  /** 0 to 1, e.g. 0.75. */
  pass_mark: number;
  questions: PracticeExamQuestion[];
}

/** A void Exam_Run. The server releases no question or answer data for it. */
export interface PracticeExamClosedRun {
  run_id: string;
  status: 'void';
}

/** A submitted run: the submission response, or a reload after submission. */
export interface PracticeExamResult {
  run_id: string;
  status: 'submitted';
  submitted_at: string | null;
  earned: number;
  total: number;
  /** earned / total, from 0 to 1. */
  score: number;
  pass_mark: number;
  passed: boolean;
  results: PracticeExamQuestionResult[];
}

/** Any body a reload of a run can return. */
export type PracticeExamRunState = PracticeExamRun | PracticeExamClosedRun | PracticeExamResult;

/** Learner answers keyed by question id. Choice and ordering values are ids; short answers are text. */
export type PracticeExamAnswers = Record<string, string | string[]>;

// ------------------------------------------------------------ errors

/** Conflict codes returned by the practice-exam routes. */
export type PracticeExamErrorCode =
  | 'exam_pool_too_small'
  | 'exam_already_submitted'
  | 'exam_bank_changed'
  | 'exam_run_void';

/** Readable text for each practice-exam conflict. */
export const PRACTICE_EXAM_ERROR_MESSAGES: Record<PracticeExamErrorCode, string> = {
  exam_pool_too_small: 'This course does not have enough practice questions for an exam yet.',
  exam_already_submitted: 'This exam has already been submitted.',
  exam_bank_changed: 'The questions for this exam have changed, so it cannot be scored. Start a new exam.',
  exam_run_void: 'This exam can no longer be taken.',
};

export const PRACTICE_EXAM_NETWORK_MESSAGE = 'Something went wrong while contacting the server. Try again.';

export function isPracticeExamErrorCode(value: unknown): value is PracticeExamErrorCode {
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(PRACTICE_EXAM_ERROR_MESSAGES, value);
}

/** A 409 from a practice-exam route. */
export class PracticeExamError extends Error {
  readonly code: PracticeExamErrorCode;
  readonly status: number;

  constructor(code: PracticeExamErrorCode, status = 409) {
    super(PRACTICE_EXAM_ERROR_MESSAGES[code]);
    this.name = 'PracticeExamError';
    this.code = code;
    this.status = status;
  }
}

function asPracticeExamError(error: unknown): unknown {
  if (error instanceof ApiError && error.status === 409) {
    const code = [error.code, error.message].find(isPracticeExamErrorCode);
    if (code) return new PracticeExamError(code);
  }
  return error;
}

function rethrowAsPracticeExamError(error: unknown): never {
  throw asPracticeExamError(error);
}

/** Readable text for an error thrown by a practice-exam call. */
export function practiceExamErrorMessage(error: unknown): string {
  if (error instanceof PracticeExamError) return error.message;
  if (error instanceof ApiError && error.status === 0) return error.message;
  if (error instanceof ApiError && error.status === 404) return 'This exam could not be found.';
  return PRACTICE_EXAM_NETWORK_MESSAGE;
}

// ------------------------------------------------------------ calls

const examPath = (slug: string) => `/api/courses/${encodeURIComponent(slug)}/practice-exam/runs`;

/** POST /api/courses/{slug}/practice-exam/runs. Creates an Exam_Run for the caller. */
export function startPracticeExam(slug: string, signal?: AbortSignal): Promise<PracticeExamRun> {
  return apiFetch<PracticeExamRun>(examPath(slug), { method: 'POST', signal }).catch(rethrowAsPracticeExamError);
}

/** GET /api/courses/{slug}/practice-exam/runs/{run_id}. Reloads the server-owned run state. */
export function reloadPracticeExam(slug: string, runId: string, signal?: AbortSignal): Promise<PracticeExamRunState> {
  return apiFetch<PracticeExamRunState>(`${examPath(slug)}/${encodeURIComponent(runId)}`, { signal }).catch(
    rethrowAsPracticeExamError,
  );
}

/** POST /api/courses/{slug}/practice-exam/runs/{run_id}/submission. The server scores the answers. */
export function submitPracticeExam(
  slug: string,
  runId: string,
  answers: PracticeExamAnswers,
): Promise<PracticeExamResult> {
  return apiFetch<PracticeExamResult>(`${examPath(slug)}/${encodeURIComponent(runId)}/submission`, {
    method: 'POST',
    body: JSON.stringify({ answers }),
  }).catch(rethrowAsPracticeExamError);
}
