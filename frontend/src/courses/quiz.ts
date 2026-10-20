/**
 * Quiz view model + practice scoring for quizzes/sNN-quiz.json (task 29.2).
 *
 * Stored quizzes use the backend schema (`stem`, `select`, `correct_order`,
 * `reference_answer`, `rubric`, `code: {code, language}`, ...). Older/hand-written
 * files used `prompt`/`question` and `accepted_answers`. `normalizeQuiz` maps both
 * into one view model so the UI never has to care. Pure functions, unit-tested.
 */

export type QuestionType = 'multiple_choice' | 'true_false' | 'ordering' | 'short_answer' | 'code_output';

/** How the question is answered in the UI. */
export type QuestionKind = 'single' | 'multiple' | 'ordering' | 'text';

export interface QuizOption {
  id: string;
  text: string;
}

export interface QuizCode {
  code: string;
  language?: string;
}

export interface QuizRubricItem {
  criterion: string;
  points?: number;
  keywords: string[];
}

export interface QuizQuestion {
  id: string;
  /** Original question type from the file (display only). */
  type: string;
  kind: QuestionKind;
  text: string;
  code?: QuizCode;
  options: QuizOption[];
  /** single / multiple: ids of the correct options. */
  correctIds: string[];
  /** ordering: option ids in the correct order. */
  correctOrder: string[];
  /** text: answers accepted verbatim (case/space-insensitive), incl. the reference answer. */
  acceptedAnswers: string[];
  referenceAnswer?: string;
  rubric: QuizRubricItem[];
  explanation?: string;
  difficulty?: string;
  learningOutcomeId?: string;
  points: number;
}

