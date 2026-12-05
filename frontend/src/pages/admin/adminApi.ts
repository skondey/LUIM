import { ApiError, apiFetch, getAccessToken } from '../../api/client';
import { apiUrl } from '../../api/origin';

/**
 * Typed calls to the Admin_Console API (luim/api/routers/admin.py, prefix `/api/admin`).
 * Every mutating call carries a `reason` (10-500 characters, no email address); the
 * server checks it, audits the action and reports invalid fields as 422
 * `validation_failed` with `fields: [{name, rule}]` (Req 13.1, 13.3, 13.5, 13.7).
 */

const BASE = '/api/admin';

export type AdminRole = 'student' | 'lecturer' | 'admin';
export type AdminCreateRole = 'regular' | 'admin';
export const ROLE_LABELS: Readonly<Record<AdminRole, string>> = { student: 'Learner', lecturer: 'Author', admin: 'Admin' };

export type ScopeKind = 'course' | 'all_catalogue' | 'program_builder';
export const SCOPE_LABELS: Readonly<Record<ScopeKind, string>> = {
  course: 'One course',
  all_catalogue: 'All catalogue courses',
  program_builder: 'Program_Builder',
};

export const REASON_MIN = 10;
export const REASON_MAX = 500;
export const CREDIT_ADJUST_MIN = -100000;
export const CREDIT_ADJUST_MAX = 100000;

export interface AdminUser {
  id: string;
  masked_email: string | null;
  role: string | null;
  is_active: boolean;
  email_verified: boolean;
  deletion_state: string | null;
}

export interface AdminEntitlement {
  id: string;
  user_id: string;
  scope: { kind: ScopeKind; ref: string | null };
  source: string;
  status: string;
  valid_from: string | null;
  valid_until: string | null;
}

export interface RoleChangeResult {
  status: string;
  previous_role: string | null;
}

export interface DeactivateResult {
  status: string;
  previous: unknown;
}

export interface CreditAdjustResult {
  user_id: string;
  amount: number;
  ledger_entry_id: string | number | null;
  balance_before: number;
  balance: number;
}

export interface EntitlementGrant {
  userId: string;
  kind: ScopeKind;
  /** Course slug; only for `course`. */
  courseRef?: string;
  /** ISO 8601 with offset. */
  validUntil?: string;
  reason: string;
}

const user = (id: string) => `${BASE}/users/${encodeURIComponent(id)}`;

function post<T>(path: string, body: unknown, method = 'POST'): Promise<T> {
  return apiFetch<T>(path, { method, body: JSON.stringify(body) });
}

/** Exact, case-insensitive address match: 0 or 1 users, address masked. */
export async function searchUsers(email: string): Promise<AdminUser[]> {
  const body = await apiFetch<{ users: AdminUser[] }>(`${BASE}/users?email=${encodeURIComponent(email)}`);
  return body.users;
}

/** Create a user from the Admin_Console; the new account must still complete normal verification. */
export function createUser(
  email: string,
  password: string,
  role: AdminCreateRole,
  reason: string,
): Promise<AdminUser> {
  return apiFetch<AdminUser>(`${BASE}/users`, {
    method: 'POST',
    body: JSON.stringify({ email, password, role, reason }),
  });
}

export function getUser(id: string): Promise<AdminUser> {
  return apiFetch<AdminUser>(user(id));
}

/** The full address; the server audits the reveal before answering. */
export async function revealEmail(id: string): Promise<string> {
  const body = await post<{ id: string; email: string }>(`${user(id)}/reveal-email`, {});
  return body.email;
}

export function changeRole(id: string, role: AdminRole, reason: string): Promise<RoleChangeResult> {
  return post(`${user(id)}/role`, { role, reason }, 'PUT');
}

/** 409 `self_deactivation` or `last_admin` when refused. */
export function deactivateUser(id: string, reason: string): Promise<DeactivateResult> {
  return post(`${user(id)}/deactivate`, { reason });
}

