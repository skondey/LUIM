import { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ApiError, getAccessToken } from '../api/client';
import { approveRun, getRun, runEventsUrl } from '../api/courses';
import PausedRunPanel from '../runs/PausedRunPanel';
import { getProgram, type ProgramBilling } from '../runs/programsApi';
import {
  PHASES,
  PHASE_LABELS,
  backoffDelay,
  initialRunState,
  parseServerMessage,
  phaseStatus,
  runEventsAuthMessage,
  runReducer,
  type PhaseStatus,
} from '../runs/runEvents';

const STATUS_STYLES: Record<PhaseStatus, string> = {
  done: 'border-field-border bg-chrome text-white',
  current: 'border-accent bg-accent text-on-accent',
  pending: 'border-slate-300 bg-white text-slate-500',
  failed: 'border-red-700 bg-red-700 text-white',
};

const STATUS_TEXT: Record<PhaseStatus, string> = {
  done: 'completed',
  current: 'in progress',
  pending: 'not started',
  failed: 'failed',
};

const CONNECTION_TEXT = {
  idle: 'Not connected',
  connecting: 'Connecting…',
  open: 'Live',
  reconnecting: 'Reconnecting…',
  closed: 'Stream closed',
} as const;

function formatCost(usd: number | undefined): string {
  return new Intl.NumberFormat(undefined, { style: 'currency', currency: 'USD', minimumFractionDigits: 2 }).format(
    usd ?? 0,
  );
}

function formatTime(ts: string): string {
  const d = new Date(ts);
  return Number.isNaN(d.getTime()) ? ts : d.toLocaleTimeString();
}

