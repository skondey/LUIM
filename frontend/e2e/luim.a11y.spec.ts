import AxeBuilder from '@axe-core/playwright';
import { readFileSync } from 'node:fs';
import { expect, test, type Locator, type Page } from '@playwright/test';
import { createAccountHeading, signInHeading } from '../src/branding/strings';

/**
 * Accessibility, layout and origin checks for the LUIM frontend (Req 29.1, 29.5, 29.7, 29.11, 30.1-30.8,
 * 31.2, 31.3, 31.7, 33.6, 33.7; design Testing Strategy, end-to-end accessibility suite).
 *
 * The app is built and served by `vite preview` (playwright.config.ts). Every `/api/**` request is answered
 * by `mockApi`, so no backend is needed. Each case:
 *  - runs axe with the WCAG 2.0 and 2.1 A and AA tags and fails on any violation;
 *  - fails on page-level horizontal scrolling;
 *  - fails on any `securitypolicyviolation` event;
 *  - fails on any request to an origin other than the app.
 * Documents are re-served with the nginx Content-Security-Policy minus `'unsafe-inline'` from style-src, so
 * an inline style attribute that the production CSP would block is reported here.
 *
 * Widths: shell views run at 1600, 1200 and 950 px, and at 650 and 320 px with the drawer closed and open.
 * Public pages run at all five widths. Every page also runs at 200 % text size at 1200 and 320 px.
 *
 * Each page runs under two brandings: Default_Branding, and the test Org_Branding in
 * `fixtures/org-branding.json` (checked against the server validator by tests/branding/test_e2e_org_fixture.py).
 * The headings name the Product_Name of the branding under test (Req 33.7).
 */

const WCAG_TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'];
const DEFAULT_BASE_URL = 'http://localhost:4173';
const VIEWPORT_HEIGHT = 900;

/** The committed Default_Branding fields (config/branding/default.json). */
const DEFAULT_FIELDS: Record<string, unknown> = (
  JSON.parse(readFileSync(new URL('../../config/branding/default.json', import.meta.url), 'utf8')) as {
    fields: Record<string, unknown>;
  }
).fields;

/** The Product_Name of Default_Branding, used in the expected headings under Default_Branding. */
const DEFAULT_PRODUCT_NAME = String(DEFAULT_FIELDS.product_name);

/** The test Org_Branding: the Org submission fields of `fixtures/org-branding.json`. */
const ORG_FIXTURE: Record<string, unknown> = (
  JSON.parse(readFileSync(new URL('./fixtures/org-branding.json', import.meta.url), 'utf8')) as {
    fields: Record<string, unknown>;
  }
).fields;

/**
 * Test-only placeholder for `icon_owner` in the mocked Effective_Branding. config/branding/default.json keeps
 * the owner empty until the operator supplies it, so this value exists only inside the route mock.
 */
const TEST_ICON_OWNER = 'Test Owner';

/** The Branding_Fields of the public view (Req 24.1). */
const PUBLIC_FIELDS: readonly string[] = [
  'product_name',
  'wordmark_dot',
  'logo',
  'logo_alt',
  'brand_mark',
  'brand_mark_alt',
  'background',
  'panel',
  'line',
  'text',
  'muted',
  'accent',
  'accent_2',
  'font_body',
  'font_heading',
  'font_wordmark',
];

/** The Brand_Asset fields. The API presents each one as a reference, not as a value. */
const ASSET_FIELDS: readonly string[] = ['logo', 'brand_mark', 'hero_art'];

interface BrandingCase {
  /** Names the describe block that holds the cases for this branding. */
  label: string;
  /** The Product_Name the headings show under this branding (Req 33.7). */
  productName: string;
  /** The Org_Branding fields the API serves, or `null` when no Org value is stored (Default_Branding). */
  org: Record<string, unknown> | null;
}

const BRANDINGS: readonly BrandingCase[] = [
  { label: 'Default_Branding', productName: DEFAULT_PRODUCT_NAME, org: null },
  { label: 'test Org_Branding', productName: String(ORG_FIXTURE.product_name), org: ORG_FIXTURE },
];

// ------------------------------------------------------------ mock data

