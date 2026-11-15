import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '../../shell/ToastProvider';
import SavedView from './SavedView';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

const course = (slug: string, title: string, saved: boolean) => ({
  slug,
  title,
  level: null,
  hours: null,
  seasons: 1,
  icon: '',
  progress: 0,
  last_event_at: null,
  saved,
  completed_on: null,
});

function renderView() {
  return render(
    <MemoryRouter>
      <ToastProvider>
        <SavedView />
      </ToastProvider>
    </MemoryRouter>,
  );
}

describe('SavedView', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    fetchMock.mockImplementation((url: string, init?: RequestInit) => {
      if (url.startsWith('/api/learning/courses?')) {
        return Promise.resolve(json({ courses: [course('docker', 'Docker basics', true), course('git', 'Git', false)] }));
      }
      if (url === '/api/learning/saved/docker' && init?.method === 'DELETE') {
        return Promise.resolve(json({ saved: false }));
      }
      return Promise.resolve(json({ error: 'not_found' }, 404));
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists only saved courses and removes a course from the list when it is unsaved', async () => {
    renderView();
    const docker = await screen.findByRole('article', { name: 'Docker basics' });
    expect(screen.queryByRole('article', { name: 'Git' })).not.toBeInTheDocument();

    fireEvent.click(within(docker).getByRole('button', { name: 'Save Docker basics' }));

    expect(await screen.findByText('Nothing saved yet.')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Course removed from saved.');
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/learning/saved/docker',
      expect.objectContaining({ method: 'DELETE' }),
    );
  });

  it('keeps the course and shows a Toast when the server rejects the change', async () => {
    fetchMock.mockImplementation((url: string, init?: RequestInit) => {
      if (url.startsWith('/api/learning/courses?')) {
        return Promise.resolve(json({ courses: [course('docker', 'Docker basics', true)] }));
      }
      if (init?.method === 'DELETE') return Promise.resolve(json({ error: 'server_error' }, 500));
      return Promise.resolve(json({}, 404));
    });
    renderView();
    const docker = await screen.findByRole('article', { name: 'Docker basics' });

    fireEvent.click(within(docker).getByRole('button', { name: 'Save Docker basics' }));

    expect(await screen.findByText('The change was not saved. Try again.')).toBeInTheDocument();
    expect(screen.getByRole('article', { name: 'Docker basics' })).toBeInTheDocument();
  });
});
