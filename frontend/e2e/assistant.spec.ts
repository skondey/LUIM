import { expect, test, type Locator, type Page } from '@playwright/test';

/**
 * Bug-condition exploration tests, spec `author-voice-and-video-quality-fix`, defect C7
 * (bugfix.md 1.22, 2.28, 2.29).
 *
 * Property 1 (Bug Condition): when the help Assistant panel is not open (page load, after
 * close, after minimise, after Escape) it is not displayed and cannot take pointer or
 * keyboard input; closing or minimising returns focus to the launcher.
 *
 * These tests encode the EXPECTED behaviour. On the unfixed code they FAIL: the Panel root is
 * `<div hidden={!visible} className="fixed ... flex ...">` (frontend/src/assistant/Panel.tsx) and
 * Tailwind's `.flex` utility overrides preflight's `[hidden] { display: none }`, so the panel's
 * computed display stays `flex` while the launcher reports `aria-expanded="false"`.
 * jsdom loads no CSS, which is why the Vitest suite cannot see this; a real browser is needed.
 *
 * The backend is not running: every `/api/**` request is answered by `mockApi`
 * (same conventions as e2e/a11y.spec.ts).
 */

const SLUG = 'docker';
const COURSE_TITLE = 'Docker Fundamentals';
const ADMIN = { id: '11111111-1111-4111-8111-111111111111', email: 'admin@example.com', role: 'admin' };
const SESSION = {
  status: 'signed_in',
  access_token: 'e2e-access-token',
  token_type: 'bearer',
  expires_in: 900,
  access_expires_at: '2099-01-01T00:00:00Z',
};
const LEGAL_DOCS = [
  { type: 'terms', version: '1.0', effective_date: '2026-01-01', url: '/legal/terms' },
  { type: 'privacy', version: '1.0', effective_date: '2026-01-01', url: '/legal/privacy' },
  { type: 'cookies', version: '1.0', effective_date: '2026-01-01', url: '/legal/cookies' },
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

function apiReply(path: string): { status?: number; body: unknown } {
  switch (path) {
    case '/api/auth/refresh':
      return { body: SESSION };
    case '/api/auth/me':
      return { body: ADMIN };
    case '/api/access/check':
      return { body: { allow: true } };
    case '/api/legal':
      return { body: { documents: LEGAL_DOCS } };
    case '/api/me/preferences':
      return { body: { playback_speed: 1 } };
    case '/api/courses':
      return { body: COURSES };
    case '/api/learning/courses':
      return {
        body: {
          courses: [
            {
              slug: SLUG,
              title: COURSE_TITLE,
              level: 'beginner',
              hours: null,
              seasons: 1,
              icon: '',
              progress: 0,
              last_event_at: null,
              saved: false,
              completed_on: null,
            },
          ],
        },
      };
    default:
      return { status: 404, body: { error: 'not_found', message: `Not mocked in e2e: ${path}` } };
  }
}

async function mockApi(page: Page): Promise<void> {
  await page.route('**/api/**', async (route) => {
    const { pathname } = new URL(route.request().url());
    const reply = apiReply(pathname);
    await route.fulfill({ status: reply.status ?? 200, contentType: 'application/json', body: JSON.stringify(reply.body) });
  });
}

/** The launcher; its label switches between "Open" and "Close" with the panel state. */
function launcher(page: Page): Locator {
  return page.getByRole('button', { name: /^(Open|Close) help assistant$/ });
}

/** The panel element the launcher controls (found by id, whatever its visibility). */
async function panel(page: Page): Promise<Locator> {
  const id = await launcher(page).getAttribute('aria-controls');
  expect(id, 'the launcher names the panel it controls').toBeTruthy();
  return page.locator(`[id="${id}"]`);
}

async function computedDisplay(element: Locator): Promise<string> {
  return element.evaluate((el) => getComputedStyle(el).display);
}

/** The panel is not displayed and takes no input (Req 2.28). */
async function expectPanelNotShown(page: Page, label: string): Promise<void> {
  const p = await panel(page);
  const expanded = await launcher(page).getAttribute('aria-expanded');
  expect(expanded, `${label}: launcher aria-expanded`).toBe('false');
  const display = await computedDisplay(p);
  expect.soft(display, `${label}: panel computed display while aria-expanded=${expanded}`).toBe('none');
  await expect.soft(p, `${label}: panel must not be visible`).toBeHidden();
}

async function openPanel(page: Page): Promise<void> {
  await launcher(page).click();
  await expect(launcher(page)).toHaveAttribute('aria-expanded', 'true');
  await expect(await panel(page)).toBeVisible();
  await expect(page.getByRole('textbox', { name: 'Message' })).toBeFocused();
}

test.describe('help Assistant panel visibility (C7 exploration)', () => {
  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await page.goto('/courses');
    await expect(page.getByRole('heading', { name: COURSE_TITLE })).toBeVisible();
    await expect(launcher(page)).toBeVisible();
  });

  test('panel is not shown on page load', async ({ page }) => {
    await expect(launcher(page)).toHaveAccessibleName('Open help assistant');
    await expectPanelNotShown(page, 'page load');
  });

  test('panel is not shown after Close panel, and the launcher has focus', async ({ page }) => {
    await openPanel(page);
    await page.getByRole('button', { name: 'Close panel' }).click();
    await expect(launcher(page)).toBeFocused();
    await expectPanelNotShown(page, 'after close');
  });

  test('panel is not shown after minimise, and the launcher has focus', async ({ page }) => {
    await openPanel(page);
    await page.getByRole('button', { name: 'Minimise help assistant' }).click();
    await expect(launcher(page)).toBeFocused();
    await expectPanelNotShown(page, 'after minimise');
  });

  test('Escape closes the panel and returns focus to the launcher', async ({ page }) => {
    await openPanel(page);
    await page.keyboard.press('Escape');
    await expect(launcher(page)).toBeFocused();
    await expectPanelNotShown(page, 'after Escape');
  });
});
