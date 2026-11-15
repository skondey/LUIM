import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BrandingContext, contextFrom } from '../../branding/brandingContext';
import { type BrandingSnapshot } from '../../branding/snapshot';
import { testDefaultSnapshot } from '../../test/defaultFixture';
import ExploreView from './ExploreView';

// The topics come from the checked Default_Branding fixture, so this file holds no colour literal.
const defaults = testDefaultSnapshot();
if (defaults === null) throw new Error('The test Default_Branding fixture is not valid.');
const cybersecurity = (defaults.values.inspiration_topics as { label: string }[]).filter(
  (topic) => topic.label === 'Cybersecurity',
);

const snapshot: BrandingSnapshot = {
  values: {
    inspiration_topics: cybersecurity,
  },
  sources: {},
  locked_fields: [],
  replaced_colour_fields: [],
  version: 1,
  default_version: '',
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

const catalogueCourse = (slug: string, title: string) => ({
  slug,
  title,
  summary: 'A short summary.',
  level: 'Beginner',
  lesson_count: 3,
  duration_minutes: 45,
  thumbnail: null,
  plan_id: `plan-${slug}`,
  price: '9.50',
  currency: 'EUR',
});

const learningCourse = (slug: string, title: string, progress: number) => ({
  slug,
  title,
  level: 'Beginner',
  hours: 2,
  seasons: 1,
  icon: '',
  progress,
  last_event_at: null,
  saved: false,
  completed_on: null,
});

function renderExplore() {
  return render(
    <BrandingContext.Provider value={contextFrom(snapshot, 'ready', { refresh: async () => undefined, applyEffective: () => false })}>
      <MemoryRouter>
        <ExploreView />
      </MemoryRouter>
    </BrandingContext.Provider>,
  );
}

describe('ExploreView', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('keeps the idea cards and the "Something else" panel when the course list fails', async () => {
    fetchMock.mockImplementation(() => Promise.resolve(json({ error: 'unavailable' }, 500)));
    renderExplore();

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('The courses could not be loaded.');
    expect(within(alert).getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    expect(screen.queryByRole('article')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Cybersecurity/ })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Something else on your mind?' })).toBeInTheDocument();
  });

  it('loads the courses again when "Try again" is pressed after a failure', async () => {
    let failing = true;
    fetchMock.mockImplementation((url: string) => {
      if (failing) return Promise.resolve(json({ error: 'unavailable' }, 500));
      if (url.startsWith('/api/catalogue')) {
        return Promise.resolve(json({ courses: [catalogueCourse('docker', 'Docker')] }));
      }
      return Promise.resolve(json({ courses: [] }));
    });
    renderExplore();

    const alert = await screen.findByRole('alert');
    failing = false;
    fireEvent.click(within(alert).getByRole('button', { name: 'Try again' }));

    expect(await screen.findByRole('article', { name: 'Docker' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('shows progress for a course on My learning and the purchase prompt for the others', async () => {
    fetchMock.mockImplementation((url: string) => {
      if (url.startsWith('/api/catalogue')) {
        return Promise.resolve(json({ courses: [catalogueCourse('docker', 'Docker'), catalogueCourse('kube', 'Kubernetes')] }));
      }
      return Promise.resolve(json({ courses: [learningCourse('kube', 'Kubernetes', 40)] }));
    });
    renderExplore();

    const kube = await screen.findByRole('article', { name: 'Kubernetes' });
    expect(within(kube).getByRole('progressbar', { name: 'Course progress: Kubernetes' })).toHaveAttribute(
      'aria-valuenow',
      '40',
    );
    expect(within(kube).queryByRole('link', { name: 'Buy this course' })).not.toBeInTheDocument();

    const docker = screen.getByRole('article', { name: 'Docker' });
    expect(within(docker).getByText('9.50 EUR')).toBeInTheDocument();
    expect(within(docker).getByRole('link', { name: 'Buy this course' })).toHaveAttribute('href', '/pricing?plan=plan-docker');
    expect(within(docker).queryByRole('progressbar')).not.toBeInTheDocument();
  });

  it('opens the Create view with the topic as the goal and submits nothing', async () => {
    fetchMock.mockImplementation(() => Promise.resolve(json({ courses: [] })));
    render(
      <BrandingContext.Provider value={contextFrom(snapshot, 'ready', { refresh: async () => undefined, applyEffective: () => false })}>
        <MemoryRouter initialEntries={['/catalogue']}>
          <Routes>
            <Route path="/catalogue" element={<ExploreView />} />
            <Route path="/courses/new" element={<RouteState />} />
          </Routes>
        </MemoryRouter>
      </BrandingContext.Provider>,
    );
    fireEvent.click(await screen.findByRole('button', { name: /Cybersecurity/ }));
    expect(await screen.findByText('{"goal":"Cybersecurity"}')).toBeInTheDocument();
    const posts = fetchMock.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === 'POST');
    expect(posts).toHaveLength(0);
  });
});

function RouteState() {
  const location = useLocation();
  return <p>{JSON.stringify(location.state)}</p>;
}
