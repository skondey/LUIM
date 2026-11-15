import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BrandingContext, contextFrom } from '../../branding/brandingContext';
import { type BrandingSnapshot } from '../../branding/snapshot';
import { ShellContext, type ShellValue } from '../../shell/shellContext';
import { testDefaultSnapshot } from '../../test/defaultFixture';
import HomeView from './HomeView';

// The two topics come from the checked Default_Branding fixture, so this file holds no colour literal.
const defaults = testDefaultSnapshot();
if (defaults === null) throw new Error('The test Default_Branding fixture is not valid.');
const topicsNamed = (labels: string[]) =>
  (defaults.values.inspiration_topics as { label: string }[]).filter((topic) => labels.includes(topic.label));

const snapshot: BrandingSnapshot = {
  values: {
    greeting: 'Good to see you, {name}',
    hero_headline: 'Learn anything.',
    hero_highlight: 'Make it yours.',
    hero_lead: 'From your first question to your next big skill.',
    hero_features: ['Personalized courses', 'Hands-on labs', 'Real progress'],
    inspiration_topics: topicsNamed(['Cybersecurity', 'Cloud Engineering']),
    quote_text: 'The beautiful thing about learning is that nobody can take it away from you.',
    quote_attribution: 'B. B. KING',
    assistant_name: 'Luim',
  },
  sources: {},
  locked_fields: [],
  replaced_colour_fields: [],
  version: 1,
  default_version: '',
};

const shell: ShellValue = {
  status: 'ready',
  email: 'ada@example.com',
  displayName: 'Ada Lovelace',
  displayNameStored: true,
  environment: null,
  allowed: [],
  latestRunId: null,
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

const statsBody = {
  streak: 4,
  courses_total: 2,
  courses_completed: 1,
  week: { days: 3, goal: 7, milestone_text: 'Build a habit.', milestone_source: 'default' },
};

const courseItem = (slug: string, title: string, progress: number) => ({
  slug,
  title,
  level: 'Beginner',
  hours: 8,
  seasons: 2,
  icon: '',
  progress,
  last_event_at: null,
  saved: false,
  completed_on: null,
});

let statsResponse: () => Response;
let coursesResponse: () => Response;

function routeFetch(input: RequestInfo | URL): Promise<Response> {
  const url = String(input);
  if (url.includes('/api/learning/stats')) return Promise.resolve(statsResponse());
  if (url.includes('/api/learning/courses')) return Promise.resolve(coursesResponse());
  return Promise.resolve(json({ error: 'not_found' }, 404));
}

function renderHome() {
  const branding = contextFrom(snapshot, 'ready', { refresh: async () => undefined, applyEffective: () => false });
  return render(
    <BrandingContext.Provider value={branding}>
      <ShellContext.Provider value={shell}>
        <MemoryRouter>
          <HomeView />
        </MemoryRouter>
      </ShellContext.Provider>
    </BrandingContext.Provider>,
  );
}

describe('HomeView', () => {
  beforeEach(() => {
    statsResponse = () => json(statsBody);
    coursesResponse = () => json({ courses: [courseItem('docker', 'Docker', 40)] });
    vi.stubGlobal('fetch', vi.fn(routeFetch));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('greets the learner by first name and shows the hero, prompt and idea cards from the branding', async () => {
    renderHome();
    expect(screen.getByRole('heading', { level: 1, name: 'Good to see you, Ada' })).toBeInTheDocument();
    expect(screen.getByText('Learn anything.')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'What will you discover today?' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Cybersecurity/ })).toBeInTheDocument();
    expect(await screen.findByText('3 of 7 learning days this week')).toBeInTheDocument();
  });

  it('shows the streak, course counts and milestone from the server', async () => {
    renderHome();
    await screen.findByText('Day streak');
    const stats = screen.getByRole('complementary', { name: 'Learning overview' });
    expect(within(stats).getByText('Day streak')).toBeInTheDocument();
    expect(within(stats).getByText('4')).toBeInTheDocument();
    expect(within(stats).getByText('Build a habit.')).toBeInTheDocument();
  });

  it('shows "Stats unavailable." in the stats panels and keeps the rest of the view', async () => {
    statsResponse = () => json({ error: 'unavailable' }, 500);
    renderHome();
    const alerts = await screen.findAllByText('Stats unavailable.');
    expect(alerts).toHaveLength(2);
    expect(screen.getByRole('heading', { level: 1, name: 'Good to see you, Ada' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Cybersecurity/ })).toBeInTheDocument();
  });

  it('retries the stats panels from their own error and shows the numbers when the retry succeeds', async () => {
    let failing = true;
    statsResponse = () => (failing ? json({ error: 'unavailable' }, 500) : json(statsBody));
    renderHome();
    const alerts = await screen.findAllByRole('alert');
    expect(alerts.every((alert) => alert.textContent?.includes('Stats unavailable.'))).toBe(true);
    failing = false;
    fireEvent.click(within(alerts[0]).getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('Day streak')).toBeInTheDocument();
    expect(screen.queryByText('Stats unavailable.')).not.toBeInTheDocument();
  });

  it('shows the courses error in "Pick up" only, and loads the courses again on retry', async () => {
    let failing = true;
    coursesResponse = () => (failing ? json({ error: 'unavailable' }, 500) : json({ courses: [courseItem('docker', 'Docker', 40)] }));
    renderHome();
    const pickUp = (await screen.findByRole('heading', { name: 'Pick up where you left off' })).parentElement as HTMLElement;
    const alert = await within(pickUp).findByRole('alert');
    expect(alert).toHaveTextContent('Your courses could not be loaded.');
    expect(screen.getByRole('heading', { level: 1, name: 'Good to see you, Ada' })).toBeInTheDocument();
    expect(await screen.findByText('3 of 7 learning days this week')).toBeInTheDocument();

    failing = false;
    fireEvent.click(within(alert).getByRole('button', { name: 'Try again' }));
    expect(await within(pickUp).findByRole('article', { name: 'Docker' })).toBeInTheDocument();
    expect(within(pickUp).queryByRole('alert')).not.toBeInTheDocument();
  });

  it('shows the empty state in "Pick up" when every course is complete', async () => {
    coursesResponse = () => json({ courses: [courseItem('docker', 'Docker', 100)] });
    renderHome();
    expect(await screen.findByText('Your next chapter is waiting.')).toBeInTheDocument();
  });
});
