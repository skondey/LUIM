import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '../../shell/ToastProvider';
import CourseOutlineView from './CourseOutlineView';

const COURSE_DETAIL = {
  course: {
    slug: 'docker',
    title: 'Docker',
    seasons: [{ number: 1, title: 'Containers in depth', lessons: [{ id: 's1l1', title: 'Install Docker' }] }],
    capstone: { title: 'Final project' },
  },
  assets: [],
  lesson_availability: {},
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

function renderOutline() {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/courses/docker']}>
        <Routes>
          <Route path="/courses/:slug" element={<CourseOutlineView />} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>,
  );
}

describe('CourseOutlineView denial', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows the purchase prompt and the Preview_Lesson links only, and never loads the module structure', async () => {
    fetchMock.mockImplementation((input: string) => {
      const url = String(input);
      if (url.startsWith('/api/learning/courses/docker')) return Promise.resolve(json({ error: 'payment_required' }, 402));
      if (url.startsWith('/api/me/courses')) {
        return Promise.resolve(
          json({
            courses: [],
            previews: [
              {
                slug: 'docker',
                title: 'Docker',
                lesson_ids: ['s1l1'],
                lessons: [{ id: 's1l1', title: 'Install Docker' }],
              },
            ],
          }),
        );
      }
      return Promise.resolve(json({ error: 'unexpected' }, 500));
    });
    renderOutline();

    expect(await screen.findByRole('heading', { level: 1, name: 'Docker' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'See pricing' })).toHaveAttribute('href', '/pricing');
    const previews = screen.getByRole('heading', { name: 'Preview lessons' }).parentElement as HTMLElement;
    expect(within(previews).getByRole('link', { name: 'Install Docker' })).toHaveAttribute('href', '/courses/docker/lessons/s1l1');

    expect(screen.queryByRole('list', { name: 'Modules' })).not.toBeInTheDocument();
    expect(screen.queryByText('Containers in depth')).not.toBeInTheDocument();
    expect(screen.queryByText('Final project')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Start learning/ })).not.toBeInTheDocument();
    const requested = fetchMock.mock.calls.map(([input]) => String(input));
    expect(requested.some((url) => url.startsWith('/api/courses/docker'))).toBe(false);
  });

  it('shows "Course not found" with no module content when the course has no preview', async () => {
    fetchMock.mockImplementation((input: string) => {
      const url = String(input);
      if (url.startsWith('/api/learning/courses/docker')) return Promise.resolve(json({ error: 'payment_required' }, 402));
      if (url.startsWith('/api/me/courses')) return Promise.resolve(json({ courses: [], previews: [] }));
      return Promise.resolve(json({ error: 'unexpected' }, 500));
    });
    renderOutline();

    expect(await screen.findByRole('heading', { name: 'Course not found' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Preview lessons' })).not.toBeInTheDocument();
    expect(screen.queryByText('Containers in depth')).not.toBeInTheDocument();
  });

  it('shows the modules to a learner with access', async () => {
    fetchMock.mockImplementation((input: string) => {
      const url = String(input);
      if (url.startsWith('/api/learning/courses/docker')) {
        return Promise.resolve(json({ progress: 0, completed_lesson_ids: [], saved: false, completed_on: null }));
      }
      if (url.startsWith('/api/courses/docker')) return Promise.resolve(json(COURSE_DETAIL));
      if (url.startsWith('/api/learning/courses')) return Promise.resolve(json({ courses: [] }));
      return Promise.resolve(json({ error: 'unexpected' }, 500));
    });
    renderOutline();

    const modules = await screen.findByRole('list', { name: 'Modules' });
    expect(within(modules).getByRole('heading', { name: 'Containers in depth' })).toBeInTheDocument();
    expect(within(modules).getByRole('link', { name: 'Open capstone →' })).toHaveAttribute('href', '/courses/docker/capstone');
    expect(screen.queryByRole('heading', { name: 'Practice exam' })).not.toBeInTheDocument();
    expect(screen.queryByText('This course has no sandbox labs.')).not.toBeInTheDocument();
  });

  it('shows the practice exam card and sandbox note from current-run detail fields', async () => {
    fetchMock.mockImplementation((input: string) => {
      const url = String(input);
      if (url.startsWith('/api/learning/courses/docker')) {
        return Promise.resolve(json({ progress: 0, completed_lesson_ids: [], saved: false, completed_on: null }));
      }
      if (url.startsWith('/api/courses/docker/practice-exam/runs')) {
        return Promise.resolve(
          json({
            run_id: 'exam-1',
            status: 'open',
            question_count: 1,
            pass_mark: 0.75,
            questions: [
              {
                id: 'q1',
                type: 'multiple_choice',
                select: 'single',
                prompt: 'What is containerization?',
                code: null,
                options: [{ id: 'a', text: 'Packaging an app with its dependencies' }],
              },
            ],
          }),
        );
      }
      if (url.startsWith('/api/courses/docker')) {
        return Promise.resolve(
          json({
            ...COURSE_DETAIL,
            current_run_sandbox_labs: false,
            current_run_certification: true,
            exam_settings: { question_count: 20, pass_mark: 0.75 },
          }),
        );
      }
      if (url.startsWith('/api/learning/courses')) return Promise.resolve(json({ courses: [] }));
      return Promise.resolve(json({ error: 'unexpected' }, 500));
    });
    renderOutline();

    expect(await screen.findByRole('heading', { name: 'Practice exam' })).toBeInTheDocument();
    expect(screen.getByText('20')).toBeInTheDocument();
    expect(screen.getByText('75%')).toBeInTheDocument();
    expect(screen.queryByText(/time limit/i)).not.toBeInTheDocument();
    expect(screen.getByText('This course has no sandbox labs.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Start practice exam' }));
    expect(await screen.findByText('What is containerization?')).toBeInTheDocument();
  });
});
