import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react';
import {
  PRACTICE_EXAM_ERROR_MESSAGES,
  PracticeExamError,
  practiceExamErrorMessage,
  submitPracticeExam,
  type PracticeExamAnswers,
  type PracticeExamQuestion,
  type PracticeExamQuestionResult,
  type PracticeExamResult,
  type PracticeExamRun,
  type PracticeExamRunState,
} from '../../api/practiceExam';
import { moveItem } from '../../courses/quiz';

/** Matches the server cap on one answer (1000 characters). */
const MAX_ANSWER_LENGTH = 1000;

type Answer = string | string[];

interface Props {
  slug: string;
  /** The run from the start or reload call. Pass a new `key` for each run. */
  run: PracticeExamRunState;
}

type View =
  | { kind: 'open'; run: PracticeExamRun }
  | { kind: 'result'; result: PracticeExamResult; questions?: PracticeExamQuestion[] }
  | { kind: 'ended'; message: string };

/**
 * The Practice_Exam_Runner. Before submission it shows learner-safe questions. After submission it
 * shows the server result, with review data for this run's questions only. Practice exams have no
 * timer, countdown, deadline, or automatic submission.
 */
export default function PracticeExamRunner({ slug, run }: Props) {
  const headingId = useId();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const [view, setView] = useState<View>(() => viewFor(run));
  const [announcement, setAnnouncement] = useState('');
  const previousRunState = useRef(`${run.run_id}:${run.status}`);

  // Keep the runner usable when a caller replaces its start response with a reload response.
  // Preserve the open questions when the submitted state arrives so review can still name them.
  useEffect(() => {
    const stateKey = `${run.run_id}:${run.status}`;
    if (previousRunState.current === stateKey) return;
    previousRunState.current = stateKey;
    setView((previous) => {
      if (run.status === 'submitted' && previous.kind === 'result' && previous.result.run_id === run.run_id) {
        return { kind: 'result', result: run, questions: previous.questions };
      }
      return viewFor(run);
    });
    headingRef.current?.focus();
  }, [run]);

  // Move focus into the runner when a new run is opened or a submitted/void run is reloaded.
  useEffect(() => {
    headingRef.current?.focus();
  }, [run.run_id]);

  const announce = useCallback((text: string) => setAnnouncement(text), []);
  const handleSubmitted = useCallback((result: PracticeExamResult) => {
    setView((previous) => ({
      kind: 'result',
      result,
      questions: previous.kind === 'open' ? previous.run.questions : undefined,
    }));
    headingRef.current?.focus();
  }, []);

  const handleEnded = useCallback((message: string) => {
    setView({ kind: 'ended', message });
    headingRef.current?.focus();
  }, []);

  return (
    <section aria-labelledby={headingId} className="card space-y-6">
      <div className="space-y-2">
        <h2 id={headingId} ref={headingRef} tabIndex={-1} className="font-heading text-2xl font-semibold text-fg">
          Practice exam
        </h2>
        {headerLine(run) && <p className="text-sm text-muted">{headerLine(run)}</p>}
      </div>

      {/* The only status announcement is the single start announcement. */}
      <div role="status" aria-live="polite" aria-atomic="true" className="sr-only">
        {announcement}
      </div>

      {view.kind === 'open' && (
        <ExamForm
          key={view.run.run_id}
          slug={slug}
          run={view.run}
          announce={announce}
          onSubmitted={handleSubmitted}
          onEnded={handleEnded}
        />
      )}
      {view.kind === 'result' && <ResultView result={view.result} questions={view.questions} />}
      {view.kind === 'ended' && (
        <p role="alert" className="rounded-xl border border-danger bg-panel p-3 text-sm text-danger">
          {view.message}
        </p>
      )}
    </section>
  );
}

function viewFor(run: PracticeExamRunState): View {
  switch (run.status) {
    case 'open':
      return { kind: 'open', run };
    case 'submitted':
      return { kind: 'result', result: run };
    case 'void':
      return { kind: 'ended', message: PRACTICE_EXAM_ERROR_MESSAGES.exam_run_void };
  }
}

function headerLine(run: PracticeExamRunState): string | null {
  if (run.status === 'open') return `${run.question_count} questions · Pass mark ${passPercent(run.pass_mark)}%`;
  if (run.status === 'submitted') return `Pass mark ${passPercent(run.pass_mark)}%`;
  return null;
}

function passPercent(passMark: number): number {
  return Math.round(passMark * 100);
}

