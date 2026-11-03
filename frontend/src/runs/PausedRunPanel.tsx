import { useState } from 'react';
import CancelledRunSummary from './CancelledRunSummary';
import { CreditPackList } from './EstimateStep';
import {
  approveProgram,
  credits,
  declineProgram,
  formatDateTime,
  programError,
  type ApproveProgramResponse,
  type CancelledRun,
  type CreditPack,
} from './programsApi';

export interface PausedRunPanelProps {
  runId: string;
  /** `billing.additional_credits` from `GET /api/programs/{id}`. */
  additionalCredits: number;
  /** `billing.approval_deadline` (ISO). */
  approvalDeadline: string | null;
  onResumed?: (res: ApproveProgramResponse) => void;
  onCancelled?: (run: CancelledRun) => void;
}

type View =
  | { kind: 'paused' }
  | { kind: 'busy'; action: 'approve' | 'decline' }
  | { kind: 'resumed'; res: ApproveProgramResponse }
  | { kind: 'cancelled'; run: CancelledRun; packs: CreditPack[] };

/** A run paused for more Credits: approve to reserve them and resume, or decline to stop (Req 11.10). */
export default function PausedRunPanel({
  runId,
  additionalCredits,
  approvalDeadline,
  onResumed,
  onCancelled,
}: PausedRunPanelProps) {
  const [view, setView] = useState<View>({ kind: 'paused' });
  const [error, setError] = useState<string | null>(null);

  function cancelled(run: CancelledRun, packs: CreditPack[] = []) {
    setView({ kind: 'cancelled', run, packs });
    onCancelled?.(run);
  }

  async function approve() {
    setView({ kind: 'busy', action: 'approve' });
    setError(null);
    try {
      const res = await approveProgram(runId);
      setView({ kind: 'resumed', res });
      onResumed?.(res);
    } catch (err) {
      const e = programError(err);
      if (e.kind === 'insufficient_credits' && e.run) {
        cancelled(e.run, e.creditPacks);
        return;
      }
      setError(e.message || 'Could not approve the additional Credits.');
      setView({ kind: 'paused' });
    }
  }

  async function decline() {
    setView({ kind: 'busy', action: 'decline' });
    setError(null);
    try {
      cancelled(await declineProgram(runId));
    } catch (err) {
      setError(programError(err).message || 'Could not stop the run.');
      setView({ kind: 'paused' });
    }
  }

  if (view.kind === 'cancelled') {
    return (
      <div className="space-y-4">
        {view.run.reason === 'insufficient_credits' && (
          <div role="alert" className="rounded-xl border border-brand-gold/60 bg-brand-surface p-3 text-sm text-brand-ink">
            <p>Your balance did not cover the additional Credits, so the run was cancelled.</p>
            <CreditPackList packs={view.packs} />
          </div>
        )}
        <CancelledRunSummary run={view.run} />
      </div>
    );
  }

  if (view.kind === 'resumed') {
    return (
      <p role="status" className="card text-sm text-brand-ink">
        {credits(view.res.additional_credits)} approved. The run is resuming.
      </p>
    );
  }

  const busy = view.kind === 'busy';
  return (
    <section aria-labelledby={`paused-${runId}`} className="card space-y-4">
      <div>
        <p className="text-xs font-semibold uppercase tracking-[0.16em] text-slate-600">Paused</p>
        <h2 id={`paused-${runId}`} className="font-heading text-xl font-semibold">
          This run needs more Credits
        </h2>
      </div>
      <dl className="grid gap-3 sm:grid-cols-2">
        <div className="rounded-xl border border-brand-navy/10 bg-brand-surface p-3">
          <dt className="text-sm text-slate-600">Additional Credits needed</dt>
          <dd className="font-heading text-2xl font-semibold text-brand-ink" data-testid="additional-credits">
            {additionalCredits.toLocaleString()}
          </dd>
        </div>
        <div className="rounded-xl border border-brand-navy/10 bg-brand-surface p-3">
          <dt className="text-sm text-slate-600">Approve by</dt>
          <dd className="font-semibold text-brand-ink">
            {approvalDeadline ? (
              <time dateTime={approvalDeadline}>{formatDateTime(approvalDeadline)}</time>
            ) : (
              'No deadline set'
            )}
          </dd>
        </div>
      </dl>
      <p className="text-sm text-slate-600">
        If you do not approve by the deadline, the run is cancelled and you are charged only for the work already
        done.
      </p>
      {error && (
        <p role="alert" className="rounded-xl border border-red-700/30 bg-red-50 p-3 text-sm text-red-800">
          {error}
        </p>
      )}
      <div className="flex flex-wrap gap-3">
        <button type="button" className="btn-accent" onClick={approve} disabled={busy}>
          {busy && view.action === 'approve' ? 'Approving…' : `Approve ${credits(additionalCredits)}`}
        </button>
        <button type="button" className="btn-secondary" onClick={decline} disabled={busy}>
          {busy && view.action === 'decline' ? 'Stopping…' : 'Decline and stop'}
        </button>
      </div>
    </section>
  );
}
