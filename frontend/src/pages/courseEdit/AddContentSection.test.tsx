import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Season } from '../../api/courses';
import AddContentSection, { NEW_SECTION, validateAddLessons } from './AddContentSection';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const lessons = (season: number, count: number) =>
  Array.from({ length: count }, (_, i) => ({
    id: `s${String(season).padStart(2, '0')}e${String(i + 1).padStart(2, '0')}`,
    title: `Lesson ${season}.${i + 1}`,
  }));

const SEASONS: Season[] = [
  { number: 1, title: 'Basics', lessons: lessons(1, 4) },
  { number: 2, title: 'Images', lessons: lessons(2, 8) },
];
const COURSE = { course: { slug: 'docker', title: 'Docker', seasons: SEASONS }, assets: [] };
const RUN = { run_id: 'run-2', status: 'queued', status_url: '/api/runs/run-2', events_url: '', slug: 'docker' };

const fetchMock = vi.fn();

function mount() {
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    if (url === '/api/courses/docker' && method === 'GET') return res(200, COURSE);
    if (url === '/api/courses/docker/lessons' && method === 'POST') {
      return res(202, { ...RUN, lesson_ids: ['s01e05'], lesson_id: 's01e05', section: 1 });
    }
    if (url === '/api/courses/docker/lessons/s01e02/content' && method === 'POST') {
      return res(202, { ...RUN, lesson_ids: ['s01e02'] });
    }
    return res(404, { error: 'not_found', message: 'Not found.' });
  });
  render(
    <MemoryRouter>
      <AddContentSection slug="docker" canEdit />
    </MemoryRouter>,
  );
}

const posted = (url: string) =>
  fetchMock.mock.calls
    .filter(([u, init]) => u === url && (init as RequestInit | undefined)?.method === 'POST')
    .map(([, init]) => JSON.parse(String((init as RequestInit).body)));

describe('AddContentSection', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('adds a lesson to a section with room and links the run', async () => {
    mount();
    fireEvent.change(await screen.findByLabelText('Section'), { target: { value: '1' } });
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Installing Docker Engine on Ubuntu' } });
    fireEvent.change(screen.getByLabelText('Type'), { target: { value: 'hands-on' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add and generate' }));

    const link = await screen.findByRole('link', { name: 'Follow the run' });
    expect(link.getAttribute('href')).toBe('/runs/run-2');
    expect(posted('/api/courses/docker/lessons')).toEqual([
      { section_id: 1, lessons: [{ title: 'Installing Docker Engine on Ubuntu', type: 'hands-on' }] },
    ]);
  });

  it('refuses a full section inline without calling the server', async () => {
    mount();
    fireEvent.change(await screen.findByLabelText('Section'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'One more' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add and generate' }));

    expect(screen.getByText(/Section 2 is full/)).toBeInTheDocument();
    expect(posted('/api/courses/docker/lessons')).toEqual([]);
  });

  it('extends one lesson with instructions after checking their length', async () => {
    mount();
    fireEvent.change(await screen.findByLabelText('Lesson'), { target: { value: 's01e02' } });
    fireEvent.change(screen.getByLabelText('What to add'), { target: { value: 'short' } });
    fireEvent.click(screen.getByRole('button', { name: 'Extend lesson' }));
    expect(screen.getByText(/at least 10 characters/)).toBeInTheDocument();
    expect(posted('/api/courses/docker/lessons/s01e02/content')).toEqual([]);

    fireEvent.change(screen.getByLabelText('What to add'), { target: { value: 'Show rootless mode as well.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Extend lesson' }));

    expect(await screen.findByRole('link', { name: 'Follow the run' })).toBeInTheDocument();
    expect(posted('/api/courses/docker/lessons/s01e02/content')).toEqual([{ instructions: 'Show rootless mode as well.' }]);
  });
});

describe('validateAddLessons', () => {
  const row = (title: string) => ({ title, type: 'theory' as const, summary: '' });

  it('needs 4 to 8 lessons and a title for a new section', () => {
    const errors = validateAddLessons({ section: NEW_SECTION, sectionTitle: '', lessons: [row('A')] }, SEASONS);
    expect(errors.sectionTitle).toBe('Enter a section title.');
    expect(errors.lessons).toMatch(/4 to 8 lessons/);
    const ok = validateAddLessons(
      { section: NEW_SECTION, sectionTitle: 'Networking', lessons: ['A', 'B', 'C', 'D'].map(row) },
      SEASONS,
    );
    expect(ok).toEqual({});
  });

  it('flags empty lesson titles per row', () => {
    expect(validateAddLessons({ section: '1', sectionTitle: '', lessons: [row(' ')] }, SEASONS).rows).toEqual({
      0: 'Enter a lesson title.',
    });
  });
});
