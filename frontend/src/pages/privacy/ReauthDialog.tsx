import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { ApiError } from '../../api/client';
import { reauthenticate, type ReauthResult } from './privacyApi';

/**
 * Modal that re-authenticates the current Session (password, plus an MFA code where
 * MFA is enrolled) before an export or deletion request. Focus moves into the dialog
 * on open, stays trapped while open, and returns to the opener on close.
 */

export interface ReauthDialogProps {
  open: boolean;
  onClose: () => void;
  onSuccess: (result: ReauthResult) => void;
}

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function reauthError(err: unknown): string {
  if (err instanceof ApiError) {
    switch (err.code) {
      case 'reauth_failed':
        return 'That password or code is not correct. Try again.';
      case 'mfa_code_required':
        return 'Enter the code from your authenticator app, or a recovery code.';
      case 'account_locked':
        return err.retryAfter
          ? `Too many attempts. Try again in ${err.retryAfter} second${err.retryAfter === 1 ? '' : 's'}.`
          : 'Too many attempts. Try again later.';
      case 'service_unavailable':
        return 'Re-authentication is temporarily unavailable. Try again shortly.';
      default:
        return err.message || 'Something went wrong. Try again.';
    }
  }
  return 'Something went wrong. Try again.';
}

export default function ReauthDialog({ open, onClose, onSuccess }: ReauthDialogProps) {
  const id = useId();
  const titleId = `${id}-title`;
  const descId = `${id}-desc`;
  const passwordId = `${id}-password`;
  const codeId = `${id}-code`;

  const dialogRef = useRef<HTMLDivElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const codeRef = useRef<HTMLInputElement>(null);

  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [showCode, setShowCode] = useState(false);
  const [focusCode, setFocusCode] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Move focus in on open; give it back to the opener on close.
  useEffect(() => {
    if (!open) return undefined;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setPassword('');
    setCode('');
    setShowCode(false);
    setError(null);
    setBusy(false);
    passwordRef.current?.focus();
    return () => {
      if (opener && opener.isConnected) opener.focus();
    };
  }, [open]);

  useEffect(() => {
    if (focusCode && showCode) {
      codeRef.current?.focus();
      setFocusCode(false);
    }
  }, [focusCode, showCode]);

  if (!open) return null;

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      onClose();
      return;
    }
    if (e.key !== 'Tab' || !dialogRef.current) return;
    const items = Array.from(dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE));
    if (items.length === 0) {
      e.preventDefault();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (e.shiftKey && (active === first || !dialogRef.current.contains(active))) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && (active === last || !dialogRef.current.contains(active))) {
      e.preventDefault();
      first.focus();
    }
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    if (!password) {
      setError('Enter your password.');
      passwordRef.current?.focus();
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await reauthenticate(password, showCode ? code : undefined);
      setPassword('');
      setCode('');
      setBusy(false);
      onSuccess(result);
    } catch (err) {
      setBusy(false);
      setError(reauthError(err));
      if (err instanceof ApiError && err.code === 'mfa_code_required') {
        setShowCode(true);
        setFocusCode(true);
      }
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-brand-navy/60 p-4">
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descId}
        onKeyDown={onKeyDown}
        className="card w-full max-w-md space-y-5"
      >
        <h2 id={titleId} className="section-title">
          Confirm it is you
        </h2>
        <p id={descId} className="text-sm text-brand-navy">
          Enter your password to continue. This confirmation lasts 5 minutes.
        </p>
        <form onSubmit={onSubmit} noValidate className="space-y-4">
          <div>
            <label htmlFor={passwordId} className="field-label">
              Current password
            </label>
            <input
              ref={passwordRef}
              id={passwordId}
              type="password"
              autoComplete="current-password"
              spellCheck={false}
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="field-input"
            />
          </div>
          {showCode ? (
            <div>
              <label htmlFor={codeId} className="field-label">
                Authentication code
              </label>
              <input
                ref={codeRef}
                id={codeId}
                type="text"
                inputMode="numeric"
                autoComplete="one-time-code"
                spellCheck={false}
                value={code}
                onChange={(e) => setCode(e.target.value)}
                aria-describedby={`${codeId}-hint`}
                className="field-input"
              />
              <p id={`${codeId}-hint`} className="field-hint">
                The 6-digit code from your authenticator app, or a recovery code.
              </p>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => {
                setShowCode(true);
                setFocusCode(true);
              }}
              className="text-sm font-medium text-brand-navy underline"
            >
              I use two-factor authentication
            </button>
          )}
          {error && (
            <p role="alert" className="text-sm text-red-800">
              {error}
            </p>
          )}
          <div className="flex flex-wrap gap-3">
            <button type="submit" disabled={busy} className="btn-primary">
              {busy ? 'Confirming…' : 'Confirm'}
            </button>
            <button type="button" onClick={onClose} className="btn-secondary">
              Cancel
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
