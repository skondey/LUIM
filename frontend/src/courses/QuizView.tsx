import { useState } from 'react';
import {
  initialOrder,
  isMultiSelect,
  moveItem,
  questionText,
  scoreQuiz,
  type Quiz,
  type QuizQuestion,
  type QuizResponse,
  type QuizScore,
} from './quiz';

interface Props {
  quiz: Quiz;
}

/** Practice quiz: answers are scored locally and never submitted. */
export default function QuizView({ quiz }: Props) {
  const [responses, setResponses] = useState<Record<string, QuizResponse | undefined>>(() => {
    const init: Record<string, QuizResponse | undefined> = {};
    for (const q of quiz.questions) if (q.type === 'ordering') init[q.id] = initialOrder(q);
    return init;
  });
  const [score, setScore] = useState<QuizScore | null>(null);

  const set = (id: string, value: QuizResponse) => {
    setResponses((r) => ({ ...r, [id]: value }));
    setScore(null);
  };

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
          <li key={q.id}>
            <QuestionField index={i} q={q} value={responses[q.id]} onChange={(v) => set(q.id, v)} />
            {score && (
              <div
                className={`mt-2 rounded-md p-3 text-sm ${score.results[q.id] ? 'bg-green-50 text-green-900' : 'bg-red-50 text-red-900'}`}
              >
                <strong>{score.results[q.id] ? 'Correct.' : 'Not quite.'}</strong>
                {q.explanation && <span> {q.explanation}</span>}
              </div>
            )}
          </li>
        ))}
      </ol>
      <div className="flex flex-wrap items-center gap-4">
        <button type="submit" className="btn-primary">
          Check answers
        </button>
        <p aria-live="polite" className="text-sm font-medium">
          {score && `Practice score: ${score.correct} / ${score.total} (${score.percent}%)`}
        </p>
      </div>
    </form>
  );
}

function QuestionField({
  index,
  q,
  value,
  onChange,
}: {
  index: number;
  q: QuizQuestion;
  value: QuizResponse | undefined;
  onChange: (v: QuizResponse) => void;
}) {
  const legend = (
    <legend className="font-medium">
      {index + 1}. {questionText(q)}
    </legend>
  );
  const code = q.code ? (
    <pre className="my-2 overflow-x-auto rounded bg-slate-900 p-3 text-sm text-slate-100">
      <code>{q.code}</code>
    </pre>
  ) : null;
  const options = q.options ?? [];

  if (q.type === 'multiple_choice' || q.type === 'true_false') {
    const multi = isMultiSelect(q);
    const selected = Array.isArray(value) ? value : [];
    return (
      <fieldset>
        {legend}
        {code}
        {multi && <p className="field-hint">Select all that apply.</p>}
        <div className="mt-2 space-y-1">
          {options.map((o) => (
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

  if (q.type === 'ordering') {
    const order = Array.isArray(value) ? value : initialOrder(q);
    const byId = new Map(options.map((o) => [o.id, o.text]));
    return (
      <fieldset>
        {legend}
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
  return (
    <div>
      <p className="font-medium" id={`${inputId}-label`}>
        {index + 1}. {questionText(q)}
      </p>
      {code}
      <label htmlFor={inputId} className="sr-only">
        Your answer
      </label>
      <input
        id={inputId}
        aria-labelledby={`${inputId}-label`}
        className={`field-input mt-2 ${q.type === 'code_output' ? 'font-mono' : ''}`}
        value={typeof value === 'string' ? value : ''}
        onChange={(e) => onChange(e.target.value)}
      />
    </div>
  );
}
