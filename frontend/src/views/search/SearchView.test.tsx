import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import SearchView from './SearchView';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

const mineItem = {
  slug: 'docker',
  title: 'Docker basics',
  level: 'Beginner',
  hours: 4,
  seasons: 1,
  icon: '',
  progress: 25,
  saved: false,
};

const catalogueItem = {
  slug: 'kubernetes',
  title: 'Kubernetes in practice',
  summary: 'Run containers at scale.',
  level: 'Intermediate',
  lesson_count: 6,
  duration_minutes: 90,
  thumbnail: null,
  plan_id: 'plan-kubernetes',
  price: '19.00',
  currency: 'EUR',
  saved: false,
};

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/search" element={<SearchView />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('SearchView', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('sends no request and shows neither results nor the no-results state without a query', () => {
    renderAt('/search?q=%20%20');
    expect(screen.getByRole('heading', { level: 1, name: 'Search your courses' })).toBeInTheDocument();
    expect(screen.queryByText('No matching courses yet.')).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('shows the query in the heading and lists My learning matches before Catalogue matches as plain text', async () => {
    fetchMock.mockResolvedValue(json({ query: 'docker', mine: [mineItem], catalogue: [catalogueItem] }));
    renderAt('/search?q=docker');
    expect(screen.getByRole('heading', { level: 1, name: 'Results for \u201Cdocker\u201D' })).toBeInTheDocument();

    const mine = await screen.findByRole('heading', { name: 'In your learning' });
    const catalogue = screen.getByRole('heading', { name: 'From the catalogue' });
    expect(mine.compareDocumentPosition(catalogue) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole('article', { name: 'Docker basics' })).toBeInTheDocument();
    const offer = screen.getByRole('article', { name: 'Kubernetes in practice' });
    expect(within(offer).getByText('19.00 EUR')).toBeInTheDocument();
    expect(within(offer).getByRole('link', { name: 'Buy this course' })).toHaveAttribute('href', '/pricing?plan=plan-kubernetes');
    expect(fetchMock.mock.calls[0][0]).toBe('/api/search/courses?q=docker');
  });

  it('shows an error with a retry that repeats the search, and no results while it fails', async () => {
    fetchMock
      .mockResolvedValueOnce(json({ error: 'unavailable' }, 500))
      .mockResolvedValueOnce(json({ query: 'docker', mine: [mineItem], catalogue: [] }));
    renderAt('/search?q=docker');

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('The search could not be completed.');
    expect(screen.queryByText('No matching courses yet.')).not.toBeInTheDocument();

    fireEvent.click(within(alert).getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('article', { name: 'Docker basics' })).toBeInTheDocument();
  });

  it('shows the no-results state with a button to create a course from the query', async () => {
    fetchMock.mockResolvedValue(json({ query: 'quantum', mine: [], catalogue: [] }));
    renderAt('/search?q=quantum');
    expect(await screen.findByText('No matching courses yet.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create a course about this' })).toBeInTheDocument();
  });

  it('shortens a query longer than 200 characters to the first 200', async () => {
    fetchMock.mockResolvedValue(json({ query: 'a', mine: [], catalogue: [] }));
    const long = 'a'.repeat(250);
    renderAt(`/search?q=${long}`);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(fetchMock.mock.calls[0][0]).toBe(`/api/search/courses?q=${'a'.repeat(200)}`);
  });
});