const PURCHASE_ID = '00000000-0000-0000-0000-000000000000';
const SLUG = 'docker';
const LESSON_ID = 's01e01';
const COURSE_TITLE = 'Docker Fundamentals';
const TOKEN = 'e2e-token';

const ADMIN = { id: '11111111-1111-4111-8111-111111111111', email: 'admin@example.com', role: 'admin' };

const SESSION = {
  status: 'signed_in',
  access_token: 'e2e-access-token',
  token_type: 'bearer',
  expires_in: 900,
  access_expires_at: '2099-01-01T00:00:00Z',
};

const UNAUTHENTICATED = { error: 'authentication_required', message: 'Sign in to continue.' };

const LEGAL_DOCS = [
  { type: 'terms', version: '1.0', effective_date: '2026-01-01', url: '/legal/terms' },
  { type: 'privacy', version: '1.0', effective_date: '2026-01-01', url: '/legal/privacy' },
  { type: 'cookies', version: '1.0', effective_date: '2026-01-01', url: '/legal/cookies' },
];

const PLANS = [
  {
    id: 'plan-monthly',
    type: 'subscription',
    name: 'Monthly',
    price: '19.00',
    currency: 'GBP',
    period_months: 1,
    credits: 100,
    course_slug: null,
  },
  {
    id: 'plan-credits',
    type: 'credit_pack',
    name: 'Credit pack',
    price: '9.00',
    currency: 'GBP',
    period_months: null,
    credits: 50,
    course_slug: null,
  },
  {
    id: 'plan-docker',
    type: 'course',
    name: COURSE_TITLE,
    price: '29.00',
    currency: 'GBP',
    period_months: null,
    credits: null,
    course_slug: SLUG,
  },
];

const CATALOGUE = [
  {
    slug: SLUG,
    title: COURSE_TITLE,
    summary: 'Build, run and ship containers with Docker.',
    level: 'beginner',
    lesson_count: 6,
    duration_minutes: 48,
    thumbnail: { path: 'thumbnails/cover.png', alt_text: 'A container ship at sea' },
    plan_id: 'plan-docker',
    price: '29.00',
    currency: 'GBP',
  },
];

const PURCHASE = { id: PURCHASE_ID, plan_id: 'plan-docker', plan_type: 'course', status: 'paid', confirmed: true };

const PRIVACY_CATEGORIES = [
  {
    id: 'account_email',
    label: 'Email address',
    purpose: 'Sign-in, receipts and security notices',
    retention: 'Until the account is deleted',
    retention_key: null,
    retention_hours: null,
  },
];

const COURSES = [
  {
    slug: SLUG,
    title: COURSE_TITLE,
    program_name: 'Cloud Foundations',
    level: 'beginner',
    language: 'en',
    status: 'published',
    seasons: 1,
    updated_at: '2026-01-15T10:00:00Z',
  },
];

const COURSE_DETAIL = {
  course: {
    slug: SLUG,
    title: COURSE_TITLE,
    seasons: [
      {
        number: 1,
        title: 'Getting started',
        lessons: [{ id: LESSON_ID, title: 'What is a container?', duration_minutes: 8, summary: 'Images, containers and the Docker daemon.' }],
      },
    ],
    capstone: null,
  },
  assets: [
    { key: `courses/${SLUG}/videos/${LESSON_ID}.mp4`, path: `videos/${LESSON_ID}.mp4` },
    { key: `courses/${SLUG}/videos/${LESSON_ID}.vtt`, path: `videos/${LESSON_ID}.vtt` },
  ],
  lesson_availability: { [LESSON_ID]: { available: true, status: 'passed' } },
};

const CAPTIONS = 'WEBVTT\n\n00:00.000 --> 00:02.000\nWelcome to the course.\n';

// ------------------------------------------------------------ API mock

interface Reply {
  status?: number;
  contentType?: string;
  /** JSON-serialised unless it is already a string. */
  body?: unknown;
}

/** The value the API presents for `name` under `org`: the Org value when one is stored, else the Default value. */
function presentedValue(name: string, org: Record<string, unknown>): unknown {
  if (name in org) return org[name];
  return ASSET_FIELDS.includes(name) ? { kind: 'default', field: name } : DEFAULT_FIELDS[name];
}

