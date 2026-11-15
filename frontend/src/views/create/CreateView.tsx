import { useId, useRef, useState, type FormEvent } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useBranding } from '../../branding/brandingContext';
import NewCoursePage from '../../pages/NewCoursePage';
import IdeaCards from '../shared/IdeaCards';
import { CREATE_PATH } from '../shared/paths';
import { topicsOf } from '../shared/topics';
import OptionSelects from './OptionSelects';
import {
  DEFAULT_CHOICES,
  buildPrefill,
  goalFromState,
  goalProblem,
  prefillFromState,
  type LearningChoices,
} from './options';

const STEP_LABELS = ['01 Your idea', '02 Your course', '03 Learn by doing'] as const;

/**
 * The Create view at `/courses/new` (Req 11). With `?builder=1` and a pre-fill in the router state
 * it shows the Program_Builder form, filled from the pre-fill (Req 11.5). A reload without the
 * state shows this view again.
 */
export default function CreateView() {
  const location = useLocation();
  const prefill = prefillFromState(location.state);
  const builder = new URLSearchParams(location.search).get('builder') === '1';
  if (builder && prefill) return <NewCoursePage prefill={prefill} />;
  return <CreateForm key={location.key} initialGoal={goalFromState(location.state) ?? ''} />;
}

function CreateForm({ initialGoal }: { initialGoal: string }) {
  const navigate = useNavigate();
  const { values } = useBranding();
  const topics = topicsOf(values).slice(0, 4);
  const baseId = useId();
  const [goal, setGoal] = useState(initialGoal);
  const [choices, setChoices] = useState<LearningChoices>(DEFAULT_CHOICES);
  const [problem, setProblem] = useState<string | null>(null);
  const goalRef = useRef<HTMLTextAreaElement>(null);
  const goalId = `${baseId}-goal`;
  const errorId = `${baseId}-goal-error`;

  const changeGoal = (next: string) => {
    setGoal(next);
    setProblem(null);
  };

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const found = goalProblem(goal);
    setProblem(found);
    if (found !== null) {
      goalRef.current?.focus();
      return;
    }
    navigate(`${CREATE_PATH}?builder=1`, { state: { prefill: buildPrefill(goal, choices) } });
  };

  return (
    <section aria-labelledby={`${baseId}-heading`} className="space-y-6">
      <header className="space-y-3">
        <h1 id={`${baseId}-heading`} className="font-heading text-3xl font-semibold text-fg">
          Start with curiosity
        </h1>
        <p className="text-muted">
          Describe what you want to learn. Shape a course around your level, time, and learning style.
        </p>
        <ol aria-label="Steps" className="flex flex-wrap gap-2 text-sm">
          {STEP_LABELS.map((label, index) => (
            <li
              key={label}
              aria-current={index === 0 ? 'step' : undefined}
              className={index === 0 ? 'badge-gold' : 'badge-outline'}
            >
              {label}
            </li>
          ))}
        </ol>
      </header>

      <form onSubmit={submit} noValidate className="card space-y-5">
        <div>
          <label htmlFor={goalId} className="field-label">
            Your learning goal
          </label>
          <textarea
            id={goalId}
            ref={goalRef}
            value={goal}
            onChange={(event) => changeGoal(event.target.value)}
            placeholder="I want to learn cloud engineering so I can deploy my first application…"
            aria-invalid={problem !== null ? 'true' : undefined}
            aria-describedby={problem !== null ? errorId : undefined}
            rows={4}
            className="field-input min-h-[7rem]"
          />
          {problem !== null && (
            <p id={errorId} role="alert" className="field-error">
              {problem}
            </p>
          )}
        </div>
        <OptionSelects idPrefix={`${baseId}-options`} value={choices} onChange={setChoices} />
        <div>
          <button type="submit" className="btn-accent">
            Build my learning path ✧
          </button>
        </div>
      </form>

      {topics.length > 0 && (
        <section aria-labelledby={`${baseId}-ideas`} className="space-y-3">
          <h2 id={`${baseId}-ideas`} className="font-heading text-xl font-semibold text-fg">
            Not sure where to start?
          </h2>
          <IdeaCards topics={topics} onSelect={changeGoal} />
        </section>
      )}
    </section>
  );
}
