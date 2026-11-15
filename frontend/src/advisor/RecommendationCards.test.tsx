import axe from 'axe-core';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import CreateView from '../views/create/CreateView';
import RecommendationCards from './RecommendationCards';
import type { AdvisorBrief, AdvisorRecommendation } from './prefill';

const brief: AdvisorBrief = {
  learning_topic: 'Cloud security',
  learning_reason: 'I want to protect services in production.',
  professional_goal: 'Become a platform security engineer.',
  audience: 'Junior platform engineers',
  goals: ['Deploy safely', 'Pass the exam'],
  stated_options: {
    children_animation: true,
    labs: false,
    voice: { mode: 'profile', profile_id: 'profile-1' },
    certification: { enabled: true, exam_name: 'Cloud Security Associate' },
  },
  offered_slugs: [],
};

const recommendation: AdvisorRecommendation = {
  slug: 'cloud-security',
  title: 'Cloud security foundations',
  reason: 'This course matches your goal of protecting services in production.',
};

const unsafeRecommendation: AdvisorRecommendation = {
  slug: 'unsafe',
  title: '<img src=x onerror=alert(1)> unsafe title',
  reason: '<script>alert("unsafe")</script> Learn without executing markup.',
};

function LocationProbe() {
  const location = useLocation();
  return (
    <>
      <output data-testid="location">{location.pathname + location.search}</output>
      <output data-testid="router-state">{JSON.stringify(location.state)}</output>
    </>
  );
}

function renderCards(recommendations: readonly AdvisorRecommendation[] = [recommendation]) {
  return render(
    <MemoryRouter initialEntries={[{ pathname: '/advisor' }]}>
      <Routes>
        <Route path="/advisor" element={<RecommendationCards recommendations={recommendations} brief={brief} />} />
        <Route path="/courses/new" element={<LocationProbe />} />
      </Routes>
    </MemoryRouter>,
  );
}

function response(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

function renderFormHandoff() {
  let generateCalls = 0;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url === '/api/auth/refresh') return response({ error: 'unauthenticated' }, 401);
    if (url === '/api/voices') return response([]);
    if (url === '/api/voice/provider-voices') return response([]);
    if (url === '/api/courses/generate' && method === 'POST') {
      generateCalls += 1;
      return response({ run_id: 'run-1', status: 'queued', mode: 'review', status_url: '/s', events_url: '/e' }, 202);
    }
    return response({ error: 'not_found' }, 404);
  });
  vi.stubGlobal('fetch', fetchMock);

  render(
    <AuthProvider>
      <MemoryRouter initialEntries={[{ pathname: '/advisor' }]}>
        <Routes>
          <Route path="/advisor" element={<RecommendationCards recommendations={[recommendation]} brief={brief} />} />
          <Route path="/courses/new" element={<CreateView />} />
          <Route path="/runs/:id" element={<p>Run page</p>} />
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  );

  return { fetchMock, getGenerateCalls: () => generateCalls };
}

describe('RecommendationCards', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders each recommendation reason and keeps untrusted text as text', () => {
    renderCards([recommendation, unsafeRecommendation]);

    expect(screen.getByText(recommendation.reason)).toBeInTheDocument();
    expect(screen.getByText(unsafeRecommendation.title)).toBeInTheDocument();
    expect(screen.getByText(unsafeRecommendation.reason)).toBeInTheDocument();
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(document.querySelector('script')).toBeNull();
  });

  it('exposes enabled, keyboard-reachable choose buttons with useful accessible names', () => {
    renderCards([recommendation, unsafeRecommendation]);

    const buttons = screen.getAllByRole('button', { name: /^Choose / });
    expect(buttons).toHaveLength(2);
    for (const button of buttons) {
      expect(button).toBeEnabled();
      expect(button).toHaveAttribute('type', 'button');
      expect((button as HTMLButtonElement).tabIndex).toBe(0);
    }
    expect(buttons[0]).toHaveAccessibleName(`Choose course: ${recommendation.title}`);
    expect(buttons[1]).toHaveAccessibleName(`Choose course: ${unsafeRecommendation.title}`);
  });

  it('navigates to the fixed builder URL with the complete prefill in router state', () => {
    renderCards();

    fireEvent.click(screen.getByRole('button', { name: `Choose course: ${recommendation.title}` }));

    expect(screen.getByTestId('location')).toHaveTextContent('/courses/new?builder=1');
    expect(screen.getByTestId('location')).not.toHaveTextContent(brief.learning_topic);
    expect(screen.getByTestId('location')).not.toHaveTextContent(brief.audience!);
    expect(screen.getByTestId('router-state')).toHaveTextContent(
      JSON.stringify({
        prefill: {
          program: recommendation.title,
          audience: brief.audience,
          goals: brief.goals,
          children_animation: true,
          labs: false,
          voice: brief.stated_options.voice,
          certification: brief.stated_options.certification,
        },
      }),
    );
  });

  it('renders no recommendation section when there are no recommendations', () => {
    const { container } = renderCards([]);
    expect(container).toBeEmptyDOMElement();
  });

  it('has no accessibility violations in the recommendation region', async () => {
    renderCards([recommendation, unsafeRecommendation]);
    const region = screen.getByRole('region', { name: 'Recommended courses' });
    const results = await axe.run(region);
    expect(results.violations).toEqual([]);
  });

  it('keeps prefilled fields editable and starts generation only after the create button is pressed', async () => {
    const { getGenerateCalls } = renderFormHandoff();

    fireEvent.click(screen.getByRole('button', { name: `Choose course: ${recommendation.title}` }));

    const program = await screen.findByRole('textbox', { name: 'Program' });
    const audience = screen.getByRole('textbox', { name: /Target audience/ });
    const goals = screen.getByRole('textbox', { name: /Learning goals/ });
    expect(program).toHaveValue(recommendation.title);
    expect(audience).toHaveValue(brief.audience);
    expect(goals).toHaveValue(brief.goals.join('\n'));
    expect(getGenerateCalls()).toBe(0);

    fireEvent.change(program, { target: { value: 'Edited course title' } });
    fireEvent.change(audience, { target: { value: 'Experienced platform engineers' } });
    fireEvent.change(goals, { target: { value: 'Edited learning goal' } });
    expect(program).toHaveValue('Edited course title');
    expect(audience).toHaveValue('Experienced platform engineers');
    expect(goals).toHaveValue('Edited learning goal');

    fireEvent.click(screen.getByRole('button', { name: 'Generate program' }));
    expect(await screen.findByText('Run page')).toBeInTheDocument();
    expect(getGenerateCalls()).toBe(1);
  });
});
