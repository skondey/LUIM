import { useState, type FormEvent } from 'react';
import {
  submitQuizResponses,
  type QuizQuestionResult,
  type QuizScore as ServerQuizScore,
  type QuizSubmissionAnswers,
} from '../api/courses';
import { initialOrder, moveItem, type Quiz, type QuizQuestion, type QuizResponse } from './quiz';

interface Props {
  /** Course that owns the quiz. */
  slug: string;
  /** Quiz file name without `.json`, e.g. `s01-quiz`. */
  quizId: string;
  quiz: Quiz;
  /** Called with the server score after each successful submission (Req 15.3). */
  onSubmitted?: (score: ServerQuizScore) => void;
}

const DIFFICULTY_STYLE: Record<string, string> = {
  easy: 'bg-green-100 text-green-900',
  medium: 'bg-accent/30 text-fg',
  hard: 'bg-red-100 text-red-900',
};

function initialResponses(quiz: Quiz): Record<string, QuizResponse | undefined> {
  const init: Record<string, QuizResponse | undefined> = {};
  for (const q of quiz.questions) if (q.kind === 'ordering') init[q.id] = initialOrder(q);
  return init;
}

/** Responses in the shape the server expects. Unanswered questions are left out. */
function toSubmissionAnswers(quiz: Quiz, responses: Record<string, QuizResponse | undefined>): QuizSubmissionAnswers {
  const answers: QuizSubmissionAnswers = {};
  for (const q of quiz.questions) {
    const value = responses[q.id];
    if (typeof value === 'string') {
      if (value.trim() !== '') answers[q.id] = value;
    } else if (value && value.length > 0) {
      answers[q.id] = value;
    }
  }
  return answers;
}

function scoreSummary(result: ServerQuizScore): string {
  const percent = Math.round(result.score * 100);
  const passMark = Math.round(result.pass_threshold * 100);
  return `Quiz score: ${result.earned} / ${result.total} points (${percent}%). ${
    result.passed ? 'Passed' : 'Not passed yet'
  } (pass mark ${passMark}%).`;
}

/** Quiz view. The server grades the answers; the browser sends them and shows what the server returns (Req 13.5). */
export default function QuizView({ slug, quizId, quiz, onSubmitted }: Props) {
  const [responses, setResponses] = useState(() => initialResponses(quiz));
  const [result, setResult] = useState<ServerQuizScore | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (quiz.questions.length === 0) {
    return <p className="text-sm text-slate-600">This quiz has no questions yet.</p>;
  }

  const locked = result !== null || submitting;
  const set = (id: string, value: QuizResponse) => setResponses((r) => ({ ...r, [id]: value }));
  const retry = () => {
    setResponses(initialResponses(quiz));
    setResult(null);
    setError(null);
  };

  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const score = await submitQuizResponses(slug, quizId, toSubmissionAnswers(quiz, responses));
      setResult(score);
      onSubmitted?.(score);
    } catch {
      setError('Your answers could not be submitted. Check your connection and try again.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form className="space-y-6" onSubmit={submit}>
      {quiz.title && <h3 className="text-lg font-semibold">{quiz.title}</h3>}
      <ol className="space-y-6">
        {quiz.questions.map((q, i) => {
          const outcome = result?.results.find((r) => r.question_id === q.id);
          return (
            <li key={q.id} className="space-y-2">
              <QuestionField
                index={i}
                q={q}
                value={responses[q.id]}
                locked={locked}
                onChange={(v) => set(q.id, v)}
              />
              {outcome && <Feedback q={q} outcome={outcome} />}
            </li>
          );
        })}
      </ol>
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-4">
          {result ? (
            <button type="button" className="btn-secondary" onClick={retry}>
              Try again
            </button>
          ) : (
            // aria-disabled keeps focus on the button while the request is in flight; submit() ignores repeat presses.
            <button
              type="submit"
              className={`btn-primary ${submitting ? 'opacity-60' : ''}`}
              aria-disabled={submitting}
            >
              Check answers
            </button>
          )}
          <p aria-live="polite" className="text-sm font-medium">
            {submitting ? 'Checking your answers…' : result && scoreSummary(result)}
          </p>
        </div>
        {error && (
          <p role="alert" className="text-sm text-danger">
            {error}
          </p>
        )}
      </div>
    </form>
  );
}

function DifficultyBadge({ difficulty }: { difficulty?: string }) {
  if (!difficulty) return null;
  const style = DIFFICULTY_STYLE[difficulty.toLowerCase()] ?? 'bg-slate-100 text-slate-800';
  return <span className={`ml-2 rounded px-2 py-0.5 text-xs font-semibold capitalize ${style}`}>{difficulty}</span>;
}

