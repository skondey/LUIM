import { ApiError, apiFetch } from '../../api/client';

/**
 * Typed calls for the billing and catalogue pages.
 * Backend: ddi_ai/api/routers/billing.py and ddi_ai/api/routers/catalogue.py.
 *
 * Prices are display text: `price` is the configured price string and `currency` the
 * ISO 4217 code, both exactly as the server sent them (Req 8.2, 10.2). Never parse,
 * round or recompute them.
 */

export const PLANS_PATH = '/api/billing/plans';
export const CHECKOUT_PATH = '/api/billing/checkout';
export const PURCHASES_PATH = '/api/billing/purchases';
export const PORTAL_PATH = '/api/billing/portal';
export const CATALOGUE_PATH = '/api/catalogue';
export const MY_COURSES_PATH = '/api/me/courses';

export type PlanType = 'course' | 'subscription' | 'credit_pack';

/** One valid Plan (`plan_view` in billing.py). */
export interface Plan {
  id: string;
  type: PlanType;
  name: string;
  /** Price text exactly as configured, e.g. "19.00". */
  price: string;
  currency: string;
  /** Subscriptions only. */
  period_months: number | null;
  /** Credit packs (required) and subscriptions (optional). */
  credits: number | null;
  /** Per-course Plans only. */
  course_slug: string | null;
}

export interface PlansResponse {
  plans: Plan[];
  /** Server's "no plans" message when `plans` is empty, else null. */
  message: string | null;
}

export interface Thumbnail {
  /** Course-relative storage path (served only through signed media URLs). */
  path: string;
  alt_text: string;
}

/** Fields shared by catalogue items and my-courses items (`_course_facts` in ddi_ai/billing/catalogue.py). */
export interface CourseFacts {
  slug: string;
  title: string;
  /** At most 300 characters. */
  summary: string;
  level: string | null;
  lesson_count: number;
  duration_minutes: number;
  thumbnail: Thumbnail | null;
}

/** One listed Catalogue course (`public_summary`, Req 10.2). */
export interface CatalogueCourse extends CourseFacts {
  plan_id: string;
  price: string;
  currency: string;
}

export interface CatalogueResponse {
  courses: CatalogueCourse[];
}

export interface MyCourse extends CourseFacts {
  kind: 'catalogue' | 'custom';
}

export interface MyCoursePreview {
  slug: string;
  title: string;
  lesson_ids: string[];
  /** Preview_Lesson ids with their plain-text titles, in `lesson_ids` order (Req 13.6). */
  lessons?: { id: string; title: string }[];
}

export interface MyCoursesResponse {
  courses: MyCourse[];
  previews: MyCoursePreview[];
}

export interface CheckoutStarted {
  purchase_id: string;
  /** Hosted Checkout page; open with `window.location.assign`. */
  url: string;
}

export type PurchaseStatus = 'pending' | 'paid' | 'failed' | 'expired' | 'cancelled' | 'refunded' | 'disputed';

export interface Purchase {
  id: string;
  plan_id: string;
  plan_type: PlanType;
  status: PurchaseStatus;
  /** True only after a verified webhook marked the purchase paid (Req 8.6). */
  confirmed: boolean;
}

export interface PortalSession {
  url: string;
}

/** Error codes the checkout route answers with (ddi_ai/billing/checkout.py). */
export const CHECKOUT_ERRORS = {
  signInRequired: 'sign_in_required',
  planNotFound: 'plan_not_found',
  emailUnverified: 'email_unverified',
  alreadyOwned: 'already_owned',
  unavailable: 'checkout_unavailable',
} as const;

/** 409 from `POST /api/billing/portal` when the account has no billing history (Req 9.8). */
export const NO_BILLING_ACCOUNT = 'no_billing_account';

// ------------------------------------------------------------ helpers

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function listField<T>(body: unknown, key: string): T[] {
  const value = isRecord(body) ? body[key] : undefined;
  return Array.isArray(value) ? (value as T[]) : [];
}

function isLocalHost(hostname: string): boolean {
  return hostname === 'localhost' || hostname === '127.0.0.1' || hostname === '[::1]';
}

