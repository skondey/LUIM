import { useEffect, useState, type FormEvent } from 'react';
import PageHero from '../../components/layout/PageHero';
import SafeText from '../../components/SafeText';
import {
  AUDIT_FILTER_PATTERN,
  adminErrorMessage,
  listAudit,
  verifyAudit,
  type AuditEntry,
  type AuditFilters,
  type AuditVerifyResult,
} from './adminApi';

/**
 * Admin_Console Audit_Log (Req 20.4, 20.5): entries newest first, filtered by action,
 * actor id or target id, paged with `before_seq`. "Verify chain" recomputes the hash
 * chain and reports the count verified or the first failing sequence number.
 */

const PAGE_SIZE = 50;
const FILTER_MESSAGE = 'Use letters, digits and . _ : - only (up to 64 characters).';

type FilterKey = 'action' | 'actorId' | 'targetId';
const FILTER_FIELDS: ReadonlyArray<{ key: FilterKey; label: string }> = [
  { key: 'action', label: 'Action' },
  { key: 'actorId', label: 'Actor id' },
  { key: 'targetId', label: 'Target id' },
];

function detailsText(details: unknown): string {
  if (details === null || details === undefined) return '';
  try {
    return JSON.stringify(details);
  } catch {
    return String(details);
  }
}

