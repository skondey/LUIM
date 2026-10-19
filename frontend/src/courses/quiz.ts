/**
 * Quiz model + practice scoring for quizzes/sNN-quiz.json (task 29.2).
 * Pure functions so they can be unit-tested without rendering.
 */

export type QuestionType = 'multiple_choice' | 'true_false' | 'ordering' | 'short_answer' | 'code_output';

export interface QuizOption {
  id: string;
  text: string;
}

export interface QuizQuestion {
  id: string;
  type: QuestionType;
  prompt?: string;
  question?: string;
  code?: string;
  options?: QuizOption[];
  /** Choice questions: the correct ids. Ordering: the ids in correct order. */
  correct_option_ids?: string[];
  /** Free-text questions; falls back to the text of the correct options. */
  accepted_answers?: string[];
  explanation?: string;
}

export interface Quiz {
  title?: string;
  questions: QuizQuestion[];
}

/** Selected ids (choice), current order (ordering) or typed text (free text). */
export type QuizResponse = string[] | string;

export interface QuizScore {
  correct: number;
  total: number;
  percent: number;
  results: Record<string, boolean>;
}

export function questionText(q: QuizQuestion): string {
  return q.prompt ?? q.question ?? '';
}

export function isMultiSelect(q: QuizQuestion): boolean {
  return q.type === 'multiple_choice' && (q.correct_option_ids?.length ?? 0) > 1;
}

/** Case/whitespace-insensitive comparison for typed answers. */
export function normalizeAnswer(text: string): string {
  return text.trim().replace(/\s+/g, ' ').toLowerCase();
}

function acceptedAnswers(q: QuizQuestion): string[] {
  if (q.accepted_answers?.length) return q.accepted_answers;
  const ids = new Set(q.correct_option_ids ?? []);
  return (q.options ?? []).filter((o) => ids.has(o.id)).map((o) => o.text);
}

export function isAnswerCorrect(q: QuizQuestion, response: QuizResponse | undefined): boolean {
  if (response === undefined) return false;
  const expected = q.correct_option_ids ?? [];
  switch (q.type) {
    case 'multiple_choice':
    case 'true_false': {
      if (!Array.isArray(response)) return false;
      const got = new Set(response);
      return expected.length > 0 && got.size === expected.length && expected.every((id) => got.has(id));
    }
    case 'ordering':
      return (
        Array.isArray(response) &&
        expected.length > 0 &&
        response.length === expected.length &&
        response.every((id, i) => id === expected[i])
      );
    case 'short_answer':
    case 'code_output': {
      if (typeof response !== 'string' || !response.trim()) return false;
      const got = normalizeAnswer(response);
      return acceptedAnswers(q).some((a) => normalizeAnswer(a) === got);
    }
    default:
      return false;
  }
}

export function scoreQuiz(questions: QuizQuestion[], responses: Record<string, QuizResponse | undefined>): QuizScore {
  const results: Record<string, boolean> = {};
  let correct = 0;
  for (const q of questions) {
    const ok = isAnswerCorrect(q, responses[q.id]);
    results[q.id] = ok;
    if (ok) correct += 1;
  }
  const total = questions.length;
  return { correct, total, percent: total === 0 ? 0 : Math.round((correct / total) * 100), results };
}

/**
 * Keyboard-operable reordering: move the item at `index` one step up (-1) or down (+1).
 * Returns a new array; out-of-range moves return an unchanged copy.
 */
export function moveItem<T>(items: readonly T[], index: number, delta: -1 | 1): T[] {
  const next = [...items];
  const target = index + delta;
  if (index < 0 || index >= next.length || target < 0 || target >= next.length) return next;
  [next[index], next[target]] = [next[target], next[index]];
  return next;
}

/** Deterministic shuffle for the initial ordering (rotate by one so it never starts solved). */
export function initialOrder(q: QuizQuestion): string[] {
  const ids = (q.options ?? []).map((o) => o.id);
  return ids.length > 1 ? [...ids.slice(1), ids[0]] : ids;
}

export function quizPathForSeason(season: number): string {
  return `quizzes/s${String(season).padStart(2, '0')}-quiz.json`;
}
