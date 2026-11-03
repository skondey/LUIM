import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Locator, type Page } from '@playwright/test';

/**
 * Automated accessibility checks (task 25.6; Req 14.4, 24.4, 28.1).
 *
 * Each page is scanned with axe for WCAG 2.0/2.1 level A and AA rules and must have
 * zero violations. The backend is not running: every `/api/**` request is answered
 * by `mockApi` with the minimum data the page needs to render its real content
 * (not a loading or error state).
 */

const WCAG_TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'];

// ------------------------------------------------------------ mock data

const PURCHASE_ID = '00000000-0000-0000-0000-000000000000';
const SLUG = 'docker';
const LESSON_ID = 's01e01';
const COURSE_TITLE = 'Docker Fundamentals';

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

function apiReply(path: string, method: string, signedIn: boolean): Reply {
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

async function mockApi(page: Page, { signedIn }: { signedIn: boolean }): Promise<void> {
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    const reply = apiReply(pathname, request.method(), signedIn);
    await route.fulfill({
      status: reply.status ?? 200,
      contentType: reply.contentType ?? 'application/json',
      body: typeof reply.body === 'string' ? reply.body : JSON.stringify(reply.body ?? null),
    });
  });
}

// ------------------------------------------------------------ axe

async function expectNoViolations(page: Page, label: string): Promise<void> {
  const { violations } = await new AxeBuilder({ page }).withTags(WCAG_TAGS).analyze();
  const found = violations.flatMap((v) =>
    v.nodes.map((node) => `${v.id} [${v.impact ?? 'unknown'}] ${node.target.join(' ')} :: ${v.help}`),
  );
  expect(found, `axe WCAG 2.1 A/AA violations on ${label}:\n${found.join('\n')}`).toEqual([]);
}

// ------------------------------------------------------------ pages

interface PageCase {
  name: string;
  path: string;
  signedIn: boolean;
  /** Elements that show the page has rendered its real content. */
  ready: (page: Page) => Locator[];
}

const PAGES: PageCase[] = [
  {
    name: 'sign-up',
    path: '/sign-up',
    signedIn: false,
    ready: (p) => [p.getByRole('heading', { name: 'Create your DDI-Ai account' })],
  },
  {
    name: 'sign-in',
    path: '/sign-in',
    signedIn: false,
    ready: (p) => [p.getByRole('heading', { name: 'Sign in to DDI-Ai' })],
  },
  {
    name: 'MFA enrolment',
    path: '/mfa/enrol',
    signedIn: true,
    ready: (p) => [p.getByRole('button', { name: 'Start setup' })],
  },
  {
    name: 'pricing',
    path: '/pricing',
    signedIn: true,
    ready: (p) => [p.getByRole('heading', { name: 'Plans' }), p.getByRole('heading', { name: 'Courses' })],
  },
  {
    name: 'checkout return',
    path: `/billing/return?purchase=${PURCHASE_ID}`,
    signedIn: true,
    ready: (p) => [p.getByText('Payment confirmed. Your access is ready.')],
  },
  {
    name: 'catalogue',
    path: '/catalogue',
    signedIn: true,
    ready: (p) => [p.getByRole('heading', { name: COURSE_TITLE })],
  },
  {
    name: 'Admin_Console users',
    path: '/admin/users',
    signedIn: true,
    ready: (p) => [p.getByRole('form', { name: 'Find a user' })],
  },
  {
    name: 'privacy settings',
    path: '/settings/privacy',
    signedIn: true,
    ready: (p) => [p.getByRole('list', { name: 'Data categories' })],
  },
  {
    name: 'courses with Sidebar',
    path: '/courses',
    signedIn: true,
    ready: (p) => [p.getByRole('navigation', { name: 'Main' }), p.getByRole('link', { name: COURSE_TITLE })],
  },
];

test.describe('accessibility (axe, WCAG 2.1 A/AA)', () => {
  for (const c of PAGES) {
    test(`${c.name} (${c.path}) has no violations`, async ({ page }) => {
      await mockApi(page, { signedIn: c.signedIn });
      await page.goto(c.path);
      for (const locator of c.ready(page)) await expect(locator).toBeVisible();
      await expectNoViolations(page, c.path);
    });
  }

  test('course page Video_Player controls have no violations', async ({ page }) => {
    await mockApi(page, { signedIn: true });
    await page.goto(`/courses/${SLUG}`);
    const speed = page.getByRole('button', { name: 'Playback speed' });
    await expect(page.locator('video')).toBeVisible();
    await expect(speed).toBeVisible();
    await expectNoViolations(page, `/courses/${SLUG} (speed menu closed)`);

    await speed.click();
    await expect(page.getByRole('listbox', { name: 'Playback speed' })).toBeVisible();
    await expectNoViolations(page, `/courses/${SLUG} (speed menu open)`);
  });

  test('Assistant panel has no violations', async ({ page }) => {
    await mockApi(page, { signedIn: true });
    await page.goto('/courses');
    await expect(page.getByRole('link', { name: COURSE_TITLE })).toBeVisible();

    await page.getByRole('button', { name: 'Open help assistant' }).click();
    await expect(page.getByRole('region', { name: 'Help assistant' })).toBeVisible();
    await expect(page.getByRole('textbox', { name: 'Message' })).toBeFocused();
    await expectNoViolations(page, '/courses with the Assistant open');
  });
});