export default function AuditPage() {
  const [form, setForm] = useState<Record<FilterKey, string>>({ action: '', actorId: '', targetId: '' });
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<FilterKey, string>>>({});
  const [applied, setApplied] = useState<AuditFilters>({});
  const [entries, setEntries] = useState<AuditEntry[] | null>(null);
  const [nextBefore, setNextBefore] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [verify, setVerify] = useState<AuditVerifyResult | null>(null);
  const [verifyError, setVerifyError] = useState<string | null>(null);
  const [verifying, setVerifying] = useState(false);

  async function load(filters: AuditFilters, append: boolean) {
    setBusy(true);
    setError(null);
    try {
      const page = await listAudit({ ...filters, limit: PAGE_SIZE });
      setEntries((prev) => (append ? [...(prev ?? []), ...page.entries] : page.entries));
      setNextBefore(page.next_before_seq);
    } catch (err) {
      setError(adminErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    void load({}, false);
  }, []);

  function onFilter(e: FormEvent) {
    e.preventDefault();
    const errs: Partial<Record<FilterKey, string>> = {};
    const filters: AuditFilters = {};
    for (const { key } of FILTER_FIELDS) {
      const value = form[key].trim();
      if (!value) continue;
      if (AUDIT_FILTER_PATTERN.test(value)) filters[key] = value;
      else errs[key] = FILTER_MESSAGE;
    }
    setFieldErrors(errs);
    if (Object.keys(errs).length) return;
    setApplied(filters);
    void load(filters, false);
  }

  async function onVerify() {
    setVerifying(true);
    setVerifyError(null);
    try {
      setVerify(await verifyAudit());
    } catch (err) {
      setVerify(null);
      setVerifyError(adminErrorMessage(err));
    } finally {
      setVerifying(false);
    }
  }

  return (
    <section aria-labelledby="admin-audit-heading">
      <PageHero
        headingId="admin-audit-heading"
        eyebrow="Admin_Console"
        title="Audit log"
        lead="Every security and admin action, newest first. Entries are hash-chained; verify the chain to detect changes."
      />
      <div className="space-y-6">
        <div className="card space-y-3">
          <h2 className="section-title">Chain check</h2>
          <button type="button" className="btn-secondary" onClick={onVerify} disabled={verifying}>
            {verifying ? 'Verifying…' : 'Verify chain'}
          </button>
          <div role="status" className="text-sm">
            {verify &&
              (verify.ok ? (
                <SafeText as="p" className="text-green-800" text={`Chain intact: ${verify.verified} entries verified.`} />
              ) : (
                <>
                  <SafeText
                    as="p"
                    className="font-semibold text-red-700"
                    text={`Chain broken at sequence ${verify.failed_seq ?? 'unknown'} (${verify.verified} entries verified before it).`}
                  />
                  {verify.reason && <SafeText as="p" className="text-slate-800" text={verify.reason} />}
                </>
              ))}
          </div>
          {verifyError && (
            <div role="alert">
              <SafeText as="p" className="text-sm text-red-700" text={verifyError} />
            </div>
          )}
        </div>

        <form onSubmit={onFilter} className="card space-y-3" aria-label="Filter audit entries" noValidate>
          <div className="grid gap-3 sm:grid-cols-3">
            {FILTER_FIELDS.map(({ key, label }) => {
              const id = `admin-audit-${key}`;
              const err = fieldErrors[key];
              return (
                <div key={key}>
                  <label htmlFor={id} className="field-label">
                    {label}
                  </label>
                  <input
                    id={id}
                    type="text"
                    spellCheck={false}
                    maxLength={64}
                    value={form[key]}
                    onChange={(e) => setForm((prev) => ({ ...prev, [key]: e.target.value }))}
                    aria-invalid={err ? true : undefined}
                    aria-describedby={err ? `${id}-error` : undefined}
                    className="field-input"
                  />
                  {err && (
                    <p id={`${id}-error`} className="field-error">
                      {err}
                    </p>
                  )}
                </div>
              );
            })}
          </div>
          <button type="submit" className="btn-primary" disabled={busy}>
            Apply filters
          </button>
        </form>

        <div className="card space-y-3">
          {error && (
            <div role="alert">
              <SafeText as="p" className="text-sm text-red-700" text={error} />
            </div>
          )}
          {entries === null && !error && <p className="text-sm text-slate-700">Loading…</p>}
          {entries && entries.length === 0 && <p className="text-sm text-slate-700">No entries match.</p>}
          {entries && entries.length > 0 && (
            <div className="overflow-x-auto">
              <table className="min-w-full text-left text-sm">
                <caption className="sr-only">Audit entries</caption>
                <thead>
                  <tr className="border-b border-slate-300">
                    <th scope="col" className="py-2 pr-4">Seq</th>
                    <th scope="col" className="py-2 pr-4">Time (UTC)</th>
                    <th scope="col" className="py-2 pr-4">Action</th>
                    <th scope="col" className="py-2 pr-4">Outcome</th>
                    <th scope="col" className="py-2 pr-4">Actor</th>
                    <th scope="col" className="py-2 pr-4">Target</th>
                    <th scope="col" className="py-2 pr-4">IP</th>
                    <th scope="col" className="py-2 pr-4">Details</th>
                  </tr>
                </thead>
                <tbody>
                  {entries.map((e) => (
                    <tr key={e.seq} className="border-b border-slate-200 align-top">
                      <td className="py-2 pr-4 font-mono">{e.seq}</td>
                      <td className="py-2 pr-4"><SafeText text={e.ts} /></td>
                      <td className="py-2 pr-4 font-mono"><SafeText text={e.action} /></td>
                      <td className="py-2 pr-4"><SafeText text={e.outcome} /></td>
                      <td className="py-2 pr-4 font-mono"><SafeText text={e.actor_id ?? '—'} /></td>
                      <td className="py-2 pr-4 font-mono"><SafeText text={e.target_id ?? '—'} /></td>
                      <td className="py-2 pr-4 font-mono"><SafeText text={e.source_ip ?? '—'} /></td>
                      <td className="max-w-xs break-all py-2 pr-4 font-mono text-xs"><SafeText text={detailsText(e.details)} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {nextBefore !== null && (
            <button
              type="button"
              className="btn-secondary"
              disabled={busy}
              onClick={() => void load({ ...applied, beforeSeq: nextBefore }, true)}
            >
              {busy ? 'Loading…' : 'Older entries'}
            </button>
          )}
        </div>
      </div>
    </section>
  );
}