export default function RunPage() {
  const { id = '' } = useParams<{ id: string }>();
  const [state, dispatch] = useReducer(runReducer, initialRunState);
  const [approving, setApproving] = useState(false);
  const [approveError, setApproveError] = useState<string | null>(null);
  const endedRef = useRef(false);
  endedRef.current = state.ended;

  const loadSnapshot = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const run = await getRun(id, signal);
        dispatch({ type: 'snapshot', run });
      } catch (err) {
        if (signal?.aborted) return;
        dispatch({ type: 'fail', error: err instanceof Error ? err.message : 'Could not load the run.' });
      }
    },
    [id],
  );

  // REST snapshot + WebSocket stream with exponential-backoff reconnects.
  useEffect(() => {
    if (!id) return;
    const ctrl = new AbortController();
    let socket: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let attempt = 0;
    let disposed = false;

    const connect = () => {
      if (disposed || endedRef.current) return;
      const token = getAccessToken();
      if (!token) {
        dispatch({ type: 'fail', error: 'Your session expired. Sign in again to follow this run.' });
        return;
      }
      dispatch({ type: 'connection', state: attempt === 0 ? 'connecting' : 'reconnecting' });
      socket = new WebSocket(runEventsUrl(id));
      socket.onopen = () => {
        // The backend waits for this first frame within its existing auth timeout.
        socket?.send(runEventsAuthMessage(token));
        attempt = 0;
        dispatch({ type: 'connection', state: 'open' });
      };
      socket.onmessage = (ev) => {
        const msg = typeof ev.data === 'string' ? parseServerMessage(ev.data) : null;
        if (!msg) return;
        if (msg.type === 'end') endedRef.current = true;
        dispatch({ type: 'message', message: msg });
      };
      socket.onclose = () => {
        socket = null;
        if (disposed || endedRef.current) {
          dispatch({ type: 'connection', state: 'closed' });
          return;
        }
        dispatch({ type: 'connection', state: 'reconnecting' });
        const delay = backoffDelay(attempt);
        attempt += 1;
        // Re-sync via REST first: it catches missed events and refreshes an expired token.
        timer = setTimeout(() => {
          void loadSnapshot(ctrl.signal).finally(connect);
        }, delay);
      };
    };

    void loadSnapshot(ctrl.signal).finally(connect);

    return () => {
      disposed = true;
      ctrl.abort();
      if (timer) clearTimeout(timer);
      socket?.close();
    };
  }, [id, loadSnapshot]);

  async function onApprove() {
    setApproving(true);
    setApproveError(null);
    try {
      await approveRun(id);
      await loadSnapshot();
    } catch (err) {
      setApproveError(err instanceof Error ? err.message : 'Approval failed.');
    } finally {
      setApproving(false);
    }
  }

  const { run, logs, connection, error } = state;
  const runStatus = run?.status;

  // A paused Program_Builder run waits for approval of more Credits (Req 11.10).
  // 404 means this is not a Program_Builder run, so there is nothing to show.
  const [pausedBilling, setPausedBilling] = useState<ProgramBilling | null>(null);
  useEffect(() => {
    if (!id || runStatus !== 'paused') {
      setPausedBilling(null);
      return;
    }
    const ctrl = new AbortController();
    getProgram(id, ctrl.signal)
      .then((program) => setPausedBilling(program.billing?.state === 'paused' ? program.billing : null))
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setPausedBilling(null);
        // Anything other than 404 is a real failure worth surfacing.
        if (!(err instanceof ApiError && err.status === 404)) {
          dispatch({ type: 'fail', error: err instanceof Error ? err.message : 'Could not load the paused run.' });
        }
      });
    return () => ctrl.abort();
  }, [id, runStatus]);

  const onPauseAnswered = () => {
    setPausedBilling(null);
    void loadSnapshot();
  };

  return (
    <section aria-labelledby="run-heading" className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 id="run-heading" className="font-heading text-3xl font-semibold text-fg">
            {run?.program_name ?? 'Course run'}
          </h1>
          <p className="text-sm text-slate-600">
            Run <code>{id}</code>
            {run?.mode && <> · {run.mode} mode</>}
          </p>
        </div>
        <Link to="/courses/new" className="text-sm font-medium text-fg underline hover:no-underline">
          Start another course
        </Link>
      </div>

      <dl className="grid gap-4 rounded-lg bg-white p-4 shadow sm:grid-cols-3">
        <div>
          <dt className="text-xs uppercase tracking-wide text-slate-500">Status</dt>
          <dd className="font-medium text-fg" role="status">
            {run?.status ?? 'Loading…'}
          </dd>
        </div>
        <div>
          <dt className="text-xs uppercase tracking-wide text-slate-500">Cost so far</dt>
          <dd className="font-medium text-fg">{formatCost(run?.cost_usd)}</dd>
        </div>
        <div>
          <dt className="text-xs uppercase tracking-wide text-slate-500">Live updates</dt>
          <dd className="font-medium text-fg">{CONNECTION_TEXT[connection]}</dd>
        </div>
      </dl>

      <nav aria-label="Run phases">
        <ol className="flex flex-wrap gap-2">
          {PHASES.map((phase, i) => {
            const s = phaseStatus(run, phase);
            return (
              <li
                key={phase}
                aria-current={s === 'current' ? 'step' : undefined}
                className="flex items-center gap-2 rounded-full border border-slate-200 bg-white py-1 pl-1 pr-3 text-sm"
              >
                <span
                  aria-hidden="true"
                  className={`flex h-6 w-6 items-center justify-center rounded-full border text-xs font-semibold ${STATUS_STYLES[s]}`}
                >
                  {s === 'done' ? '✓' : i + 1}
                </span>
                <span className="text-fg">{PHASE_LABELS[phase]}</span>
                <span className="sr-only">({STATUS_TEXT[s]})</span>
              </li>
            );
          })}
        </ol>
      </nav>

      {error && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-800">
          {error}
        </p>
      )}

      {pausedBilling && (
        <PausedRunPanel
          runId={id}
          additionalCredits={pausedBilling.additional_credits ?? 0}
          approvalDeadline={pausedBilling.approval_deadline}
          onResumed={onPauseAnswered}
          onCancelled={onPauseAnswered}
        />
      )}

      {run?.awaiting_approval && !state.ended && (
        <div className="flex flex-wrap items-center gap-4 rounded-lg border border-accent bg-accent/10 p-4">
          <p className="flex-1 text-fg">The plan is ready. Review it, then approve to continue.</p>
          <button
            type="button"
            onClick={onApprove}
            disabled={approving}
            className="rounded bg-accent px-4 py-2 font-medium text-on-accent hover:bg-accent/90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus disabled:opacity-60"
          >
            {approving ? 'Approving…' : 'Approve and continue'}
          </button>
          {approveError && (
            <p role="alert" className="w-full text-sm text-red-700">
              {approveError}
            </p>
          )}
        </div>
      )}

      <div>
        <h2 className="mb-2 font-heading text-xl font-semibold text-fg">Activity</h2>
        <div
          role="log"
          aria-live="polite"
          aria-label="Run activity log"
          tabIndex={0}
          className="max-h-96 overflow-y-auto rounded-lg bg-chrome p-4 font-mono text-sm text-white/90 focus:outline-none focus-visible:ring-2 focus-visible:ring-focus"
        >
          {logs.length === 0 ? (
            <p className="text-white/60">Waiting for activity…</p>
          ) : (
            <ul className="space-y-1">
              {logs.map((entry, i) => (
                <li key={`${entry.timestamp}-${i}`}>
                  <span className="text-white/50">{formatTime(entry.timestamp)}</span>{' '}
                  <span className={entry.level === 'error' ? 'text-red-300' : entry.level === 'warning' ? 'text-accent' : ''}>
                    [{entry.level}]
                  </span>{' '}
                  {entry.message}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}
