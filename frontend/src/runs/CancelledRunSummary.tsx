import { credits, type CancelledRun } from './programsApi';

const REASONS: Record<string, string> = {
  declined: 'You declined the additional Credits.',
  insufficient_credits: 'Your balance did not cover the additional Credits.',
  approval_window_expired: 'The additional Credits were not approved in time.',
};

/** The settlement of a cancelled Program_Builder run: Credits debited and released (Req 11.10, 11.11). */
export default function CancelledRunSummary({ run }: { run: CancelledRun }) {
  return (
    <section aria-labelledby={`cancelled-${run.run_id}`} className="card space-y-3">
      <h2 id={`cancelled-${run.run_id}`} className="font-heading text-xl font-semibold">
        Run cancelled
      </h2>
      <p className="text-sm text-slate-600">{REASONS[run.reason] ?? 'The run was stopped.'}</p>
      <dl className="grid gap-3 sm:grid-cols-2">
        <div className="rounded-xl border border-brand-navy/10 bg-brand-surface p-3">
          <dt className="text-sm text-slate-600">Credits debited</dt>
          <dd className="font-heading text-2xl font-semibold text-brand-ink" data-testid="debited-credits">
            {run.debited_credits.toLocaleString()}
          </dd>
        </div>
        <div className="rounded-xl border border-brand-navy/10 bg-brand-surface p-3">
          <dt className="text-sm text-slate-600">Credits released</dt>
          <dd className="font-heading text-2xl font-semibold text-brand-ink" data-testid="released-credits">
            {run.released_credits.toLocaleString()}
          </dd>
        </div>
      </dl>
      <p className="text-xs text-slate-600">
        You were charged {credits(run.debited_credits)} for the work already done; {credits(run.released_credits)}{' '}
        went back to your balance.
      </p>
    </section>
  );
}
