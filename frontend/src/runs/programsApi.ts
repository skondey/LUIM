/**
 * Program_Builder calls (ddi_ai/api/routers/programs.py).
 *
 * - `POST /api/programs/estimate` prices a request; nothing is reserved (Req 11.1).
 * - `POST /api/programs` starts it with `confirm_estimate_id` (Req 11.2, 11.3).
 * - `GET /api/programs/{id}` is the run with its billing (paused: additional Credits and deadline).
 * - `POST /api/programs/{id}/approve|decline` answers a paused run (Req 11.10).
 *
 * Error bodies are read with {@link programError}: 402 `insufficient_credits`
 * (shortfall, negative balance, Credit packs), 409 `cap_reached` (cap name and
 * reset), 409 `estimate_missing` / `estimate_stale`.
 */
import { ApiError, apiFetch } from '../api/client';
import type { GenerateCourseRequest } from '../api/courses';

/** The "New program" form for Learners: always `auto` mode and the stock voice. */
export type ProgramRequest = Omit<GenerateCourseRequest, 'mode' | 'voice_profile_id'> & { mode?: 'auto' };

export interface CreditPack {
  id: string;
  name: string;
  credits: number;
  price: string;
  currency: string;
}

export interface ProgramEstimate {
  estimate_id: string;
  /** Decimal string. */
  usd: string;
  credits: number;
  balance: number;
  sufficient: boolean;
  shortfall: number;
  credit_packs: CreditPack[];
  expires_at: string;
}

export interface StartProgramResponse {
  run_id: string;
  status: string;
  mode: 'auto';
  estimate: { usd: string; credits: number };
  reserved_credits: number;
  status_url: string;
  events_url: string;
}

export interface Settlement {
  outcome: string;
  debited_credits: number;
  released_credits: number;
  actual_usd: string;
}

export interface ProgramBilling {
  state: string;
  estimate_usd: string;
  actual_usd: string;
  reserved_credits: number;
  /** Set while paused. */
  additional_credits: number | null;
  /** ISO timestamp, set while paused. */
  approval_deadline: string | null;
  settlement: Settlement | null;
}

export interface ProgramStatus {
  run: { id?: string; status?: string; phase?: string; [key: string]: unknown };
  billing: ProgramBilling;
}

export interface ApproveProgramResponse {
  run_id: string;
  status: string;
  additional_credits: number;
  reserved_credits: number;
  events_url: string;
}

/** A cancelled and settled run (decline, or approve without enough Credits). */
export interface CancelledRun extends Settlement {
  run_id: string;
  status: 'cancelled';
  /** `declined`, `insufficient_credits` or `approval_window_expired`. */
  reason: string;
}

const base = '/api/programs';
const runPath = (runId: string) => `${base}/${encodeURIComponent(runId)}`;

export function estimateProgram(body: ProgramRequest, signal?: AbortSignal): Promise<ProgramEstimate> {
  return apiFetch<ProgramEstimate>(`${base}/estimate`, { method: 'POST', body: JSON.stringify(body), signal });
}

export function startProgram(body: ProgramRequest, confirmEstimateId: string): Promise<StartProgramResponse> {
  return apiFetch<StartProgramResponse>(base, {
    method: 'POST',
    body: JSON.stringify({ ...body, confirm_estimate_id: confirmEstimateId }),
  });
}

export function getProgram(runId: string, signal?: AbortSignal): Promise<ProgramStatus> {
  return apiFetch<ProgramStatus>(runPath(runId), { signal });
}

export function approveProgram(runId: string): Promise<ApproveProgramResponse> {
  return apiFetch<ApproveProgramResponse>(`${runPath(runId)}/approve`, { method: 'POST' });
}

export function declineProgram(runId: string): Promise<CancelledRun> {
  return apiFetch<CancelledRun>(`${runPath(runId)}/decline`, { method: 'POST' });
}

// ------------------------------------------------------------ errors

export type ProgramError =
  | {
      kind: 'insufficient_credits';
      message: string;
      balance: number;
      required: number;
      shortfall: number;
      negativeBalance: boolean;
      creditPacks: CreditPack[];
      /** Present when an approval failed and the run was cancelled. */
      run?: CancelledRun;
    }
  | { kind: 'cap_reached'; message: string; cap: string; resetsAt: string }
  | { kind: 'estimate_missing' | 'estimate_stale'; message: string }
  | { kind: 'other'; message: string; status: number };

const num = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? v : 0);
const text = (v: unknown): string => (typeof v === 'string' ? v : '');

function packs(value: unknown): CreditPack[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter((p): p is Record<string, unknown> => !!p && typeof p === 'object')
    .map((p) => ({
      id: text(p.id),
      name: text(p.name),
      credits: num(p.credits),
      price: text(p.price),
      currency: text(p.currency),
    }))
    .filter((p) => p.id);
}

function cancelledRun(value: unknown): CancelledRun | undefined {
  if (!value || typeof value !== 'object') return undefined;
  const r = value as Record<string, unknown>;
  if (r.status !== 'cancelled' || typeof r.run_id !== 'string') return undefined;
  return {
    run_id: r.run_id,
    status: 'cancelled',
    reason: text(r.reason),
    outcome: text(r.outcome),
    debited_credits: num(r.debited_credits),
    released_credits: num(r.released_credits),
    actual_usd: text(r.actual_usd),
  };
}

/** Classify a failed Program_Builder call. */
export function programError(err: unknown): ProgramError {
  if (!(err instanceof ApiError)) {
    return { kind: 'other', message: err instanceof Error ? err.message : 'Something went wrong.', status: 0 };
  }
  const body = (err.detail && typeof err.detail === 'object' ? err.detail : {}) as Record<string, unknown>;
  switch (err.code) {
    case 'insufficient_credits':
      return {
        kind: 'insufficient_credits',
        message: err.message,
        balance: num(body.balance),
        required: num(body.required),
        shortfall: num(body.shortfall),
        negativeBalance: body.negative_balance === true,
        creditPacks: packs(body.credit_packs),
        run: cancelledRun(body.run),
      };
    case 'cap_reached':
      return { kind: 'cap_reached', message: err.message, cap: text(body.cap), resetsAt: text(body.resets_at) };
    case 'estimate_missing':
    case 'estimate_stale':
      return { kind: err.code, message: err.message };
    default:
      return { kind: 'other', message: err.message, status: err.status };
  }
}

// ------------------------------------------------------------ formatting

/** A date in UTC (caps reset at UTC boundaries). Falls back to the raw value. */
export function formatUtcDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${new Intl.DateTimeFormat(undefined, { dateStyle: 'long', timeZone: 'UTC' }).format(d)} (UTC)`;
}

/** A local date and time, e.g. for the approval deadline. */
export function formatDateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(d);
}

export const credits = (n: number): string => `${n.toLocaleString()} Credit${Math.abs(n) === 1 ? '' : 's'}`;