export function grantEntitlement(grant: EntitlementGrant): Promise<AdminEntitlement> {
  const body: Record<string, unknown> = {
    user_id: grant.userId,
    scope: { kind: grant.kind, ref: grant.kind === 'course' ? (grant.courseRef ?? '') : null },
    reason: grant.reason,
  };
  if (grant.validUntil) body.valid_until = grant.validUntil;
  return post(`${BASE}/entitlements`, body);
}

export function revokeEntitlement(entitlementId: string, userId: string, reason: string): Promise<AdminEntitlement> {
  return post(`${BASE}/entitlements/${encodeURIComponent(entitlementId)}/revoke`, { user_id: userId, reason });
}

export function adjustCredits(userId: string, amount: number, reason: string): Promise<CreditAdjustResult> {
  return post(`${BASE}/credits/adjust`, { user_id: userId, amount, reason });
}

// ------------------------------------------------------------ errors

const RULE_MESSAGES: Readonly<Record<string, string>> = {
  reason_invalid: `Give a reason of ${REASON_MIN} to ${REASON_MAX} characters.`,
  reason_contains_email: 'The reason must not contain an email address.',
  amount_invalid: 'Enter a whole number from -100,000 to +100,000, other than 0.',
  scope_invalid: 'Choose one course (with its slug), all catalogue courses or Program_Builder.',
  window_invalid: 'The end must be a valid time later than now.',
  invalid_role: 'Choose Regular user or Admin.',
  email_invalid: 'Enter a valid email address.',
  password_breached: 'Choose a different password.',
  email_exists: 'An account with this email address already exists.',
  not_found: 'Not found.',
};

/** `{fieldName: message}` from a 422 `fields` list; the first rule per field wins. */
export function adminFieldErrors(err: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (err instanceof ApiError && err.fields) {
    for (const f of err.fields) out[f.name] ??= RULE_MESSAGES[f.rule] ?? 'Check this value.';
  }
  return out;
}

const CODE_MESSAGES: Readonly<Record<string, string>> = {
  self_deactivation: 'You cannot deactivate your own account.',
  last_admin: 'This is the last active Admin. Make another user an Admin first.',
  forbidden: 'You do not have permission to do this.',
  not_found: 'This user or item no longer exists.',
  not_recorded: 'The action could not be recorded in the audit log, so it was not done. Try again shortly.',
  validation_failed: 'Fix the highlighted fields and try again.',
};

/** One-line message for a failed Admin_Console request. */
export function adminErrorMessage(err: unknown, fallback = 'Something went wrong. Try again.'): string {
  if (err instanceof ApiError) {
    if (err.status === 429) return 'Too many requests. Try again shortly.';
    return CODE_MESSAGES[err.code] ?? (err.message || fallback);
  }
  return fallback;
}

/** Client-side check matching the server's reason rule; null when acceptable. */
export function reasonProblem(reason: string): string | null {
  const n = reason.trim().length;
  return n < REASON_MIN || n > REASON_MAX ? RULE_MESSAGES.reason_invalid : null;
}

/** Parses a Credit amount: a non-zero integer within the adjust range, else null. */
export function parseCreditAmount(text: string): number | null {
  const t = text.trim();
  if (!/^[+-]?\d{1,6}$/.test(t)) return null;
  const n = Number(t);
  return n !== 0 && n >= CREDIT_ADJUST_MIN && n <= CREDIT_ADJUST_MAX ? n : null;
}

export const AMOUNT_MESSAGE = RULE_MESSAGES.amount_invalid;

// ============================================================ billing, alerts, security, audit, costs, caps

export interface BillingReviewItem {
  event_id: string;
  event_type: string;
  unmatched_ref: string | null;
  created_at: string | null;
  resolved_at: string | null;
}

export interface AdminAlert {
  id: string;
  kind: string;
  payload: unknown;
  created_at: string | null;
  email_attempts: number;
  email_sent_at: string | null;
  acknowledged_at: string | null;
  acknowledged_by: string | null;
}

export interface RevokeAllResult {
  sessions_revoked: number;
  recorded: boolean;
}

