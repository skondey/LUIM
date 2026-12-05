import { wsUrl } from '../api/origin';

/**
 * Pure state model for a course-generation run's live progress (Requirement 1.1).
 * RunPage feeds REST snapshots, WebSocket messages and connection changes through
 * `runReducer`; the transport helpers below only construct the validated endpoint
 * and first authentication frame.
 */

/** Resolve the run-event endpoint against the configured backend WebSocket origin. */
export function runEventsUrl(runId: string): string {
  return wsUrl(`/api/runs/${encodeURIComponent(runId)}/events`);
}

/** Serialize the in-memory access token as the first WebSocket frame. */
export function runEventsAuthMessage(accessToken: string): string {
  return JSON.stringify({ token: accessToken });
}

export const PHASES = ['understand', 'scope_check', 'spec', 'execute', 'verify', 'deliver'] as const;
export type Phase = (typeof PHASES)[number];

export const PHASE_LABELS: Record<Phase, string> = {
  understand: 'Understand',
  scope_check: 'Scope check',
  spec: 'Spec',
  execute: 'Execute',
  verify: 'Verify',
  deliver: 'Deliver',
};

export interface LogEntry {
  level: string;
  message: string;
  timestamp: string;
}

export interface RunSnapshot {
  id: string;
  program_name: string;
  mode: string;
  phase: string | null;
  status: string;
  error: string | null;
  awaiting_approval: boolean;
  cost_usd: number;
  completed_phases: string[];
  logs: LogEntry[];
}

/**
 * Run as carried by a WebSocket `status` message. The server's run summary may
 * omit `completed_phases` and never includes `logs`; the reducer keeps the
 * previous values for anything missing.
 */
export type RunStatusPayload = Omit<RunSnapshot, 'completed_phases' | 'logs'> &
  Partial<Pick<RunSnapshot, 'completed_phases' | 'logs'>>;

export type ServerMessage =
  | { type: 'status'; run: RunStatusPayload }
  | { type: 'log'; entry: LogEntry }
  | { type: 'end'; status: string; error?: string | null }
  | { type: 'error'; detail: string };

export type ConnectionState = 'idle' | 'connecting' | 'open' | 'reconnecting' | 'closed';

export interface RunState {
  run: RunSnapshot | null;
  logs: LogEntry[];
  connection: ConnectionState;
  /** True once the server reported a terminal state; stops reconnecting. */
  ended: boolean;
  error: string | null;
}

export type RunAction =
  | { type: 'snapshot'; run: RunSnapshot }
  | { type: 'message'; message: ServerMessage }
  | { type: 'connection'; state: ConnectionState }
  | { type: 'fail'; error: string };

/** Keep the in-memory log bounded so long runs do not grow without limit. */
export const MAX_LOGS = 1000;

/** Mirrors luim.models.run RunStatus / TERMINAL_STATUSES. */
export type RunStatus = 'queued' | 'running' | 'paused' | 'completed' | 'failed' | 'cancelled';
export const TERMINAL_STATUSES: ReadonlySet<string> = new Set<string>([
  'completed',
  'failed',
  'cancelled',
] satisfies RunStatus[]);

/** The API sends `cost_usd` as a decimal string (e.g. "1.2500"); turn it into a finite number. */
export function normaliseCost(value: unknown): number {
  if (value === null || value === undefined || value === '') return 0;
  const cost = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(cost) ? cost : 0;
}

export const initialRunState: RunState = {
  run: null,
  logs: [],
  connection: 'idle',
  ended: false,
  error: null,
};

function capLogs(logs: LogEntry[]): LogEntry[] {
  return logs.length > MAX_LOGS ? logs.slice(logs.length - MAX_LOGS) : logs;
}

function applySnapshot(state: RunState, incoming: RunStatusPayload): RunState {
  const ended = state.ended || TERMINAL_STATUSES.has(incoming.status);
  // Merge: fields the message lacks (WS status has no logs, maybe no completed_phases) keep their previous value.
  const run: RunSnapshot = {
    ...incoming,
    completed_phases: Array.isArray(incoming.completed_phases)
      ? incoming.completed_phases
      : (state.run?.completed_phases ?? []),
    logs: Array.isArray(incoming.logs) ? incoming.logs : (state.run?.logs ?? []),
  };
  // The snapshot's log list is authoritative when it is at least as long as ours
  // (e.g. after a reconnect we may have missed entries).
  const logs =
    Array.isArray(incoming.logs) && incoming.logs.length >= state.logs.length ? capLogs(incoming.logs) : state.logs;
  return { ...state, run, logs, ended, error: run.error ?? (ended ? state.error : null) };
}

export function runReducer(state: RunState, action: RunAction): RunState {
  switch (action.type) {
    case 'snapshot':
      return applySnapshot(state, action.run);
    case 'connection':
      // A finished run stays "closed" no matter what the socket does afterwards.
      if (state.ended && action.state !== 'closed') return state;
      return { ...state, connection: action.state };
    case 'fail':
      return { ...state, error: action.error };
    case 'message': {
      const msg = action.message;
      switch (msg.type) {
        case 'status':
          return applySnapshot(state, msg.run);
        case 'log':
          return { ...state, logs: capLogs([...state.logs, msg.entry]) };
        case 'end':
          return {
            ...state,
            ended: true,
            connection: 'closed',
            error: msg.error ?? null,
            run: state.run
              ? { ...state.run, status: msg.status, error: msg.error ?? null, awaiting_approval: false }
              : state.run,
          };
        case 'error':
          return { ...state, error: msg.detail };
        default:
          return state;
      }
    }
    default:
      return state;
  }
}

/** Parse a raw WebSocket frame; returns null for anything that is not a known message. */
export function parseServerMessage(raw: string): ServerMessage | null {
  let data: unknown;
  try {
    data = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!data || typeof data !== 'object' || !('type' in data)) return null;
  const type = (data as { type: unknown }).type;
  if (type === 'status') {
    const run = (data as { run?: unknown }).run;
    if (!run || typeof run !== 'object') return null;
    const raw = run as RunStatusPayload & { cost_usd: unknown };
    return { type: 'status', run: { ...raw, cost_usd: normaliseCost(raw.cost_usd) } };
  }
  if (type === 'log' || type === 'end' || type === 'error') {
    return data as ServerMessage;
  }
  return null;
}

export type PhaseStatus = 'done' | 'current' | 'pending' | 'failed';

export function phaseStatus(run: RunSnapshot | null, phase: Phase): PhaseStatus {
  if (!run) return 'pending';
  if (run.completed_phases?.includes(phase)) return 'done';
  if (run.phase === phase) {
    return run.status === 'failed' ? 'failed' : 'current';
  }
  return 'pending';
}

/** Exponential backoff with a cap: 1s, 2s, 4s ... up to maxMs. */
export function backoffDelay(attempt: number, baseMs = 1000, maxMs = 30000): number {
  const safe = Math.max(0, Math.floor(attempt));
  return Math.min(maxMs, baseMs * 2 ** Math.min(safe, 20));
}