/** `GET /api/branding/public` under an Org_Branding: the 16 public fields (Req 24.1). */
function publicBody(org: Record<string, unknown>): { fields: Record<string, unknown> } {
  return { fields: Object.fromEntries(PUBLIC_FIELDS.map((name) => [name, presentedValue(name, org)])) };
}

/** `GET /api/branding/effective` for a signed-in user with no User_Branding_Override (Req 24.2). */
function effectiveBody(org: Record<string, unknown>): Record<string, unknown> {
  const fields = Object.fromEntries(
    Object.keys(DEFAULT_FIELDS).map((name) => {
      const value = name === 'icon_owner' ? TEST_ICON_OWNER : presentedValue(name, org);
      return [name, { value, source: name in org ? 'org' : 'default' }];
    }),
  );
  return { fields, locked_fields: [], replaced_colour_fields: [], version: 1, default_version: '' };
}

function apiReply(path: string, method: string, signedIn: boolean, org: Record<string, unknown> | null): Reply {
  if (org !== null && path === '/api/branding/public') return { body: publicBody(org) };
  if (org !== null && path === '/api/branding/effective' && signedIn) return { body: effectiveBody(org) };
  switch (path) {
    case '/api/auth/refresh':
      return signedIn ? { body: SESSION } : { status: 401, body: UNAUTHENTICATED };
    case '/api/auth/me':
      return signedIn ? { body: ADMIN } : { status: 401, body: UNAUTHENTICATED };
    case '/api/access/check':
      return { body: { allow: true } };
    case '/api/legal':
      return { body: { documents: LEGAL_DOCS } };
    case '/api/billing/plans':
      return { body: { plans: PLANS, message: null } };
    case '/api/catalogue':
      return { body: { courses: CATALOGUE } };
    case `/api/billing/purchases/${PURCHASE_ID}`:
      return { body: PURCHASE };
    case '/api/privacy/categories':
      return { body: { categories: PRIVACY_CATEGORIES } };
    case '/api/privacy/exports':
      if (method === 'GET') return { body: { exports: [], export_allowed: true } };
      break;
    case '/api/privacy/deletions':
      if (method === 'GET') return { body: { deletions: [] } };
      break;
    case '/api/me/preferences':
      return { body: { playback_speed: 1 } };
    case '/api/courses':
      return { body: COURSES };
    case `/api/courses/${SLUG}`:
      return { body: COURSE_DETAIL };
    case `/api/learning/courses/${SLUG}`:
      // The lesson and outline views read the learner's progress for the course.
      return { body: { progress: 0, completed_lesson_ids: [], saved: false, completed_on: null } };
    case `/api/courses/${SLUG}/files/videos/${LESSON_ID}.mp4`:
      // The player only needs a loadable object URL; the bytes are never decoded by axe.
      return { contentType: 'video/mp4', body: '' };
    case `/api/courses/${SLUG}/files/videos/${LESSON_ID}.vtt`:
      return { contentType: 'text/vtt', body: CAPTIONS };
    default:
      break;
  }
  return { status: 404, body: { error: 'not_found', message: `Not mocked in e2e: ${method} ${path}` } };
}

/** Who is viewing the page, and which Org_Branding the API serves (null for Default_Branding). */
interface Viewer {
  signedIn: boolean;
  org: Record<string, unknown> | null;
}

async function mockApi(page: Page, viewer: Viewer): Promise<void> {
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    const reply = apiReply(pathname, request.method(), viewer.signedIn, viewer.org);
    await route.fulfill({
      status: reply.status ?? 200,
      contentType: reply.contentType ?? 'application/json',
      body: typeof reply.body === 'string' ? reply.body : JSON.stringify(reply.body ?? null),
    });
  });
}

// ------------------------------------------------------------ CSP and origin

/** The nginx Content-Security-Policy with `'unsafe-inline'` removed from style-src (Req 31.3, 31.7). */
function strictCsp(): string {
  const conf = readFileSync(new URL('../nginx.conf', import.meta.url), 'utf8');
  const match = /add_header Content-Security-Policy "([^"]+)"/.exec(conf);
  if (!match) throw new Error('frontend/nginx.conf has no Content-Security-Policy header');
  return match[1]
    .split(';')
    .map((directive) => directive.trim())
    .filter((directive) => directive.length > 0)
    .map((directive) =>
      directive.startsWith('style-src ')
        ? directive
            .split(/\s+/)
            .filter((token) => token !== "'unsafe-inline'")
            .join(' ')
        : directive,
    )
    .join('; ');
}

