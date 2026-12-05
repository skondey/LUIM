import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BrandingContext, contextFrom } from '../../branding/brandingContext';
import { testDefaultSnapshot } from '../../test/defaultFixture';
import LandingPage, { LANDING_LINKS } from './LandingPage';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const COURSE = {
  slug: 'intro-python',
  title: 'Intro to Python',
  summary: 'Learn Python basics.',
  level: 'Beginner',
  lesson_count: 4,
  duration_minutes: 90,
  price: '49.00',
  currency: 'USD',
  plan_id: 'plan-python',
  thumbnail: null,
};

const actions = { refresh: async () => undefined, applyEffective: () => false };
const fetchMock = vi.fn();

function mount(catalogue: Response = res(200, { courses: [COURSE] })) {
  fetchMock.mockImplementation(async (url: string) => {
    if (url === '/api/catalogue') return catalogue;
    if (url === '/api/legal') return res(200, { documents: [] });
    return res(404);
  });
  const snapshot = testDefaultSnapshot();
  if (snapshot === null) throw new Error('The test Default_Branding fixture is not valid.');
  render(
    <BrandingContext.Provider value={contextFrom(snapshot, 'ready', actions)}>
      <MemoryRouter>
        <LandingPage />
      </MemoryRouter>
    </BrandingContext.Provider>,
  );
}

function hrefsOf(name: string | RegExp): (string | null)[] {
  return screen.getAllByRole('link', { name }).map((link) => link.getAttribute('href'));
}

describe('LandingPage', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('links to sign-up, sign-in, profile, buying and pricing', () => {
    mount();
    expect(screen.getByRole('heading', { level: 1 })).toBeInTheDocument();
    expect(hrefsOf(/^sign up$/i)).toContain(LANDING_LINKS.signUp);
    expect(hrefsOf(/^sign in$/i)).toContain(LANDING_LINKS.signIn);
    expect(hrefsOf(/profile/i)).toContain('/sign-in?next=%2Fprofile');
    expect(hrefsOf(/^buy a program$/i)).toContain(LANDING_LINKS.browse);
    expect(hrefsOf(/pricing/i)).toContain(LANDING_LINKS.pricing);
  });

  it('"Create a program" offers sign-up to create, buying, or sign-in to create', () => {
    mount();
    fireEvent.click(screen.getAllByRole('button', { name: /create a program/i })[0]);
    const dialog = screen.getByRole('dialog', { name: 'Create a program' });
    expect(within(dialog).getByRole('link', { name: /sign up to create/i })).toHaveAttribute('href', '/sign-up');
    expect(within(dialog).getByRole('link', { name: /buy a program/i })).toHaveAttribute('href', '/catalogue');
    expect(within(dialog).getByRole('link', { name: /sign in to create/i })).toHaveAttribute(
      'href',
      '/sign-in?next=%2Fcourses%2Fnew',
    );
  });

  it('shows catalogue programs with a buy link to their plan', async () => {
    mount();
    expect(await screen.findByRole('heading', { name: 'Featured programs' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Buy this program' })).toHaveAttribute(
      'href',
      '/pricing?plan=plan-python',
    );
  });

  it('hides the featured section when the catalogue fails to load', async () => {
    mount(res(500));
    await screen.findAllByRole('link', { name: /terms/i });
    expect(screen.queryByRole('heading', { name: 'Featured programs' })).not.toBeInTheDocument();
  });
});
