import { useState, type FormEvent } from 'react';
import PageHero from '../../components/layout/PageHero';
import SafeText from '../../components/SafeText';
import { CAPS, adminErrorMessage, capFieldErrors, reasonProblem, updateCap, type CapChange } from './adminApi';

/**
 * Admin_Console cost caps (Req 28.7, 28.12). `PUT /api/admin/caps/{name}` sets a cap
 * in USD (0 disables it) with a reason; the change applies to the next cap check
 * and is audited. The server has no read route for caps, so this page lists the
 * caps and shows the previous and new value of each change made here.
 *
 * A refused change keeps the typed values and shows each field error next to its field.
 */

const USD_PATTERN = /^\d{1,6}(\.\d{1,2})?$/;
const VALUE_MESSAGE = 'Enter an amount in USD from 0.00 to 100,000 with at most 2 decimal places.';

type Errors = Record<string, string>;

function labelFor(name: string): string {
  return CAPS.find((c) => c.name === name || c.kind === name)?.label ?? name;
}

export default function CapsPage() {
  const [cap, setCap] = useState(CAPS[0]?.kind ?? 'gen_user');
  const [value, setValue] = useState('');
  const [reason, setReason] = useState('');
  const [errors, setErrors] = useState<Errors>({});
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [changes, setChanges] = useState<CapChange[]>([]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    const local: Errors = {};
    const v = value.trim();
    if (!USD_PATTERN.test(v) || Number(v) > 100000) local.value = VALUE_MESSAGE;
    const rp = reasonProblem(reason);
    if (rp) local.reason = rp;
    if (Object.keys(local).length) {
      setErrors(local);
      setMessage('Fix the highlighted fields and try again.');
      return;
    }
    setBusy(true);
    setErrors({});
    setMessage(null);
    try {
      const record = await updateCap(cap, v, reason.trim());
      setChanges((prev) => [record, ...prev]);
      setValue('');
      setReason('');
    } catch (err) {
      setErrors(capFieldErrors(err));
      setMessage(adminErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const field = (id: string, err: string | undefined, hint: boolean) => ({
    id,
    'aria-invalid': err ? true : undefined,
    'aria-describedby': [hint ? `${id}-hint` : '', err ? `${id}-error` : ''].filter(Boolean).join(' ') || undefined,
    className: 'field-input sm:max-w-md',
  });
  const errorLine = (id: string, err: string | undefined) =>
    err ? (
      <p id={`${id}-error`} className="field-error">
        {err}
      </p>
    ) : null;

  return (
    <section aria-labelledby="admin-caps-heading">
      <PageHero
        headingId="admin-caps-heading"
        eyebrow="Admin_Console"
        title="Cost caps"
        lead="Spending limits in USD for generation and the Assistant. A change applies to the next check and is audited."
      />
      <div className="space-y-6">
        <form onSubmit={onSubmit} className="card space-y-3" aria-label="Change a cap" noValidate>
          <div>
            <label htmlFor="admin-cap-name" className="field-label">
              Cap
            </label>
            <select value={cap} onChange={(e) => setCap(e.target.value)} {...field('admin-cap-name', errors.cap, false)}>
              {CAPS.map((c) => (
                <option key={c.kind} value={c.kind}>
                  {c.label}
                </option>
              ))}
            </select>
            {errorLine('admin-cap-name', errors.cap)}
          </div>
          <div>
            <label htmlFor="admin-cap-value" className="field-label">
              New value (USD)
            </label>
            <input
              type="text"
              inputMode="decimal"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              {...field('admin-cap-value', errors.value, true)}
            />
            <p id="admin-cap-value-hint" className="field-hint">
              From 0.00 to 100,000, at most 2 decimal places. 0 disables the cap.
            </p>
            {errorLine('admin-cap-value', errors.value)}
          </div>
          <div>
            <label htmlFor="admin-cap-reason" className="field-label">
              Reason
            </label>
            <textarea
              rows={2}
              maxLength={1000}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              {...field('admin-cap-reason', errors.reason, true)}
            />
            <p id="admin-cap-reason-hint" className="field-hint">
              10 to 500 characters. It is kept in the audit log; do not include email addresses.
            </p>
            {errorLine('admin-cap-reason', errors.reason)}
          </div>
          <button type="submit" className="btn-primary" disabled={busy}>
            {busy ? 'Saving…' : 'Change cap'}
          </button>
          {message && (
            <div role="alert">
              <SafeText as="p" className="text-sm text-red-700" text={message} />
            </div>
          )}
        </form>

        <div className="card space-y-3">
          <h2 className="section-title">Changes made here</h2>
          {changes.length === 0 ? (
            <p className="text-sm text-slate-700">No changes yet in this visit.</p>
          ) : (
            <ul aria-label="Cap changes" className="space-y-2 text-sm">
              {changes.map((c) => (
                <li key={c.id}>
                  <SafeText
                    text={`${labelFor(c.cap_name)} (${c.cap_name}): ${c.previous_usd ?? 'not set'} → ${c.new_usd} USD${c.changed_at ? ` at ${c.changed_at}` : ''}`}
                  />
                  <SafeText as="p" className="text-slate-700" text={`Reason: ${c.reason}`} />
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}