export interface RotateKeyResult {
  rotated: boolean;
  kid: string;
  recorded: boolean;
}

export interface AuditEntry {
  seq: number;
  ts: string;
  actor_id: string | null;
  target_id: string | null;
  action: string;
  outcome: string;
  source_ip: string | null;
  details: unknown;
  prev_hash: string;
  hash: string;
}

export interface AuditListPage {
  entries: AuditEntry[];
  next_before_seq: number | null;
}

export interface AuditFilters {
  action?: string;
  actorId?: string;
  targetId?: string;
  beforeSeq?: number;
  limit?: number;
}

export interface AuditVerifyResult {
  ok: boolean;
  verified: number;
  failed_seq: number | null;
  reason: string | null;
}

export interface CostReportLine {
  source: string;
  runs: number | null;
  llm_usd: string;
  voice_usd: string;
  total_usd: string;
}

export interface CostReconciliationRun {
  run_id: string;
  billing_state: string | null;
  cost_usd: string;
  expected_credits: number;
  debited_credits: number;
  difference: number;
  mismatch: boolean;
}

export interface CostReport {
  version?: number;
  month: string;
  generated_at?: string;
  currency?: string;
  usd_per_credit?: string;
  lines: CostReportLine[];
  totals: { llm_usd: string; voice_usd: string; total_usd: string };
  metered_generation_usd?: string;
  reconciliation: { checked: number; mismatches: number; runs: CostReconciliationRun[] };
}

export interface CapChange {
  id: string;
  cap_name: string;
  cap_scope: string;
  kind: string;
  previous_usd: string | null;
  new_usd: string;
  reason: string;
  changed_at: string | null;
  actor_id: string;
}

/** Cap kinds accepted by `PUT /caps/{name}` (luim/billing/caps.py `CAP_KINDS`), with their config keys. */
export const CAPS: ReadonlyArray<{ kind: string; name: string; label: string }> = [
  { kind: 'gen_user', name: 'billing.monthly_caps_usd.per_user', label: 'Generation, per user per month' },
  { kind: 'gen_platform', name: 'billing.monthly_caps_usd.platform', label: 'Generation, platform per month' },
  { kind: 'asst_user', name: 'assistant.caps_usd.user_day', label: 'Assistant, per user per day' },
  { kind: 'asst_ip', name: 'assistant.caps_usd.anon_ip_day', label: 'Assistant, per anonymous IP per day' },
  { kind: 'asst_platform', name: 'assistant.caps_usd.platform_month', label: 'Assistant, platform per month' },
];

export const CAP_VALUE_MAX = 100000;

/** Typed confirmations for the emergency actions (checked client-side before the call). */
export const REVOKE_ALL_CONFIRM = 'REVOKE ALL SESSIONS';
export const ROTATE_KEY_CONFIRM = 'ROTATE KEY';

export async function listBillingReview(includeResolved = false, limit = 100): Promise<BillingReviewItem[]> {
  const body = await apiFetch<{ items: BillingReviewItem[] }>(
    `${BASE}/billing-review?include_resolved=${includeResolved}&limit=${limit}`,
  );
  return body.items ?? [];
}

export async function listAlerts(includeAcknowledged = false, limit = 100): Promise<AdminAlert[]> {
  const body = await apiFetch<{ alerts: AdminAlert[] }>(
    `${BASE}/alerts?include_acknowledged=${includeAcknowledged}&limit=${limit}`,
  );
  return body.alerts ?? [];
}

export function acknowledgeAlert(id: string): Promise<AdminAlert> {
  return post(`${BASE}/alerts/${encodeURIComponent(id)}/acknowledge`, {});
}

/** Needs a re-authentication (password + MFA) within 5 minutes; else 403 `reauth_required`. Signs the caller out too. */
export function revokeAllSessions(): Promise<RevokeAllResult> {
  return post(`${BASE}/security/revoke-all-sessions`, { confirm: true });
}

