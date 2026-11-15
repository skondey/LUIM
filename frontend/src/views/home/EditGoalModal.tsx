import { useId, useState, type FormEvent } from 'react';
import { updateGoals, type GoalsResponse } from '../../learning/api';
import Modal from '../../shell/Modal';
import { WEEKLY_GOAL_MAX, WEEKLY_GOAL_MESSAGE, WEEKLY_GOAL_MIN, checkMilestone, parseWeeklyGoal } from './goals';

export interface EditGoalModalProps {
  open: boolean;
  /** Weekly_Goal and Milestone_Text as the milestone panel shows them. */
  weeklyGoal: number;
  milestone: string;
  onClose: () => void;
  onSaved: (saved: GoalsResponse) => void;
}

/**
 * "Edit learning goal" (Req 10.5 to 10.7, 10.11). Closing without saving keeps the stored values.
 * A failed save keeps the Modal open with the entered values.
 */
export default function EditGoalModal(props: EditGoalModalProps) {
  return (
    <Modal open={props.open} title="Edit learning goal" onClose={props.onClose}>
      {props.open && <GoalForm {...props} />}
    </Modal>
  );
}

function GoalForm({ weeklyGoal, milestone, onClose, onSaved }: EditGoalModalProps) {
  const baseId = useId();
  const [goalText, setGoalText] = useState(String(weeklyGoal));
  const [milestoneText, setMilestoneText] = useState(milestone);
  const [goalError, setGoalError] = useState<string | null>(null);
  const [milestoneError, setMilestoneError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const goal = parseWeeklyGoal(goalText);
    const milestoneResult = checkMilestone(milestoneText);
    const milestoneProblem = 'error' in milestoneResult ? milestoneResult.error : null;
    setGoalError(goal === null ? WEEKLY_GOAL_MESSAGE : null);
    setMilestoneError(milestoneProblem);
    if (goal === null || 'error' in milestoneResult) return;
    setSaving(true);
    setFormError(null);
    try {
      const saved = await updateGoals({ weekly_goal: goal, milestone_text: milestoneResult.value });
      onSaved(saved);
    } catch {
      setFormError('The goal could not be saved. Try again.');
      setSaving(false);
    }
  };

  const goalFieldId = `${baseId}-goal`;
  const milestoneFieldId = `${baseId}-milestone`;

  return (
    <form onSubmit={submit} noValidate className="space-y-5">
      <div>
        <label htmlFor={goalFieldId} className="field-label">
          Weekly goal (learning days, {WEEKLY_GOAL_MIN} to {WEEKLY_GOAL_MAX})
        </label>
        <input
          id={goalFieldId}
          type="text"
          inputMode="numeric"
          value={goalText}
          onChange={(event) => {
            setGoalText(event.target.value);
            setGoalError(null);
          }}
          aria-invalid={goalError !== null ? 'true' : undefined}
          aria-describedby={goalError !== null ? `${goalFieldId}-error` : undefined}
          className="field-input"
        />
        {goalError !== null && (
          <p id={`${goalFieldId}-error`} role="alert" className="field-error">
            {goalError}
          </p>
        )}
      </div>
      <div>
        <label htmlFor={milestoneFieldId} className="field-label">
          Milestone
        </label>
        <input
          id={milestoneFieldId}
          type="text"
          value={milestoneText}
          onChange={(event) => {
            setMilestoneText(event.target.value);
            setMilestoneError(null);
          }}
          aria-invalid={milestoneError !== null ? 'true' : undefined}
          aria-describedby={milestoneError !== null ? `${milestoneFieldId}-error` : undefined}
          className="field-input"
        />
        {milestoneError !== null && (
          <p id={`${milestoneFieldId}-error`} role="alert" className="field-error">
            {milestoneError}
          </p>
        )}
      </div>
      {formError !== null && (
        <p role="alert" className="field-error">
          {formError}
        </p>
      )}
      <div className="flex flex-wrap gap-3">
        <button type="submit" disabled={saving} className="btn-accent">
          Save goal
        </button>
        <button type="button" onClick={onClose} className="btn-secondary">
          Cancel
        </button>
      </div>
    </form>
  );
}