/**
 * True for a URL the browser may be sent to for hosted checkout or the portal:
 * absolute `https:` (plain `http:` only for a local dev stub). Rejects `javascript:`,
 * `data:` and relative values.
 */
export function isHostedPageUrl(value: unknown): value is string {
  if (typeof value !== 'string' || !value) return false;
  try {
    const url = new URL(value);
    return url.protocol === 'https:' || (url.protocol === 'http:' && isLocalHost(url.hostname));
  } catch {
    return false;
  }
}

function hostedUrlFrom(body: unknown, code: string, message: string): string {
  const url = isRecord(body) ? body.url : undefined;
  if (!isHostedPageUrl(url)) throw new ApiError(502, message, { error: code, message });
  return url;
}

// ------------------------------------------------------------ calls

/** `GET /api/billing/plans`: valid Plans only, public fields (Req 8.1, 8.2). */
export async function getPlans(): Promise<PlansResponse> {
  const body = await apiFetch<unknown>(PLANS_PATH);
  const message = isRecord(body) ? body.message : null;
  return {
    plans: listField<Plan>(body, 'plans'),
    message: typeof message === 'string' ? message : null,
  };
}

/** `GET /api/catalogue`: listed courses with the Req 10.2 fields. */
export async function getCatalogue(): Promise<CatalogueCourse[]> {
  return listField<CatalogueCourse>(await apiFetch<unknown>(CATALOGUE_PATH), 'courses');
}

/** `GET /api/me/courses`: the caller's courses and the Preview_Lessons of listed courses (Req 10.3-10.6). */
export async function getMyCourses(): Promise<MyCoursesResponse> {
  const body = await apiFetch<unknown>(MY_COURSES_PATH);
  return {
    courses: listField<MyCourse>(body, 'courses'),
    previews: listField<MyCoursePreview>(body, 'previews'),
  };
}

/**
 * `POST /api/billing/checkout {plan_id}` (Req 8.3, 8.8-8.10).
 *
 * `apiFetch` sends `Accept: application/json`, so on success the route answers `200` with
 * a JSON body `{purchase_id, url}` (clients without that header get a `303 See Other`).
 * `fetch` cannot read a 303 body, and following one would send a credentialed
 * cross-origin GET to the provider, so the request keeps `redirect: 'manual'` as a guard
 * and the URL is read from the JSON body only. Failures reject with `ApiError` whose
 * `code` is one of `CHECKOUT_ERRORS`; an unexpected opaque redirect surfaces as an
 * `ApiError` with status 0.
 */
export async function startCheckout(planId: string): Promise<CheckoutStarted> {
  const body = await apiFetch<unknown>(CHECKOUT_PATH, {
    method: 'POST',
    body: JSON.stringify({ plan_id: planId }),
    redirect: 'manual',
  });
  const url = hostedUrlFrom(body, CHECKOUT_ERRORS.unavailable, 'Checkout could not be started. Please try again.');
  const purchaseId = isRecord(body) && typeof body.purchase_id === 'string' ? body.purchase_id : '';
  return { purchase_id: purchaseId, url };
}

/** `GET /api/billing/purchases/{id}`: status for the checkout return page (Req 8.6). 404 for others' purchases. */
export async function getPurchase(purchaseId: string): Promise<Purchase> {
  return apiFetch<Purchase>(`${PURCHASES_PATH}/${encodeURIComponent(purchaseId)}`);
}

/**
 * `POST /api/billing/portal`: hosted Customer Portal (Req 9.8). Same handling as
 * `startCheckout`: `200` JSON `{url}`, `redirect: 'manual'` as a guard. A 409 with code `NO_BILLING_ACCOUNT` means there is no billing history.
 */
export async function openPortal(): Promise<PortalSession> {
  const body = await apiFetch<unknown>(PORTAL_PATH, { method: 'POST', redirect: 'manual' });
  return { url: hostedUrlFrom(body, 'portal_unavailable', 'The billing portal could not be opened. Please try again.') };
}