interface FormProps {
  slug: string;
  run: PracticeExamRun;
  announce: (text: string) => void;
  onSubmitted: (result: PracticeExamResult) => void;
  onEnded: (message: string) => void;
}

/** The open run: questions and manual submission. */
function ExamForm({ slug, run, announce, onSubmitted, onEnded }: FormProps) {
  const [answers, setAnswers] = useState<PracticeExamAnswers>({});
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const announced = useRef(false);
  const answersRef = useRef(answers);
  const inFlight = useRef(false);

  useEffect(() => {
    answersRef.current = answers;
  }, [answers]);

  useEffect(() => {
    if (announced.current) return;
    announced.current = true;
    announce('Exam started');
  }, [announce]);

  const submit = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setSubmitting(true);
    setError(null);
    try {
      const result = await submitPracticeExam(slug, run.run_id, answersRef.current);
      onSubmitted(result);
    } catch (err) {
      if (err instanceof PracticeExamError) {
        onEnded(err.message);
      } else {
        setError(practiceExamErrorMessage(err));
        setSubmitting(false);
      }
    } finally {
      inFlight.current = false;
    }
  }, [slug, run.run_id, onSubmitted, onEnded]);

  const setAnswer = (id: string, value: Answer) => setAnswers((previous) => ({ ...previous, [id]: value }));

  return (
    <form
      noValidate
      className="space-y-6"
      onSubmit={(event: FormEvent<HTMLFormElement>) => {
        event.preventDefault();
        void submit();
      }}
    >
      <ol aria-label="Questions" className="space-y-6">
        {run.questions.map((question, index) => (
          <li key={question.id}>
            <QuestionField
              index={index}
              total={run.questions.length}
              question={question}
              value={answers[question.id]}
              disabled={submitting}
              onChange={(value) => setAnswer(question.id, value)}
            />
          </li>
        ))}
      </ol>

      {error && (
        <p role="alert" className="rounded-xl border border-danger bg-panel p-3 text-sm text-danger">
          {error}
        </p>
      )}

      <button type="submit" className="btn-accent" disabled={submitting}>
        {submitting ? 'Submitting…' : 'Submit exam'}
      </button>
    </form>
  );
}

