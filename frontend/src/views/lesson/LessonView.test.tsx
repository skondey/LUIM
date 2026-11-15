import { render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { quizPathForSeason } from '../../courses/quiz';
import { sandboxPathForLesson, shotlistPathForLesson } from '../../courses/sandbox';
import { ToastProvider } from '../../shell/ToastProvider';
import LessonView from './LessonView';

const LESSON_ID = 's1l1';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

/** A one-lesson course whose files are `assets`, as `GET /api/courses/{slug}` lists them. */
function courseWith(assets: string[]) {
  return {
    course: {
      slug: 'docker',
      title: 'Docker',
      seasons: [{ number: 1, title: 'Containers', lessons: [{ id: LESSON_ID, title: 'Install Docker' }] }],
      capstone: null,
    },
    assets: assets.map((path) => ({ key: `courses/docker/${path}`, path })),
    lesson_availability: {},
  };
}

function renderLesson() {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={[`/courses/docker/lessons/${LESSON_ID}`]}>
        <Routes>
          <Route path="/courses/:slug/lessons/:lessonId" element={<LessonView />} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>,
  );
}

function tabsOf(root: HTMLElement): string[] {
  return within(root)
    .getAllByRole('tab')
    .map((tab) => tab.textContent ?? '');
}

describe('LessonView tabs', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function serveCourse(assets: string[]) {
    fetchMock.mockImplementation((input: string) => {
      const url = String(input);
      if (url.startsWith('/api/learning/courses/docker')) {
        return Promise.resolve(json({ progress: 0, completed_lesson_ids: [], saved: false, completed_on: null }));
      }
      if (url.startsWith('/api/courses/docker')) return Promise.resolve(json(courseWith(assets)));
      return Promise.resolve(json({ error: 'unexpected' }, 500));
    });
  }

  it('shows only the Lesson tab when the lesson has no demo, lab or quiz', async () => {
    serveCourse([`videos/${LESSON_ID}.mp4`]);
    renderLesson();
    const tablist = await screen.findByRole('tablist', { name: 'Lesson sections' });
    expect(tabsOf(tablist)).toEqual(['Lesson']);
  });

  it('shows the Demo, Lab and Check knowledge tabs for the content the lesson has', async () => {
    serveCourse([shotlistPathForLesson(LESSON_ID), sandboxPathForLesson(LESSON_ID), quizPathForSeason(1)]);
    renderLesson();
    const tablist = await screen.findByRole('tablist', { name: 'Lesson sections' });
    expect(tabsOf(tablist)).toEqual(['Lesson', 'Demo', 'Lab', 'Check knowledge']);
  });

  it('hides the Lab tab when only the season quiz exists', async () => {
    serveCourse([quizPathForSeason(1)]);
    renderLesson();
    const tablist = await screen.findByRole('tablist', { name: 'Lesson sections' });
    expect(tabsOf(tablist)).toEqual(['Lesson', 'Check knowledge']);
  });
});