/** Answers document navigations with the strict CSP. Every other request passes through. */
async function serveDocumentsWithCsp(page: Page, csp: string): Promise<void> {
  await page.route('**/*', async (route) => {
    if (route.request().resourceType() !== 'document') {
      await route.fallback();
      return;
    }
    const response = await route.fetch();
    await route.fulfill({
      response,
      headers: { ...response.headers(), 'content-security-policy': csp },
    });
  });
}

/** Records every `securitypolicyviolation` event in the page, from before the first script runs. */
async function recordCspViolations(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const reports: string[] = [];
    (window as unknown as { __cspReports: string[] }).__cspReports = reports;
    document.addEventListener('securitypolicyviolation', (event) => {
      reports.push(`${event.violatedDirective} blocked ${event.blockedURI || '(inline)'}`);
    });
  });
}

/** Collects the URL of every request whose origin is not the app's origin. data: and blob: URLs are not origins. */
function watchForeignRequests(page: Page, platformOrigin: string): string[] {
  const foreign: string[] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.protocol === 'data:' || url.protocol === 'blob:') return;
    if (url.origin !== platformOrigin) foreign.push(request.url());
  });
  return foreign;
}

function originOf(baseURL: string | undefined): string {
  return new URL(baseURL ?? DEFAULT_BASE_URL).origin;
}

// ------------------------------------------------------------ assertions

async function expectNoViolations(page: Page, label: string): Promise<void> {
  const { violations } = await new AxeBuilder({ page }).withTags(WCAG_TAGS).analyze();
  const found = violations.flatMap((v) =>
    v.nodes.map((node) => {
      const detail = (node.failureSummary ?? '').split('\n').map((line) => line.trim()).filter(Boolean).join(' ');
      return `${v.id} [${v.impact ?? 'unknown'}] ${node.target.join(' ')} :: ${v.help} :: ${detail}`;
    }),
  );
  expect(found, `axe WCAG 2.1 A/AA violations on ${label}:\n${found.join('\n')}`).toEqual([]);
}

async function expectNoHorizontalScroll(page: Page, label: string): Promise<void> {
  // The elements that reach past the viewport are named in the failure, so the cause is visible.
  const { overflow, offenders } = await page.evaluate(() => {
    const width = document.documentElement.clientWidth;
    const past = (el: Element) => el.getBoundingClientRect().right > width + 1;
    // Only the innermost elements past the edge: their own children fit, so they are the cause.
    const offenders = Array.from(document.body.getElementsByTagName('*'))
      .filter((el) => past(el) && !Array.from(el.children).some(past))
      .slice(0, 8)
      .map((el) => {
        const right = Math.round(el.getBoundingClientRect().right);
        const text = (el.textContent ?? '').trim().replace(/\s+/g, ' ').slice(0, 40);
        return `${el.tagName.toLowerCase()} "${text}" right=${right}`;
      });
    return { overflow: document.documentElement.scrollWidth - width, offenders };
  });
  expect(overflow, `page-level horizontal scroll on ${label}\n${offenders.join('\n')}`).toBeLessThanOrEqual(0);
}

async function expectNoCspViolations(page: Page, label: string): Promise<void> {
  const reports = await page.evaluate(
    () => (window as unknown as { __cspReports?: string[] }).__cspReports ?? [],
  );
  expect(reports, `securitypolicyviolation events on ${label}`).toEqual([]);
}

// ------------------------------------------------------------ cases

interface PageCase {
  name: string;
  path: string;
  /** Renders inside the Dashboard_Shell (Sidebar, Header and drawer). */
  shell: boolean;
  signedIn: boolean;
  /** Elements that show the page has rendered its real content. */
  ready: (page: Page) => Locator[];
}

/** Every page renders one level-1 heading that names it (Req 29.11). */
const anyHeading = (page: Page): Locator[] => [page.getByRole('heading', { level: 1 })];

