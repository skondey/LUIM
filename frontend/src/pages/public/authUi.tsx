import type { InputHTMLAttributes, ReactNode } from 'react';
import { ApiError, type FieldError } from '../../api/client';
import { PublicHeader } from '../../components/PublicHeader';

/** Shared layout and form pieces for the public account pages (sign-in, sign-up, verify, reset). */

export const INPUT_CLASS =
  'w-full rounded border border-field-border bg-panel px-3 py-2 text-fg focus:border-focus focus:outline-none focus:ring-2 focus:ring-focus';
export const BUTTON_CLASS =
  'w-full rounded bg-accent px-4 py-2 font-medium text-on-accent hover:bg-accent/90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus disabled:opacity-60';
export const LINK_CLASS = 'font-medium text-fg underline hover:text-fg/80';

export function AuthShell({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="flex min-h-screen items-center justify-center bg-panel px-4">
      <div className="w-full max-w-sm rounded-2xl border border-line bg-panel p-5 shadow-card sm:p-8">
        <PublicHeader>
          <h1 className="mb-6 text-center font-heading text-2xl font-semibold text-fg">{title}</h1>
        </PublicHeader>
        {children}
      </div>
    </main>
  );
}

interface TextFieldProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'onChange' | 'className'> {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  error?: string;
}

/** Labelled input; a field error is linked with `aria-describedby` and announced. */
export function TextField({ id, label, value, onChange, error, ...rest }: TextFieldProps) {
  const errorId = `${id}-error`;
  return (
    <div>
      <label htmlFor={id} className="mb-1 block text-sm font-medium text-fg">
        {label}
      </label>
      <input
        id={id}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? errorId : undefined}
        className={INPUT_CLASS}
        {...rest}
      />
      {error && (
        <p id={errorId} role="alert" className="mt-1 text-sm text-danger">
          {error}
        </p>
      )}
    </div>
  );
}

export function FormAlert({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <p role="alert" className="text-sm text-danger">
      {message}
    </p>
  );
}

export function FormStatus({ children }: { children: ReactNode }) {
  return (
    <p role="status" className="text-sm text-fg">
      {children}
    </p>
  );
}

const RULE_MESSAGES: Record<string, string> = {
  email_invalid: 'Enter a valid email address of up to 254 characters.',
  password_policy: 'Use a password of 12 to 128 printable characters.',
  password_breached: 'This password appears in a known data breach. Choose a different one.',
  display_name_length: 'Use a display name of 1 to 80 characters.',
  display_name_control_characters: 'The display name must not contain control characters.',
  terms_acceptance_required: 'Accept the terms of service and the privacy policy to continue.',
};

/** Human message for one `{name, rule}` field error. */
export function fieldMessage(field: FieldError): string {
  return RULE_MESSAGES[field.rule] ?? 'Check this value.';
}

/** `{fieldName: message}` from an error's `fields`; the first rule per field wins. */
export function fieldErrors(err: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (err instanceof ApiError && err.fields) {
    for (const f of err.fields) out[f.name] ??= fieldMessage(f);
  }
  return out;
}

/** One-line message for a failed request. */
export function errorMessage(err: unknown, fallback = 'Something went wrong. Try again.'): string {
  if (err instanceof ApiError) {
    if (err.status === 429) {
      return err.retryAfter
        ? `Too many attempts. Try again in ${Math.max(1, Math.ceil(err.retryAfter / 60))} minute(s).`
        : 'Too many attempts. Try again later.';
    }
    return err.message || fallback;
  }
  return err instanceof Error && err.message ? err.message : fallback;
}
