import { useState, type FormEvent } from 'react';
import { changePassword, MIN_PASSWORD_LENGTH, validatePasswordForm, type PasswordFormErrors, type PasswordFormValues } from '../api/auth';
import { ApiError } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import Icon from '../components/layout/Icon';
import PageHero from '../components/layout/PageHero';

const EMPTY: PasswordFormValues = { current: '', next: '', confirm: '' };

const FIELDS: { key: keyof PasswordFormValues; label: string; autoComplete: string; hint?: string }[] = [
  { key: 'current', label: 'Current password', autoComplete: 'current-password' },
  {
    key: 'next',
    label: 'New password',
    autoComplete: 'new-password',
    hint: `At least ${MIN_PASSWORD_LENGTH} characters. A short passphrase works well.`,
  },
  { key: 'confirm', label: 'Confirm new password', autoComplete: 'new-password' },
];

function messageFor(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 400) return err.message === 'current password is incorrect' ? 'Your current password is incorrect.' : err.message;
    if (err.status === 422) return 'The new password does not meet the requirements.';
    if (err.status === 429) return 'Too many attempts. Wait a minute and try again.';
    return err.message;
  }
  return err instanceof Error ? err.message : 'Could not change the password.';
}

export default function AccountPage() {
  const { user, signOut } = useAuth();
  const [values, setValues] = useState<PasswordFormValues>(EMPTY);
  const [errors, setErrors] = useState<PasswordFormErrors>({});
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    const found = validatePasswordForm(values);
    setErrors(found);
    setDone(false);
    const first = FIELDS.find((f) => found[f.key]);
    if (first) {
      document.getElementById(`pw-${first.key}`)?.focus();
      return;
    }
    setSubmitting(true);
    setSubmitError(null);
    try {
      await changePassword({ current_password: values.current, new_password: values.next });
      setValues(EMPTY);
      setDone(true);
    } catch (err) {
      setSubmitError(messageFor(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <section aria-labelledby="account-heading">
      <PageHero
        headingId="account-heading"
        eyebrow="Account"
        title="Account & security"
        lead={user ? `Signed in as ${user.email}.` : undefined}
      />

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_18rem]">
        <form onSubmit={onSubmit} noValidate className="card space-y-5" aria-labelledby="pw-title">
          <h2 id="pw-title" className="section-title">
            <span className="icon-tile">
              <Icon name="key" />
            </span>
            Change password
          </h2>
          {FIELDS.map((f) => {
            const error = errors[f.key];
            const describedBy = [f.hint ? `pw-${f.key}-hint` : '', error ? `pw-${f.key}-error` : '']
              .filter(Boolean)
              .join(' ');
            return (
              <div key={f.key}>
                <label htmlFor={`pw-${f.key}`} className="field-label">
                  {f.label}
                </label>
                <input
                  id={`pw-${f.key}`}
                  type="password"
                  autoComplete={f.autoComplete}
                  value={values[f.key]}
                  onChange={(e) => {
                    const value = e.target.value;
                    setValues((prev) => ({ ...prev, [f.key]: value }));
                  }}
                  aria-invalid={error ? true : undefined}
                  aria-describedby={describedBy || undefined}
                  className="field-input sm:max-w-md"
                />
                {f.hint && (
                  <p id={`pw-${f.key}-hint`} className="field-hint">
                    {f.hint}
                  </p>
                )}
                {error && (
                  <p id={`pw-${f.key}-error`} className="field-error">
                    {error}
                  </p>
                )}
              </div>
            );
          })}
          {submitError && (
            <p role="alert" className="text-sm text-red-800">
              {submitError}
            </p>
          )}
          <p role="status" className="text-sm font-medium text-brand-navy">
            {done ? 'Password changed. Use the new password next time you sign in.' : ''}
          </p>
          <button type="submit" disabled={submitting} className="btn-primary">
            {submitting ? 'Saving…' : 'Change password'}
          </button>
        </form>

        <aside className="card h-fit">
          <h2 className="section-title text-lg">
            <span className="icon-tile">
              <Icon name="logout" />
            </span>
            Sign out
          </h2>
          <p className="mt-2 text-sm text-slate-600">
            Ends the session in this browser tab. Sessions on other devices expire on their own.
          </p>
          <button type="button" onClick={signOut} className="btn-secondary mt-4 w-full">
            Sign out
          </button>
        </aside>
      </div>
    </section>
  );
}
