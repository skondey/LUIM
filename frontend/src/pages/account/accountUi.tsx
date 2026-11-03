import { useState } from 'react';
import { ApiError } from '../../api/client';

/** Shared pieces for the signed-in account security pages (MFA, recovery codes, sessions). */

/** One-line message for a failed account request. */
export function accountError(err: unknown, fallback = 'Something went wrong. Try again.'): string {
  if (err instanceof ApiError) {
    if (err.status === 429) {
      return err.retryAfter
        ? `Too many attempts. Try again in ${err.retryAfter} second${err.retryAfter === 1 ? '' : 's'}.`
        : 'Too many attempts. Try again later.';
    }
    if (err.code === 'mfa_required_for_role') return 'MFA is required for this account’s role and cannot be turned off.';
    if (err.code === 'not_found') return 'This item no longer exists.';
    return err.message || fallback;
  }
  return err instanceof Error && err.message ? err.message : fallback;
}

/** Copies text to the clipboard; resolves false when the browser refuses. */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (!navigator.clipboard?.writeText) return false;
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

interface FieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  hint?: string;
  type?: string;
  autoComplete?: string;
  inputMode?: 'numeric' | 'text';
}

export function Field({ id, label, value, onChange, hint, type = 'text', autoComplete, inputMode }: FieldProps) {
  return (
    <div>
      <label htmlFor={id} className="field-label">
        {label}
      </label>
      <input
        id={id}
        type={type}
        value={value}
        autoComplete={autoComplete}
        inputMode={inputMode}
        spellCheck={false}
        required
        onChange={(e) => onChange(e.target.value)}
        aria-describedby={hint ? `${id}-hint` : undefined}
        className="field-input sm:max-w-md"
      />
      {hint && (
        <p id={`${id}-hint`} className="field-hint">
          {hint}
        </p>
      )}
    </div>
  );
}

/**
 * Recovery codes, shown once (Req 17.5). The caller drops the codes from state
 * when `onDone` runs; the server never returns them again.
 */
export function RecoveryCodesPanel({ codes, onDone, doneLabel = 'Continue' }: { codes: string[]; onDone: () => void; doneLabel?: string }) {
  const [saved, setSaved] = useState(false);
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle');

  async function onCopy() {
    setCopyState((await copyText(codes.join('\n'))) ? 'copied' : 'failed');
  }

  return (
    <section className="card space-y-4" aria-labelledby="recovery-title">
      <h2 id="recovery-title" className="section-title">
        Your recovery codes
      </h2>
      <p className="text-sm text-slate-700">
        Each code signs you in once if you lose your authenticator. Store them somewhere safe. This is the only time
        they are shown.
      </p>
      <ul aria-label="Recovery codes" className="grid max-w-md grid-cols-2 gap-2 font-mono text-sm">
        {codes.map((code) => (
          <li key={code} className="rounded-lg border border-brand-navy/20 bg-brand-surface px-3 py-1.5 text-brand-ink">
            {code}
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" onClick={onCopy} className="btn-secondary">
          Copy codes
        </button>
        <span role="status" className="text-sm text-slate-700">
          {copyState === 'copied' ? 'Copied to the clipboard.' : copyState === 'failed' ? 'Copy failed. Select and copy the codes manually.' : ''}
        </span>
      </div>
      <label className="flex items-center gap-2 text-sm font-medium text-brand-ink">
        <input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} />
        I have saved these codes
      </label>
      <button type="button" onClick={onDone} disabled={!saved} className="btn-primary">
        {doneLabel}
      </button>
    </section>
  );
}