/** The page cases under one branding. The sign-in and sign-up headings name that branding's Product_Name. */
function pageCases(branding: BrandingCase): PageCase[] {
  const signIn: PageCase = {
    name: 'sign-in',
    path: '/sign-in',
    shell: false,
    signedIn: false,
    ready: (p) => [p.getByRole('heading', { name: signInHeading(branding.productName) })],
  };
  const myLearning: PageCase = {
    name: 'My learning',
    path: '/courses',
    shell: true,
    signedIn: true,
    // The Sidebar is hidden from assistive technology when the drawer is closed, so readiness uses the view heading.
    ready: anyHeading,
  };
  return [
    // Public_Pages (no Dashboard_Shell).
    signIn,
    {
      name: 'sign-up',
      path: '/sign-up',
      shell: false,
      signedIn: false,
      ready: (p) => [p.getByRole('heading', { name: createAccountHeading(branding.productName) })],
    },
    { name: 'verify pending', path: '/verify-pending', shell: false, signedIn: false, ready: anyHeading },
    { name: 'email verification', path: `/verify?token=${TOKEN}`, shell: false, signedIn: false, ready: anyHeading },
    { name: 'password reset request', path: '/reset', shell: false, signedIn: false, ready: anyHeading },
    { name: 'password reset completion', path: `/reset?token=${TOKEN}`, shell: false, signedIn: false, ready: anyHeading },
    { name: 'terms', path: '/legal/terms', shell: false, signedIn: false, ready: anyHeading },
    { name: 'privacy notice', path: '/legal/privacy', shell: false, signedIn: false, ready: anyHeading },
    { name: 'cookies', path: '/legal/cookies', shell: false, signedIn: false, ready: anyHeading },
    {
      name: 'pricing',
      path: '/pricing',
      shell: false,
      signedIn: true,
      ready: (p) => [p.getByRole('heading', { name: 'Plans' }), p.getByRole('heading', { name: 'Courses' })],
    },

    // Dashboard_Shell views.
    {
      name: 'Home',
      path: '/',
      shell: true,
      signedIn: true,
      ready: anyHeading,
    },
    { name: 'Create', path: '/courses/new', shell: true, signedIn: true, ready: anyHeading },
    myLearning,
    { name: 'course outline', path: `/courses/${SLUG}`, shell: true, signedIn: true, ready: anyHeading },
    {
      name: 'lesson',
      path: `/courses/${SLUG}/lessons/${LESSON_ID}`,
      shell: true,
      signedIn: true,
      ready: anyHeading,
    },
    { name: 'Explore', path: '/catalogue', shell: true, signedIn: true, ready: anyHeading },
    { name: 'Certificates', path: '/certificates', shell: true, signedIn: true, ready: anyHeading },
    { name: 'Saved', path: '/saved', shell: true, signedIn: true, ready: anyHeading },
    { name: 'Settings', path: '/settings', shell: true, signedIn: true, ready: anyHeading },
    { name: 'Branding_Editor (user)', path: '/settings/branding', shell: true, signedIn: true, ready: anyHeading },
    { name: 'Branding_Editor (Org)', path: '/organisation/branding', shell: true, signedIn: true, ready: anyHeading },
    { name: 'Assistant', path: '/assistant', shell: true, signedIn: true, ready: anyHeading },
    { name: 'search', path: '/search', shell: true, signedIn: true, ready: anyHeading },
    {
      name: 'MFA enrolment',
      path: '/mfa/enrol',
      shell: true,
      signedIn: true,
      ready: (p) => [p.getByRole('button', { name: 'Start setup' })],
    },
    {
      name: 'checkout return',
      path: `/billing/return?purchase=${PURCHASE_ID}`,
      shell: true,
      signedIn: true,
      ready: (p) => [p.getByText('Payment confirmed. Your access is ready.')],
    },
    {
      name: 'Admin_Console users',
      path: '/admin/users',
      shell: true,
      signedIn: true,
      ready: (p) => [p.getByRole('form', { name: 'Find a user' })],
    },
    {
      name: 'privacy settings',
      path: '/settings/privacy',
      shell: true,
      signedIn: true,
      ready: (p) => [p.getByRole('list', { name: 'Data categories' })],
    },
  ];
}

// ------------------------------------------------------------ visiting