/** The server's verdict for one question, with the correct answer(s) and explanation it returns after submission. */
function Feedback({ q, outcome }: { q: QuizQuestion; outcome: QuizQuestionResult }) {
  const label = q.kind === 'ordering' ? 'Correct order' : q.kind === 'multiple' ? 'Correct answers' : 'Correct answer';
  const answers = (outcome.correct_answer ?? []).map((id) => q.options.find((o) => o.id === id)?.text ?? id);
  return (
    <div className={`rounded-md p-3 text-sm ${outcome.correct ? 'bg-green-50 text-green-900' : 'bg-red-50 text-red-900'}`}>
      <p>
        <strong>{outcome.correct ? 'Correct.' : outcome.answered ? 'Not quite.' : 'Not answered.'}</strong>
        {outcome.explanation && <span> {outcome.explanation}</span>}
      </p>
      {answers.length > 0 && (
        <p className="mt-2">
          <strong>{label}:</strong> {q.kind === 'ordering' ? answers.join(' → ') : answers.join(', ')}
        </p>
      )}
    </div>
  );
}

function QuestionField({
  index,
  q,
  value,
  locked,
  onChange,
}: {
  index: number;
  q: QuizQuestion;
  value: QuizResponse | undefined;
  locked: boolean;
  onChange: (v: QuizResponse) => void;
}) {
  const heading = (
    <>
      {index + 1}. {q.text}
      <DifficultyBadge difficulty={q.difficulty} />
    </>
  );
  const code = q.code ? (
    <pre className="my-2 overflow-x-auto rounded bg-slate-900 p-3 text-sm text-slate-100">
      <code className={q.code.language ? `language-${q.code.language}` : undefined}>{q.code.code}</code>
    </pre>
  ) : null;

  if (q.kind === 'single' || q.kind === 'multiple') {
    const multi = q.kind === 'multiple';
    const selected = Array.isArray(value) ? value : [];
    return (
      <fieldset disabled={locked}>
        <legend className="font-medium">{heading}</legend>
        {code}
        <p className="field-hint">{multi ? 'Select all that apply.' : 'Choose one answer.'}</p>
        <div className="mt-2 space-y-1">
          {q.options.map((o) => (
            <label key={o.id} className="flex items-center gap-2">
              <input
                type={multi ? 'checkbox' : 'radio'}
                name={`q-${q.id}`}
                checked={selected.includes(o.id)}
                onChange={(e) =>
                  onChange(
                    multi
                      ? e.target.checked
                        ? [...selected, o.id]
                        : selected.filter((s) => s !== o.id)
                      : [o.id],
                  )
                }
              />
              {o.text}
            </label>
          ))}
        </div>
      </fieldset>
    );
  }

  if (q.kind === 'ordering') {
    const order = Array.isArray(value) ? value : initialOrder(q);
    const byId = new Map(q.options.map((o) => [o.id, o.text]));
    return (
      <fieldset disabled={locked}>
        <legend className="font-medium">{heading}</legend>
        {code}
        <p className="field-hint">Use the Move up / Move down buttons to put the items in order.</p>
        <ol className="mt-2 space-y-1">
          {order.map((id, i) => (
            <li key={id} className="flex items-center gap-2 rounded border border-slate-200 bg-panel px-3 py-2">
              <span className="flex-1">
                {i + 1}. {byId.get(id)}
              </span>
              <button
                type="button"
                className="btn-secondary px-2 py-1"
                disabled={i === 0}
                aria-label={`Move "${byId.get(id)}" up`}
                onClick={() => onChange(moveItem(order, i, -1))}
              >
                ↑
              </button>
              <button
                type="button"
                className="btn-secondary px-2 py-1"
                disabled={i === order.length - 1}
                aria-label={`Move "${byId.get(id)}" down`}
                onClick={() => onChange(moveItem(order, i, 1))}
              >
                ↓
              </button>
            </li>
          ))}
        </ol>
      </fieldset>
    );
  }

  const inputId = `q-${q.id}-answer`;
  const long = q.type === 'short_answer';
  const common = {
    id: inputId,
    'aria-labelledby': `${inputId}-label`,
    disabled: locked,
    className: `field-input mt-2 ${q.type === 'code_output' ? 'font-mono' : ''}`,
    value: typeof value === 'string' ? value : '',
  };
  return (
    <div>
      <p className="font-medium" id={`${inputId}-label`}>
        {heading}
      </p>
      {code}
      <label htmlFor={inputId} className="sr-only">
        Your answer
      </label>
      {long ? (
        <textarea rows={3} {...common} onChange={(e) => onChange(e.target.value)} />
      ) : (
        <input {...common} onChange={(e) => onChange(e.target.value)} />
      )}
    </div>
  );
}
