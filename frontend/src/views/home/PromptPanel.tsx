import { useId, useRef, useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import OptionSelects from '../create/OptionSelects';
import { DEFAULT_CHOICES, buildPrefill, goalProblem, type LearningChoices } from '../create/options';
import { CREATE_PATH } from '../shared/paths';

/**
 * "What will you discover today?" (Req 9.3, 9.11). A valid goal opens the Program_Builder pre-filled
 * with the goal and the three selects. An invalid goal keeps the entered values and shows the
 * Program_Builder message (Req 11.8).
 */
export default function PromptPanel() {
  const navigate = useNavigate();
  const baseId = useId();
  const [goal, setGoal] = useState('');
  const [choices, setChoices] = useState<LearningChoices>(DEFAULT_CHOICES);
  const [problem, setProblem] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const inputId = `${baseId}-goal`;
  const errorId = `${baseId}-goal-error`;

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const found = goalProblem(goal);
    setProblem(found);
    if (found !== null) {
      inputRef.current?.focus();
      return;
    }
    navigate(`${CREATE_PATH}?builder=1`, { state: { prefill: buildPrefill(goal, choices) } });
  };

  return (
    <section aria-labelledby={`${baseId}-heading`} className="card space-y-4">
      <div>
        <h2 id={`${baseId}-heading`} className="font-heading text-2xl font-semibold text-fg">
          What will you discover today?
        </h2>
        <p className="text-sm text-muted">One idea is all it takes to get started.</p>
      </div>
      <form onSubmit={submit} noValidate className="space-y-4">
        <div>
          <label htmlFor={inputId} className="sr-only">
            What do you want to learn?
          </label>
          <div className="flex flex-col gap-3 sm:flex-row">
            <input
              id={inputId}
              ref={inputRef}
              type="text"
              value={goal}
              onChange={(event) => {
                setGoal(event.target.value);
                setProblem(null);
              }}
              placeholder="e.g. Teach me cybersecurity from the ground up"
              aria-invalid={problem !== null ? 'true' : undefined}
              aria-describedby={problem !== null ? errorId : undefined}
              className="field-input flex-1"
            />
            <button type="submit" className="btn-accent">
              Create my course ✧
            </button>
          </div>
          {problem !== null && (
            <p id={errorId} role="alert" className="field-error">
              {problem}
            </p>
          )}
        </div>
        <OptionSelects idPrefix={`${baseId}-options`} value={choices} onChange={setChoices} />
      </form>
    </section>
  );
}
