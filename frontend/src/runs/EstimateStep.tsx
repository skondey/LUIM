import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import {
  credits,
  estimateProgram,
  formatDateTime,
  formatUtcDate,
  programError,
  startProgram,
  type CreditPack,
  type ProgramError,
  type ProgramEstimate,
  type ProgramRequest,
  type StartProgramResponse,
} from './programsApi';

/** Credit packs a Learner can buy; each links to the pricing page (Req 11.3). */
export function CreditPackList({ packs }: { packs: CreditPack[] }) {
  return (
    <div className="mt-3">
      <p className="text-sm font-semibold text-brand-ink">Credit packs</p>
      {packs.length > 0 ? (
        <ul className="mt-2 grid gap-2 sm:grid-cols-2" aria-label="Credit packs">
          {packs.map((p) => (
            <li key={p.id}>
              <Link
                to="/pricing"
                className="flex items-center justify-between gap-3 rounded-xl border border-slate-300 bg-white p-3 hover:border-brand-navy/60 focus:outline-none focus:ring-2 focus:ring-brand-gold"
              >
                <span>
                  <span className="block font-semibold text-brand-ink">{p.name}</span>
                  <span className="block text-sm text-slate-600">{credits(p.credits)}</span>
                </span>
                <span className="badge-gold">{p.price}</span>
              </Link>
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-1 text-sm text-slate-600">
          See <Link to="/pricing" className="font-semibold text-brand-navy underline">pricing</Link> for Credit packs.
        </p>
      )}
    </div>
  );
}

function Notice({ tone, children }: { tone: 'warn' | 'error'; children: ReactNode }) {
  const cls =
    tone === 'error'
      ? 'border-red-700/30 bg-red-50 text-red-800'
      : 'border-brand-gold/60 bg-brand-surface text-brand-ink';
  return (
    <div role="alert" className={`rounded-xl border p-3 text-sm ${cls}`}>
      {children}
    </div>
  );
}

function ShortfallMessage({ shortfall, balance, negative }: { shortfall: number; balance: number; negative: boolean }) {
  return negative ? (
    <p>
      Your Credit balance is negative ({balance.toLocaleString()}). Buy a Credit pack to bring it above zero before
      starting a program.
    </p>
  ) : (
    <p>You need {credits(shortfall)} more to start this program. Buy a Credit pack to continue.</p>
  );
}

type Phase = 'estimating' | 'ready' | 'starting';

export interface EstimateStepProps {
  /** The validated "New program" request (auto mode, stock voice). */
  request: ProgramRequest;
  onStarted: (res: StartProgramResponse) => void;
  /** Return to the form without starting. */
  onBack?: () => void;
}

/**
 * Shows the Credits a program needs and the balance, and starts it only on an
 * explicit "Confirm and start" (Req 11.1-11.3, 11.5, 11.6, 9.6).
 */
export default function EstimateStep({ request, onStarted, onBack }: EstimateStepProps) {
  const [phase, setPhase] = useState<Phase>('estimating');
  const [estimate, setEstimate] = useState<ProgramEstimate | null>(null);
  const [error, setError] = useState<ProgramError | null>(null);
  const ctrl = useRef<AbortController | null>(null);

  const runEstimate = useCallback(() => {
    ctrl.current?.abort();
    const c = new AbortController();
    ctrl.current = c;
    setPhase('estimating');
    setError(null);
    estimateProgram(request, c.signal)
      .then((e) => {
        if (c.signal.aborted) return;
        setEstimate(e);
        setPhase('ready');
      })
      .catch((err) => {
        if (c.signal.aborted) return;
        setEstimate(null);
        setError(programError(err));
        setPhase('ready');
      });
  }, [request]);

  useEffect(() => {
    runEstimate();
    return () => ctrl.current?.abort();
  }, [runEstimate]);

  async function confirm() {
    if (!estimate) return;
    setPhase('starting');
    setError(null);
    try {
      const res = await startProgram(request, estimate.estimate_id);
      onStarted(res);
    } catch (err) {
      setError(programError(err));
      setPhase('ready');
    }
  }

  const stale = error?.kind === 'estimate_missing' || error?.kind === 'estimate_stale';
  const insufficient = error?.kind === 'insufficient_credits' ? error : null;
  const shortEstimate = estimate && !estimate.sufficient && !error ? estimate : null;
  const canConfirm = phase === 'ready' && !!estimate && estimate.sufficient && !error;

  return (
    <section aria-labelledby="estimate-heading" aria-busy={phase !== 'ready'} className="card space-y-4">
      <div>
        <p className="text-xs font-semibold uppercase tracking-[0.16em] text-slate-600">Estimate</p>
        <h2 id="estimate-heading" className="font-heading text-xl font-semibold">
          Confirm the Credits for this program
        </h2>
        <p className="text-sm text-slate-600">Nothing is charged until you confirm.</p>
      </div>

      {phase === 'estimating' && (
        <p role="status" className="text-sm text-slate-600">
          Estimating…
        </p>
      )}

      {estimate && phase !== 'estimating' && (
        <dl className="grid gap-3 sm:grid-cols-2">
          <div className="rounded-xl border border-brand-navy/10 bg-brand-surface p-3">
            <dt className="text-sm text-slate-600">Credits needed</dt>
            <dd className="font-heading text-2xl font-semibold text-brand-ink" data-testid="credits-needed">
              {estimate.credits.toLocaleString()}
            </dd>
          </div>
          <div className="rounded-xl border border-brand-navy/10 bg-brand-surface p-3">
            <dt className="text-sm text-slate-600">Your balance</dt>
            <dd
              className={`font-heading text-2xl font-semibold ${estimate.balance < 0 ? 'text-red-800' : 'text-brand-ink'}`}
              data-testid="credit-balance"
            >
              {estimate.balance.toLocaleString()}
            </dd>
          </div>
        </dl>
      )}

      {estimate && estimate.sufficient && !error && phase !== 'estimating' && (
        <p className="text-xs text-slate-600">
          This estimate is valid until {formatDateTime(estimate.expires_at)}. A run that needs more Credits pauses
          and asks for your approval.
        </p>
      )}

      {shortEstimate && (
        <Notice tone="warn">
          <ShortfallMessage
            shortfall={shortEstimate.shortfall}
            balance={shortEstimate.balance}
            negative={shortEstimate.balance < 0}
          />
          <CreditPackList packs={shortEstimate.credit_packs} />
        </Notice>
      )}

      {insufficient && (
        <Notice tone="warn">
          <ShortfallMessage
            shortfall={insufficient.shortfall}
            balance={insufficient.balance}
            negative={insufficient.negativeBalance}
          />
          <CreditPackList packs={insufficient.creditPacks} />
        </Notice>
      )}

      {error?.kind === 'cap_reached' && (
        <Notice tone="warn">
          <p>
            Program generation is paused by the {error.cap || 'spending'} limit until{' '}
            <time dateTime={error.resetsAt}>{formatUtcDate(error.resetsAt)}</time>. You can start a program again
            after that date.
          </p>
        </Notice>
      )}

      {stale && (
        <Notice tone="warn">
          <p>
            {error?.kind === 'estimate_stale'
              ? 'This estimate has expired or no longer matches the program. Get a new estimate to continue.'
              : 'This estimate was not found or was already used. Get a new estimate to continue.'}
          </p>
        </Notice>
      )}

      {error?.kind === 'other' && <Notice tone="error">{error.message || 'Could not price this program.'}</Notice>}

      <div className="flex flex-wrap gap-3">
        {!error && !shortEstimate && (
          <button type="button" className="btn-accent" disabled={!canConfirm} onClick={confirm}>
            {phase === 'starting' ? 'Starting…' : 'Confirm and start'}
          </button>
        )}
        {(error || shortEstimate) && (
          <button type="button" className="btn-primary" onClick={runEstimate} disabled={phase !== 'ready'}>
            {stale ? 'Get a new estimate' : 'Estimate again'}
          </button>
        )}
        {onBack && (
          <button type="button" className="btn-secondary" onClick={onBack} disabled={phase === 'starting'}>
            Back to the form
          </button>
        )}
      </div>
    </section>
  );
}
