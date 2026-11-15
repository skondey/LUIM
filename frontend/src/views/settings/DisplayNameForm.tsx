import { useId, useState, type FormEvent } from 'react';
import { checkDisplayName, DISPLAY_NAME_MAX, type DisplayNameProblem } from '../../shell/identity';
import { putDisplayName } from '../../shell/displayNameSync';
import { useToast } from '../../shell/ToastProvider';

const PROBLEM_MESSAGES: Readonly<Record<DisplayNameProblem, string>> = {
  empty: 'Enter a display name.',
  too_long: `The display name must be ${DISPLAY_NAME_MAX} characters or fewer.`,
  control_characters: 'The display name cannot contain control characters.',
};

export const SAVE_FAILED_MESSAGE = 'The display name could not be saved. Your text is still here. Try again.';

/**
 * The Display_Name form in Settings (Req 20.2, 20.8). A valid name is trimmed, NFC-normalised and
 * saved with `PUT /api/me/display-name`; a rejected or failed save keeps the stored name and the text
 * the user typed.
 */
export default function DisplayNameForm({
  current,
  onSaved,
}: {
  /** The Display_Name in effect now. */
  current: string;
  /** Called with the name the server stored. */
  onSaved: (name: string) => void;
}) {
  const baseId = useId();
  const inputId = `${baseId}-input`;
  const hintId = `${baseId}-hint`;
  const errorId = `${baseId}-error`;
  const toast = useToast();
  const [value, setValue] = useState(current);
  const [problem, setProblem] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const checked = checkDisplayName(value);
    if ('problem' in checked) {
      setProblem(PROBLEM_MESSAGES[checked.problem]);
      return;
    }
    setProblem(null);
    setSaving(true);
    try {
      const stored = await putDisplayName(checked.name);
      setValue(stored);
      onSaved(stored);
      toast.show('Display name saved.');
    } catch {
      setProblem(SAVE_FAILED_MESSAGE);
    } finally {
      setSaving(false);
    }
  };

  return (
    <form onSubmit={submit} noValidate className="space-y-3">
      <div>
        <label htmlFor={inputId} className="field-label">
          Display name
        </label>
        <input
          id={inputId}
          type="text"
          autoComplete="nickname"
          value={value}
          onChange={(event) => {
            setValue(event.target.value);
            setProblem(null);
          }}
          aria-invalid={problem !== null ? 'true' : undefined}
          aria-describedby={problem !== null ? `${hintId} ${errorId}` : hintId}
          className="field-input max-w-md"
        />
        <p id={hintId} className="field-hint">
          Shown in your greeting, your avatar and the navigation. Use 1 to {DISPLAY_NAME_MAX} characters.
        </p>
        {problem !== null && (
          <p id={errorId} role="alert" className="field-error">
            {problem}
          </p>
        )}
      </div>
      <button type="submit" disabled={saving} className="btn-accent">
        {saving ? 'Saving…' : 'Save display name'}
      </button>
    </form>
  );
}