export interface Quiz {
  id?: string;
  title?: string;
  /** 0..1 fraction, e.g. 0.8. */
  passThreshold?: number;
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

// ------------------------------------------------------------- normalising

type Raw = Record<string, unknown>;

const isObj = (v: unknown): v is Raw => typeof v === 'object' && v !== null && !Array.isArray(v);
const str = (v: unknown): string | undefined => (typeof v === 'string' && v.trim() ? v : undefined);
const strList = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((x): x is string | number => typeof x === 'string' || typeof x === 'number').map(String) : [];
const num = (v: unknown): number | undefined => (typeof v === 'number' && Number.isFinite(v) ? v : undefined);

function normalizeOptions(raw: unknown): QuizOption[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((o, i): QuizOption[] => {
    if (typeof o === 'string' || typeof o === 'number') return [{ id: String.fromCharCode(97 + i), text: String(o) }];
    if (!isObj(o)) return [];
    const text = str(o.text) ?? str(o.label) ?? str(o.value);
    if (text === undefined) return [];
    return [{ id: str(o.id) ?? String.fromCharCode(97 + i), text }];
  });
}

function normalizeCode(raw: unknown): QuizCode | undefined {
  if (typeof raw === 'string') return raw.trim() ? { code: raw } : undefined;
  if (isObj(raw)) {
    const code = str(raw.code) ?? str(raw.source);
    if (code) return { code, language: str(raw.language) };
  }
  return undefined;
}

function normalizeRubric(raw: unknown): QuizRubricItem[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((r): QuizRubricItem[] => {
    if (typeof r === 'string') return r.trim() ? [{ criterion: r, keywords: [] }] : [];
    if (!isObj(r)) return [];
    const criterion = str(r.criterion) ?? str(r.description) ?? str(r.text);
    return criterion ? [{ criterion, points: num(r.points), keywords: strList(r.keywords) }] : [];
  });
}

function normalizeQuestion(raw: unknown, index: number): QuizQuestion | null {
  if (!isObj(raw)) return null;
  const type = str(raw.type) ?? 'multiple_choice';
  let options = normalizeOptions(raw.options ?? raw.choices);
  let correctIds = strList(raw.correct_option_ids ?? raw.correct_ids);
  if (!correctIds.length && str(raw.correct_option_id)) correctIds = [String(raw.correct_option_id)];

  // Legacy true/false without explicit options: `answer: true|false`.
  if (type === 'true_false' && !options.length) {
    options = [
      { id: 'true', text: 'True' },
      { id: 'false', text: 'False' },
    ];
    const answer = raw.answer ?? raw.correct;
    if (typeof answer === 'boolean') correctIds = [answer ? 'true' : 'false'];
  }

  const correctOrderRaw = strList(raw.correct_order);
  const correctOrder = correctOrderRaw.length ? correctOrderRaw : type === 'ordering' ? correctIds : [];
  const referenceAnswer = str(raw.reference_answer);
  const acceptedAnswers = [...strList(raw.accepted_answers), ...(referenceAnswer ? [referenceAnswer] : [])];

  let kind: QuestionKind;
  if (type === 'ordering') kind = 'ordering';
  else if (options.length > 0) {
    const select = str(raw.select);
    kind = select === 'multiple' || (select === undefined && correctIds.length > 1) ? 'multiple' : 'single';
  } else kind = 'text';

  return {
    id: str(raw.id) ?? `q${index + 1}`,
    type,
    kind,
    text: str(raw.stem) ?? str(raw.prompt) ?? str(raw.question) ?? str(raw.text) ?? '',
    code: normalizeCode(raw.code),
    options,
    correctIds: kind === 'ordering' ? [] : correctIds,
    correctOrder,
    acceptedAnswers,
    referenceAnswer,
    rubric: normalizeRubric(raw.rubric),
    explanation: str(raw.explanation),
    difficulty: str(raw.difficulty),
    learningOutcomeId: str(raw.learning_outcome_id),
    points: num(raw.points) ?? 1,
  };
}

/** Map a stored quiz (backend or legacy schema) to the view model. Never throws. */
export function normalizeQuiz(raw: unknown): Quiz {
  const obj: Raw = isObj(raw) ? raw : {};
  const list = Array.isArray(raw) ? raw : Array.isArray(obj.questions) ? obj.questions : [];
  const questions = list
    .map((q, i) => normalizeQuestion(q, i))
    .filter((q): q is QuizQuestion => q !== null && (q.text !== '' || q.options.length > 0));
  const threshold = num(obj.pass_threshold);
  return {
    id: str(obj.id),
    title: str(obj.title),
    passThreshold: threshold !== undefined && threshold > 0 && threshold <= 1 ? threshold : undefined,
    questions,
  };
}

// ---------------------------------------------------------------- scoring

/** Case/whitespace-insensitive comparison for typed answers. */
export function normalizeAnswer(text: string): string {
  return text.trim().replace(/\s+/g, ' ').toLowerCase();
}

function acceptedAnswers(q: QuizQuestion): string[] {
  if (q.acceptedAnswers.length) return q.acceptedAnswers;
  const ids = new Set(q.correctIds);
  return q.options.filter((o) => ids.has(o.id)).map((o) => o.text);
}

/** Which rubric criteria a typed answer covers (any keyword present, case-insensitive). */
export function rubricMatches(q: QuizQuestion, response: string): boolean[] {
  const got = normalizeAnswer(response);
  return q.rubric.map((r) => r.keywords.some((k) => normalizeAnswer(k) !== '' && got.includes(normalizeAnswer(k))));
}

export function isAnswerCorrect(q: QuizQuestion, response: QuizResponse | undefined): boolean {
  if (response === undefined) return false;
  switch (q.kind) {
    case 'single':
    case 'multiple': {
      if (!Array.isArray(response)) return false;
      const got = new Set(response);
      return q.correctIds.length > 0 && got.size === q.correctIds.length && q.correctIds.every((id) => got.has(id));
    }
    case 'ordering':
      return (
        Array.isArray(response) &&
        q.correctOrder.length > 0 &&
        response.length === q.correctOrder.length &&
        response.every((id, i) => id === q.correctOrder[i])
      );
    case 'text': {
      if (typeof response !== 'string' || !response.trim()) return false;
      const got = normalizeAnswer(response);
      if (acceptedAnswers(q).some((a) => normalizeAnswer(a) === got)) return true;
      // Free-text answers rarely match a reference sentence verbatim: also accept
      // an answer that covers every keyword-bearing rubric criterion.
      if (!q.rubric.some((r) => r.keywords.length > 0)) return false;
      const matches = rubricMatches(q, response);
      return q.rubric.every((r, i) => r.keywords.length === 0 || matches[i]);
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

/** True when the score reaches the quiz pass mark (defaults to 80 %). */
export function hasPassed(score: QuizScore, passThreshold = 0.8): boolean {
  return score.total > 0 && score.correct / score.total >= passThreshold;
}

// --------------------------------------------------------------- ordering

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

/**
 * Starting order: the stored option order (already shuffled by the generator),
 * rotated by one when it happens to be the solution so it never starts solved.
 */
export function initialOrder(q: QuizQuestion): string[] {
  const ids = q.options.map((o) => o.id);
  const solved = ids.length > 1 && ids.length === q.correctOrder.length && ids.every((id, i) => id === q.correctOrder[i]);
  return solved ? [...ids.slice(1), ids[0]] : ids;
}

export function quizPathForSeason(season: number): string {
  return `quizzes/s${String(season).padStart(2, '0')}-quiz.json`;
}