function QuestionField({
  index,
  total,
  question,
  value,
  disabled,
  onChange,
}: {
  index: number;
  total: number;
  question: PracticeExamQuestion;
  value: Answer | undefined;
  disabled: boolean;
  onChange: (value: Answer) => void;
}) {
  const groupId = useId();
  const heading = (
    <>
      <span className="block text-sm text-muted">{`Question ${index + 1} of ${total}`}</span>
      <span className="block font-medium text-fg">{question.prompt}</span>
    </>
  );
  const code = question.code ? (
    <pre
      tabIndex={0}
      aria-label={`Code for question ${index + 1}`}
      className="my-2 overflow-x-auto rounded bg-chrome p-3 text-sm text-fg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
    >
      <code>{question.code.code}</code>
    </pre>
  ) : null;

  if (question.type === 'short_answer') {
    const inputId = `${groupId}-answer`;
    return (
      <div className="space-y-2">
        <label htmlFor={inputId} className="block space-y-1">
          {heading}
        </label>
        {code}
        <textarea
          id={inputId}
          rows={4}
          maxLength={MAX_ANSWER_LENGTH}
          disabled={disabled}
          className="field-input"
          value={typeof value === 'string' ? value : ''}
          onChange={(event) => onChange(event.target.value)}
        />
        <p className="field-hint">{`Up to ${MAX_ANSWER_LENGTH} characters.`}</p>
      </div>
    );
  }

  if (question.type === 'ordering') {
    const order = Array.isArray(value) ? value : question.options.map((option) => option.id);
    const textById = new Map(question.options.map((option) => [option.id, option.text]));
    return (
      <fieldset disabled={disabled} className="space-y-3">
        <legend className="space-y-1">{heading}</legend>
        {code}
        <p className="field-hint">Use the Move up and Move down buttons to put the items in order.</p>
        <ol aria-label={`Items for question ${index + 1}`} className="space-y-2">
          {order.map((id, position) => {
            const text = textById.get(id) ?? id;
            return (
              <li key={id} className="flex items-center gap-2 rounded border border-line bg-panel px-3 py-2 text-fg">
                <span className="flex-1">{`${position + 1}. ${text}`}</span>
                <button
                  type="button"
                  className="btn-secondary px-2 py-1"
                  disabled={position === 0}
                  aria-label={`Move "${text}" up`}
                  onClick={() => onChange(moveItem(order, position, -1))}
                >
                  ↑
                </button>
                <button
                  type="button"
                  className="btn-secondary px-2 py-1"
                  disabled={position === order.length - 1}
                  aria-label={`Move "${text}" down`}
                  onClick={() => onChange(moveItem(order, position, 1))}
                >
                  ↓
                </button>
              </li>
            );
          })}
        </ol>
      </fieldset>
    );
  }

  const multiple = question.select === 'multiple';
  const selected = Array.isArray(value) ? value : typeof value === 'string' ? [value] : [];
  return (
    <fieldset disabled={disabled} className="space-y-3">
      <legend className="space-y-1">{heading}</legend>
      {code}
      <p className="field-hint">{multiple ? 'Select all that apply.' : 'Choose one answer.'}</p>
      <div className="space-y-2">
        {question.options.map((option) => {
          const checked = selected.includes(option.id);
          return (
            <label key={option.id} className="flex items-center gap-2 text-fg">
              <input
                type={multiple ? 'checkbox' : 'radio'}
                name={`${groupId}-${question.id}`}
                value={option.id}
                checked={checked}
                className="h-4 w-4"
                onChange={() =>
                  onChange(
                    multiple
                      ? checked
                        ? selected.filter((id) => id !== option.id)
                        : [...selected, option.id]
                      : option.id,
                  )
                }
              />
              <span>{option.text}</span>
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}

interface ShownResult {
  question?: PracticeExamQuestion;
  index: number;
  result: PracticeExamQuestionResult;
}

/** Totals and the per-question server review. */
function ResultView({ result, questions }: { result: PracticeExamResult; questions?: PracticeExamQuestion[] }) {
  const resultById = new Map(result.results.map((item) => [item.question_id, item]));
  const shown: ShownResult[] = questions
    ? questions.flatMap((question, index) => {
        const questionResult = resultById.get(question.id);
        return questionResult ? [{ question, index, result: questionResult }] : [];
      })
    : result.results.map((questionResult, index) => ({ index, result: questionResult }));
  const total = questions ? questions.length : result.results.length;

  return (
    <div className="space-y-6">
      <div className="space-y-1 rounded-xl border border-line bg-panel p-4">
        <p className="font-heading text-xl font-semibold text-fg">{result.passed ? 'You passed' : 'Not passed yet'}</p>
        <p className="text-fg">
          {`${formatPoints(result.earned)} of ${formatPoints(result.total)} points (${Math.round(result.score * 100)}%).`}
        </p>
        <p className="text-sm text-muted">{`Pass mark: ${passPercent(result.pass_mark)}%.`}</p>
      </div>

      <ol aria-label="Results by question" className="space-y-4">
        {shown.map((row) => (
          <ResultItem key={row.result.question_id} index={row.index} total={total} question={row.question} result={row.result} />
        ))}
      </ol>
    </div>
  );
}

function ResultItem({
  index,
  total,
  question,
  result,
}: {
  index: number;
  total: number;
  question?: PracticeExamQuestion;
  result: PracticeExamQuestionResult;
}) {
  const outcome = result.correct ? 'Correct' : result.answered ? 'Incorrect' : 'Not answered';
  const textById = new Map((question?.options ?? []).map((option) => [option.id, option.text] as const));
  const correct =
    result.correct_answer && result.correct_answer.length > 0
      ? result.correct_answer.map((id) => textById.get(id) ?? id)
      : null;
  const isOrdering = question?.type === 'ordering';

  return (
    <li className="space-y-2 rounded-xl border border-line bg-panel p-4">
      <p className="text-sm text-muted">{`Question ${index + 1} of ${total}`}</p>
      {question && <p className="font-medium text-fg">{question.prompt}</p>}
      <p className="text-sm font-semibold text-fg">
        {`${outcome}. ${formatPoints(result.earned)} of ${result.points} ${result.points === 1 ? 'point' : 'points'}.`}
      </p>
      {correct && (
        <p className="text-sm text-fg">
          {`${isOrdering ? 'Correct order' : 'Correct answer'}: ${correct.join(isOrdering ? ' → ' : ', ')}`}
        </p>
      )}
      {result.reference_answer && (
        <p className="text-sm text-fg">
          <span className="font-semibold">Reference answer: </span>
          {result.reference_answer}
        </p>
      )}
      {result.explanation && (
        <p className="text-sm text-fg">
          <span className="font-semibold">Explanation: </span>
          {result.explanation}
        </p>
      )}
    </li>
  );
}

function formatPoints(value: number): string {
  return String(Math.round(value * 100) / 100);
}
