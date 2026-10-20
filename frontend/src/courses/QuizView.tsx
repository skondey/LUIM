import { useState } from 'react';
import {
  hasPassed,
  initialOrder,
  moveItem,
  rubricMatches,
  scoreQuiz,
  type Quiz,
  type QuizQuestion,
  type QuizResponse,
  type QuizScore,
} from './quiz';

interface Props {
  quiz: Quiz;
}

const DIFFICULTY_STYLE: Record<string, string> = {
  easy: 'bg-green-100 text-green-900',
  medium: 'bg-brand-gold/30 text-brand-ink',
  hard: 'bg-red-100 text-red-900',
};

function initialResponses(quiz: Quiz): Record<string, QuizResponse | undefined> {
  const init: Record<string, QuizResponse | undefined> = {};
  for (const q of quiz.questions) if (q.kind === 'ordering') init[q.id] = initialOrder(q);
  return init;
}

/** Practice quiz: answers are scored locally and never submitted. */
export default function QuizView({ quiz }: Props) {
  const [responses, setResponses] = useState(() => initialResponses(quiz));
  const [score, setScore] = useState<QuizScore | null>(null);

  if (quiz.questions.length === 0) {
    return <p className="text-sm text-slate-600">This quiz has no questions yet.</p>;
  }

  const set = (id: string, value: QuizResponse) => setResponses((r) => ({ ...r, [id]: value }));
  const retry = () => {
    setResponses(initialResponses(quiz));
    setScore(null);
  };
  const passMark = quiz.passThreshold ?? 0.8;

  return (
    <form
      className="space-y-6"
      onSubmit={(e) => {
        e.preventDefault();
        setScore(scoreQuiz(quiz.questions, responses));
      }}
    >
      {quiz.title && <h3 className="text-lg font-semibold">{quiz.title}</h3>}
      <ol className="space-y-6">
        {quiz.questions.map((q, i) => (
          <li key={q.id} className="space-y-2">
            <QuestionField
              index={i}
              q={q}
              value={responses[q.id]}
              locked={score !== null}
              onChange={(v) => set(q.id, v)}
            />
            {score && <Feedback q={q} correct={score.results[q.id] ?? false} response={responses[q.id]} />}
          </li>
        ))}
      </ol>
      <div className="flex flex-wrap items-center gap-4">
        {score ? (
          <button type="button" className="btn-secondary" onClick={retry}>
            Try again
          </button>
        ) : (
          <button type="submit" className="btn-primary">
            Check answers
          </button>
        )}
        <p aria-live="polite" className="text-sm font-medium">
          {score &&
            `Practice score: ${score.correct} / ${score.total} (${score.percent}%). ${
              hasPassed(score, passMark) ? 'Passed' : 'Not passed yet'
            } (pass mark ${Math.round(passMark * 100)}%).`}
        </p>
      </div>
    </form>
  );
}

function DifficultyBadge({ difficulty }: { difficulty?: string }) {
  if (!difficulty) return null;
  const style = DIFFICULTY_STYLE[difficulty.toLowerCase()] ?? 'bg-slate-100 text-slate-800';
  return <span className={`ml-2 rounded px-2 py-0.5 text-xs font-semibold capitalize ${style}`}>{difficulty}</span>;
}

function Feedback({ q, correct, response }: { q: QuizQuestion; correct: boolean; response: QuizResponse | undefined }) {
  const typed = typeof response === 'string' ? response : '';
  const matches = q.kind === 'text' ? rubricMatches(q, typed) : [];
  return (
    <div className={`rounded-md p-3 text-sm ${correct ? 'bg-green-50 text-green-900' : 'bg-red-50 text-red-900'}`}>
      <p>
        <strong>{correct ? 'Correct.' : 'Not quite.'}</strong>
        {q.explanation && <span> {q.explanation}</span>}
      </p>
      {q.kind === 'ordering' && !correct && q.correctOrder.length > 0 && (
        <p className="mt-2">
          Correct order:{' '}
          {q.correctOrder.map((id) => q.options.find((o) => o.id === id)?.text ?? id).join(' → ')}
        </p>
      )}
      {q.kind === 'text' && q.referenceAnswer && (
        <p className="mt-2">
          <strong>Reference answer:</strong> {q.referenceAnswer}
        </p>
      )}
      {q.kind === 'text' && q.rubric.length > 0 && (
        <div className="mt-2">
          <p className="font-semibold">A good answer covers:</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {q.rubric.map((r, i) => (
              <li key={i}>
                {r.criterion}
                {r.points !== undefined && <span className="opacity-75"> ({r.points} pt)</span>}
                {r.keywords.length > 0 && (
                  <span className="opacity-75"> {matches[i] ? '· covered in your answer' : '· not found in your answer'}</span>
                )}
              </li>
            ))}
          </ul>
        </div>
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
            <li key={id} className="flex items-center gap-2 rounded border border-slate-200 bg-brand-surface px-3 py-2">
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
