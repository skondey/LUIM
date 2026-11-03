import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { CatalogueCourse, Plan } from './billingApi';
import PricingPage, { ALREADY_OWNED_MESSAGE, NO_PLANS_MESSAGE } from './PricingPage';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const SUBSCRIPTION: Plan = {
  id: 'pro-monthly',
  type: 'subscription',
  name: 'Pro monthly',
  price: '19.90',
  currency: 'EUR',
  period_months: 1,
  credits: 500,
  course_slug: null,
};

const COURSE_PLAN: Plan = {
  id: 'docker-course',
  type: 'course',
  name: 'Docker course',
  price: '1200',
  currency: 'USD',
  period_months: null,
  credits: null,
  course_slug: 'docker',
};

const DOCKER: CatalogueCourse = {
  slug: 'docker',
  title: 'Docker from zero',
  summary: 'Containers, images and compose.',
  level: 'beginner',
  lesson_count: 12,
  duration_minutes: 95,
  thumbnail: { path: 'courses/docker/thumb.png', alt_text: 'A whale carrying containers' },
  plan_id: 'docker-course',
  price: '1200',
  currency: 'USD',
};

const fetchMock = vi.fn();

function mount(plans: Plan[], courses: CatalogueCourse[], checkout: Response = res(502)) {
  fetchMock.mockImplementation(async (url: string) => {
    if (url === '/api/billing/plans') return res(200, { plans, message: plans.length ? null : 'none' });
    if (url === '/api/catalogue') return res(200, { courses });
    if (url === '/api/billing/checkout') return checkout;
    return res(404);
  });
  render(
    <MemoryRouter initialEntries={['/pricing']}>
      <Routes>
        <Route path="/pricing" element={<PricingPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('PricingPage', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows the no-plans message and no purchase controls when no plan is valid', async () => {
    mount([], []);
    expect(await screen.findByText(NO_PLANS_MESSAGE)).toBeTruthy();
    expect(screen.queryAllByRole('button')).toHaveLength(0);
  });

  it('renders the API price text and currency verbatim', async () => {
    mount([SUBSCRIPTION, COURSE_PLAN], [DOCKER]);
    expect(await screen.findByText('19.90 EUR')).toBeTruthy();
    expect(screen.getByText('1200 USD')).toBeTruthy();
    expect(screen.queryByText(/1,200/)).toBeNull();
    expect(screen.getByRole('img', { name: 'A whale carrying containers' })).toBeTruthy();
    expect(screen.getByRole('link', { name: /preview lessons/i }).getAttribute('href')).toBe('/courses/docker');
  });

  it('shows the already-have-access message when checkout answers already_owned', async () => {
    mount(
      [SUBSCRIPTION],
      [],
      res(409, { error: 'already_owned', message: 'You already have this access.' }),
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Buy' }));
    expect(await screen.findByText(ALREADY_OWNED_MESSAGE)).toBeTruthy();
    await waitFor(() => expect((screen.getByRole('button', { name: 'Buy' }) as HTMLButtonElement).disabled).toBe(false));

    const call = fetchMock.mock.calls.find(([url]) => url === '/api/billing/checkout');
    const init = call?.[1] as RequestInit;
    expect(init.method).toBe('POST');
    expect(JSON.parse(String(init.body))).toEqual({ plan_id: 'pro-monthly' });
  });
});