/** Needs a re-authentication (password + MFA) within 5 minutes; else 403 `reauth_required`. */
export function rotateJwtKey(): Promise<RotateKeyResult> {
  return post(`${BASE}/security/rotate-jwt-key`, { confirm: true });
}

export async function listAudit(filters: AuditFilters = {}): Promise<AuditListPage> {
  const q = new URLSearchParams();
  q.set('limit', String(filters.limit ?? 100));
  if (filters.beforeSeq !== undefined) q.set('before_seq', String(filters.beforeSeq));
  if (filters.action) q.set('action', filters.action);
  if (filters.actorId) q.set('actor_id', filters.actorId);
  if (filters.targetId) q.set('target_id', filters.targetId);
  const body = await apiFetch<AuditListPage>(`${BASE}/audit?${q.toString()}`);
  return { entries: body.entries ?? [], next_before_seq: body.next_before_seq ?? null };
}

export function verifyAudit(): Promise<AuditVerifyResult> {
  return post(`${BASE}/audit/verify`, {});
}

/** Audit filter values the server accepts (ids and action names, never an address). */
export const AUDIT_FILTER_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$/;

export async function listCostReportMonths(): Promise<{ months: string[]; available: boolean }> {
  const body = await apiFetch<{ months: string[]; available: boolean }>(`${BASE}/cost-reports`);
  return { months: body.months ?? [], available: Boolean(body.available) };
}

export async function getCostReport(month: string): Promise<CostReport> {
  const body = await apiFetch<{ month: string; report: CostReport }>(`${BASE}/cost-reports/${encodeURIComponent(month)}`);
  return body.report;
}

/** `GET /cost-reports/{month}/download`: fetches the CSV with the bearer token and saves it. */
export async function downloadCostReport(month: string): Promise<void> {
  const headers = new Headers({ Accept: 'text/csv' });
  const token = getAccessToken();
  if (token) headers.set('Authorization', `Bearer ${token}`);
  let response: Response;
  try {
    response = await fetch(apiUrl(`${BASE}/cost-reports/${encodeURIComponent(month)}/download`), {
      method: 'GET',
      headers,
      credentials: 'include',
    });
  } catch {
    throw new ApiError(0, 'Could not reach the server. Check that the backend is running.');
  }
  if (!response.ok) {
    let body: unknown = null;
    try {
      const text = await response.text();
      body = text ? JSON.parse(text) : null;
    } catch {
      body = null;
    }
    throw new ApiError(response.status, `Download failed with status ${response.status}`, body, response.headers.get('Retry-After'));
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  try {
    const link = document.createElement('a');
    link.href = url;
    link.download = `cost-report-${month}.csv`;
    link.rel = 'noopener';
    link.style.display = 'none';
    document.body.appendChild(link);
    link.click();
    link.remove();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}

/** `PUT /caps/{name}`: value in USD as typed (e.g. "25.00"; 0 disables the cap). */
export function updateCap(name: string, value: string, reason: string): Promise<CapChange> {
  return post(`${BASE}/caps/${encodeURIComponent(name)}`, { value, reason }, 'PUT');
}

const EXTRA_RULE_MESSAGES: Readonly<Record<string, string>> = {
  cap_value_invalid: `Enter an amount in USD from 0.00 to ${CAP_VALUE_MAX.toLocaleString('en-US')} with at most 2 decimal places.`,
  cap_invalid: 'Unknown cap.',
};

/** Like `adminFieldErrors`, also knowing the cap rules. */
export function capFieldErrors(err: unknown): Record<string, string> {
  const out = adminFieldErrors(err);
  if (err instanceof ApiError && err.fields) {
    for (const f of err.fields) if (EXTRA_RULE_MESSAGES[f.rule]) out[f.name] = EXTRA_RULE_MESSAGES[f.rule];
  }
  return out;
}

/** True for the 403 `reauth_required` answer of the emergency actions. */
export function isAdminReauthRequired(err: unknown): boolean {
  return err instanceof ApiError && err.status === 403 && err.code === 'reauth_required';
}
