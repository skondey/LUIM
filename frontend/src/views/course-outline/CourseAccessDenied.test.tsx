import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import CourseAccessDenied from './CourseAccessDenied';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

function renderDenied(previews: unknown[]) {
  vi.stubGlobal(
    'fetch',
    vi.fn(() => Promise.resolve(json({ courses: [], previews }))),
  );
  return render(
    <MemoryRouter>
      <CourseAccessDenied slug="docker" redirect={null} />
    </MemoryRouter>,
  );
}

describe('CourseAccessDenied', () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists only the Preview_Lessons, with no module content, when the course has previews', async () => {
    renderDenied([
      { slug: 'docker', title: 'Docker', lesson_ids: ['s1a'], lessons: [{ id: 's1a', title: 'Install Docker' }] },
    ]);
    expect(await screen.findByRole('heading', { level: 1, name: 'Docker' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'See pricing' })).toHaveAttribute('href', '/pricing');
    const previews = screen.getByRole('heading', { name: 'Preview lessons' }).parentElement as HTMLElement;
    expect(within(previews).getByRole('link', { name: 'Install Docker' })).toHaveAttribute(
      'href',
      '/courses/docker/lessons/s1a',
    );
    expect(screen.getAllByRole('link')).toHaveLength(2);
    expect(screen.queryByText(/Season/)).not.toBeInTheDocument();
  });

  it('shows "Course not found" with a link to My learning when no preview exists', async () => {
    renderDenied([]);
    expect(await screen.findByRole('heading', { name: 'Course not found' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Back to My learning' })).toHaveAttribute('href', '/courses');
  });
});