/**
 * Opens `c` at `width` with the strict CSP and the mocked API, waits for the real content, and checks that
 * the page has exactly one level-1 heading. Returns the live list of requests to other origins.
 */
async function visit(page: Page, c: PageCase, width: number, platformOrigin: string, branding: BrandingCase): Promise<string[]> {
  const foreign = watchForeignRequests(page, platformOrigin);
  await page.setViewportSize({ width, height: VIEWPORT_HEIGHT });
  await recordCspViolations(page);
  await serveDocumentsWithCsp(page, strictCsp());
  await mockApi(page, { signedIn: c.signedIn, org: branding.org });
  const response = await page.goto(c.path);
  // The strict policy must be the one in force, or the zero-violation checks prove nothing.
  const served = response?.headers()['content-security-policy'] ?? '';
  expect(served, `strict style-src on ${c.path}`).toMatch(/style-src 'self'(?:;|$)/);
  expect(served, `strict style-src on ${c.path}`).not.toContain("'unsafe-inline'");
  for (const locator of c.ready(page)) await expect(locator).toBeVisible();
  await expect(page.getByRole('heading', { level: 1 }), `one level-1 heading on ${c.path}`).toHaveCount(1);
  return foreign;
}

async function openDrawer(page: Page): Promise<void> {
  await page.getByRole('button', { name: 'Open navigation' }).click();
  await expect(page.getByRole('button', { name: 'Close navigation' })).toHaveAttribute('aria-expanded', 'true');
}

async function checkCase(
  page: Page,
  c: PageCase,
  width: number,
  platformOrigin: string,
  branding: BrandingCase,
  drawer?: 'open' | 'closed',
): Promise<void> {
  const label = `${c.path} at ${width}px${drawer ? `, drawer ${drawer}` : ''} under ${branding.label}`;
  const foreign = await visit(page, c, width, platformOrigin, branding);
  if (drawer === 'open') await openDrawer(page);
  await expectNoViolations(page, label);
  await expectNoHorizontalScroll(page, label);
  await expectNoCspViolations(page, label);
  expect(foreign, `requests to other origins on ${label}`).toEqual([]);
}

/**
 * Runs in the page. Returns the headings, links, buttons and fields inside the viewport whose text is
 * clipped by their own box, or whose centre point is covered by an element that is neither inside nor
 * around them (Req 29.7, 200 % text size).
 */
function findClippedOrOverlapped(): string[] {
  const problems: string[] = [];
  const width = window.innerWidth;
  const height = window.innerHeight;
  const elements = Array.from(
    document.querySelectorAll<HTMLElement>('h1, h2, h3, a[href], button, input, select, textarea'),
  );
  for (const el of elements) {
    if (el.closest('[inert], [aria-hidden="true"]')) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width < 4 || rect.height < 4) continue;
    if (rect.right <= 0 || rect.bottom <= 0 || rect.left >= width || rect.top >= height) continue;
    const text = (el.getAttribute('aria-label') ?? el.textContent ?? '').trim().replace(/\s+/g, ' ');
    const label = (text.slice(0, 60) || el.tagName).toLowerCase();
    const style = getComputedStyle(el);
    const clippedX = el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1 && style.overflowX !== 'visible';
    const clippedY = el.clientHeight > 0 && el.scrollHeight > el.clientHeight + 1 && style.overflowY !== 'visible';
    if (clippedX || clippedY) problems.push(`clipped: ${label}`);
    const x = rect.left + rect.width / 2;
    const y = rect.top + rect.height / 2;
    if (x < 0 || y < 0 || x >= width || y >= height) continue;
    const hit = document.elementFromPoint(x, y);
    if (hit && !el.contains(hit) && !hit.contains(el)) problems.push(`overlapped: ${label}`);
  }
  return problems;
}

// ------------------------------------------------------------ matrix

for (const branding of BRANDINGS) {
  test.describe(branding.label, () => {
    const cases = pageCases(branding);
    const named = (name: string): PageCase => {
      const found = cases.find((c) => c.name === name);
      if (!found) throw new Error(`no page case named ${name}`);
      return found;
    };

    for (const c of cases) {
      const widths = c.shell ? [1600, 1200, 950] : [1600, 1200, 950, 650, 320];

      for (const width of widths) {
        test(`${c.name} has no axe, overflow or CSP violations at ${width}px`, async ({ page, baseURL }) => {
          await checkCase(page, c, width, originOf(baseURL), branding);
        });
      }

      if (c.shell) {
        for (const width of [650, 320]) {
          for (const drawer of ['closed', 'open'] as const) {
            test(`${c.name} has no axe, overflow or CSP violations at ${width}px, drawer ${drawer}`, async ({
              page,
              baseURL,
            }) => {
              await checkCase(page, c, width, originOf(baseURL), branding, drawer);
            });
          }
        }
      }

      for (const width of [1200, 320]) {
        test(`${c.name} keeps text unclipped and unoverlapped at 200% text size, ${width}px`, async ({
          page,
          baseURL,
        }) => {
          const label = `${c.path} at 200% text size, ${width}px under ${branding.label}`;
          await visit(page, c, width, originOf(baseURL), branding);
          await page.evaluate(() => {
            document.documentElement.style.fontSize = '200%';
          });
          const problems = await page.evaluate(findClippedOrOverlapped);
          expect(problems, `clipped or overlapped content on ${label}`).toEqual([]);
          await expectNoHorizontalScroll(page, label);
        });
      }
    }

    // ------------------------------------------------------------ Dashboard_Shell

    test.describe('Dashboard_Shell', () => {
      test('skip link moves focus to main, the landmarks exist and one navigation item is current', async ({
        page,
        baseURL,
      }) => {
        await visit(page, named('My learning'), 1600, originOf(baseURL), branding);

        await page.keyboard.press('Tab');
        const skip = page.getByRole('link', { name: 'Skip to main content' });
        await expect(skip).toBeFocused();
        await page.keyboard.press('Enter');
        await expect(page.locator('main#main')).toBeFocused();

        await expect(page.getByRole('banner')).toHaveCount(1);
        await expect(page.getByRole('main')).toHaveCount(1);
        await expect(page.getByRole('contentinfo')).toHaveCount(1);
        await expect(page.getByRole('navigation', { name: 'Main navigation' })).toHaveCount(1);
        await expect(page.locator('nav [aria-current="page"]')).toHaveCount(1);
      });

      test('the collapse toggle appears from 1201 px and narrows the Sidebar to 80 px', async ({ page, baseURL }) => {
        await visit(page, named('My learning'), 1201, originOf(baseURL), branding);
        const collapse = page.getByRole('button', { name: 'Collapse sidebar' });
        await expect(collapse).toBeVisible();

        await collapse.click();
        const expand = page.getByRole('button', { name: 'Expand sidebar' });
        await expect(expand).toHaveAttribute('aria-expanded', 'false');
        const box = await page.locator('#app-sidebar').boundingBox();
        expect(box?.width).toBe(80);

        await page.setViewportSize({ width: 1200, height: VIEWPORT_HEIGHT });
        await expect(expand).toBeHidden();
      });

      test('at 650 px the drawer is out of view until the menu toggle opens it, and focus stays inside it', async ({
        page,
        baseURL,
      }) => {
        await visit(page, named('My learning'), 650, originOf(baseURL), branding);
        const toggle = page.getByRole('button', { name: 'Open navigation' });
        const sidebar = page.locator('#app-sidebar');
        await expect(toggle).toHaveAttribute('aria-expanded', 'false');
        await expect(sidebar).toHaveAttribute('aria-hidden', 'true');
        await expect(sidebar).toHaveAttribute('inert', '');

        await toggle.click();
        await expect(page.getByRole('button', { name: 'Close navigation' })).toHaveAttribute('aria-expanded', 'true');
        await expect(sidebar).not.toHaveAttribute('inert');
        const focusInDrawer = () => page.evaluate(() => !!document.activeElement?.closest('#app-sidebar'));
        expect(await focusInDrawer(), 'focus moves into the open drawer').toBe(true);
        for (let i = 0; i < 25; i++) {
          await page.keyboard.press('Tab');
          expect(await focusInDrawer(), `focus stays in the drawer after Tab ${i + 1}`).toBe(true);
        }

        await page.keyboard.press('Escape');
        await expect(toggle).toHaveAttribute('aria-expanded', 'false');
        await expect(toggle).toBeFocused();
        await expect(sidebar).toHaveAttribute('inert', '');
      });

      test('the drawer closes when a navigation item is chosen', async ({ page, baseURL }) => {
        await visit(page, named('My learning'), 650, originOf(baseURL), branding);
        await page.getByRole('button', { name: 'Open navigation' }).click();
        await page.locator('#sidebar-nav a').first().click();
        await expect(page.getByRole('button', { name: 'Open navigation' })).toHaveAttribute('aria-expanded', 'false');
      });

      test('a keyboard-focused Sidebar link shows a 2 px solid focus outline', async ({ page, baseURL }) => {
        await visit(page, named('My learning'), 1600, originOf(baseURL), branding);
        for (let i = 0; i < 10; i++) {
          await page.keyboard.press('Tab');
          if (await page.evaluate(() => !!document.activeElement?.closest('#sidebar-nav'))) break;
        }
        const focus = await page.evaluate(() => {
          const el = document.activeElement;
          if (!(el instanceof HTMLElement)) return null;
          const style = getComputedStyle(el);
          return {
            inNav: !!el.closest('#sidebar-nav'),
            focusVisible: el.matches(':focus-visible'),
            outline: style.outlineStyle,
            width: parseFloat(style.outlineWidth),
          };
        });
        expect(focus).toEqual({ inNav: true, focusVisible: true, outline: 'solid', width: 2 });
      });

      test('fonts load from the Platform origin, and no request names a Google Fonts host', async ({ page, baseURL }) => {
        const origin = originOf(baseURL);
        const requested: string[] = [];
        page.on('request', (request) => requested.push(request.url()));
        await visit(page, named('sign-in'), 1200, origin, branding);
        await page.evaluate(async () => {
          await document.fonts.ready;
        });

        const loaded = await page.evaluate(() => [...document.fonts].filter((face) => face.status === 'loaded').length);
        expect(loaded, 'font faces loaded in the page').toBeGreaterThan(0);

        const fontFiles = requested.filter((url) => /\.(?:ttf|woff2?)$/i.test(new URL(url).pathname));
        expect(fontFiles.length, 'font file requests').toBeGreaterThan(0);
        for (const url of fontFiles) {
          expect(new URL(url).origin, `font origin for ${url}`).toBe(origin);
          expect(new URL(url).pathname, `font path for ${url}`).toMatch(/^\/assets\//);
        }
        expect(requested.filter((url) => /fonts\.(?:googleapis|gstatic)\.com/i.test(url))).toEqual([]);
      });

      if (branding.org !== null) {
        test('the Org_Branding Product_Name reaches the shell title after sign-in', async ({ page, baseURL }) => {
          await visit(page, named('My learning'), 1200, originOf(baseURL), branding);
          await expect(page).toHaveTitle(new RegExp(`^${branding.productName}`));
        });
      }
    });

    // ------------------------------------------------------------ course and Assistant

    test.describe('course and Assistant surfaces', () => {
      test('lesson Video_Player controls have no violations', async ({ page }) => {
        await mockApi(page, { signedIn: true, org: branding.org });
        const lessonPath = `/courses/${SLUG}/lessons/${LESSON_ID}`;
        await page.goto(lessonPath);
        const speed = page.getByRole('button', { name: 'Playback speed' });
        await expect(page.locator('video')).toBeVisible();
        await expect(speed).toBeVisible();
        await expectNoViolations(page, `${lessonPath} (speed menu closed) under ${branding.label}`);

        await speed.click();
        await expect(page.getByRole('listbox', { name: 'Playback speed' })).toBeVisible();
        await expectNoViolations(page, `${lessonPath} (speed menu open) under ${branding.label}`);
      });

      test('Assistant panel has no violations', async ({ page }) => {
        await mockApi(page, { signedIn: true, org: branding.org });
        await page.goto('/courses');
        const launcher = page.getByRole('button', { name: 'Open help assistant' });
        await expect(launcher).toBeVisible();

        await launcher.click();
        await expect(page.getByRole('region', { name: 'Help assistant' })).toBeVisible();
        await expect(page.getByRole('textbox', { name: 'Message' })).toBeFocused();
        await expectNoViolations(page, `/courses with the Assistant open under ${branding.label}`);
      });
    });
  });
}
