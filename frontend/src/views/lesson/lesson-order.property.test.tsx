// Feature: luim-rebrand-and-custom-branding, Property 33: Lesson tabs and order helpers
import { fireEvent, render, waitFor, within } from '@testing-library/react';
import fc from 'fast-check';
import type { ReactElement } from 'react';
import { MemoryRouter, Route, Routes, useParams } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { CourseDetail } from '../../api/courses';
import { BrandingContext, contextFrom } from '../../branding/brandingContext';
import { quizPathForSeason } from '../../courses/quiz';
import { sandboxPathForLesson, shotlistPathForLesson } from '../../courses/sandbox';
import { ShellContext, type ShellValue } from '../../shell/shellContext';
import { ToastProvider } from '../../shell/ToastProvider';
import CourseOutlineView from '../course-outline/CourseOutlineView';
import { firstLessonFor, nextLessonAfter, type CourseStructure } from '../shared/courseModel';
import { courseHref, lessonHref } from '../shared/paths';
import { LessonTabs } from './LessonPanels';
import LessonView from './LessonView';
import { visibleTabs, type TabItem } from './lessonTabs';

const RUNS = { numRuns: 100 };
const LONG = 120_000;
const SLUG = 'docker';

const actions = { refresh: async () => undefined, applyEffective: () => false };

const shell: ShellValue = {
  status: 'ready',
  email: 'ada@example.com',
  displayName: 'Ada Lovelace',
  displayNameStored: true,
  environment: null,
  allowed: [],
  latestRunId: null,
};

const json = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

function withProviders(ui: ReactElement, path: string) {
  return (
    <BrandingContext.Provider value={contextFrom(null, 'default', actions)}>
      <ShellContext.Provider value={shell}>
        <ToastProvider>
          <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
        </ToastProvider>
      </ShellContext.Provider>
    </BrandingContext.Provider>
  );
}

/** Stands in for the lesson view, so a Start learning click can be read from the rendered lesson id. */
function LessonProbe() {
  const { lessonId = '' } = useParams();
  return <p data-testid="lesson-probe">{lessonId}</p>;
}

// ------------------------------------------------------------ course generator

interface LessonSpec {
  video: boolean;
  demo: boolean;
  lab: boolean;
}

interface SeasonSpec {
  lessons: LessonSpec[];
  quiz: boolean;
}

interface CourseSpec {
  seasons: SeasonSpec[];
  capstone: boolean;
  /** Completion flag per lesson, read in course order. */
  completed: boolean[];
}

const lessonArb = fc.record({ video: fc.boolean(), demo: fc.boolean(), lab: fc.boolean() });
const seasonArb = fc.record({ lessons: fc.array(lessonArb, { maxLength: 3 }), quiz: fc.boolean() });
const courseArb: fc.Arbitrary<CourseSpec> = fc.record({
  seasons: fc.array(seasonArb, { minLength: 1, maxLength: 3 }),
  capstone: fc.boolean(),
  completed: fc.array(fc.boolean(), { maxLength: 9 }),
});

interface LessonRef {
  id: string;
  title: string;
  seasonIndex: number;
  lab: boolean;
  quiz: boolean;
}

interface BuiltCourse {
  course: CourseStructure;
  assets: string[];
  /** Every lesson in course order. */
  refs: LessonRef[];
  completedIds: string[];
  /** Season count the eyebrow shows: content seasons plus the capstone. */
  totalSeasons: number;
}

/** Builds the course structure, asset list and completions that `GET /api/courses/{slug}` and progress return. */
function buildCourse(spec: CourseSpec): BuiltCourse {
  const seasons = spec.seasons.map((season, s) => ({
    number: s + 1,
    title: `Season ${s + 1} title`,
    lessons: season.lessons.map((_, l) => ({ id: `s${s + 1}l${l + 1}`, title: `Lesson ${s + 1}.${l + 1}` })),
  }));
  const course = {
    slug: SLUG,
    title: 'Docker',
    seasons,
    capstone: spec.capstone ? { title: 'Final project' } : null,
  } as unknown as CourseStructure;

  const assets: string[] = [];
  const refs: LessonRef[] = [];
  spec.seasons.forEach((season, s) => {
    season.lessons.forEach((lesson, l) => {
      const id = `s${s + 1}l${l + 1}`;
      refs.push({ id, title: `Lesson ${s + 1}.${l + 1}`, seasonIndex: s, lab: lesson.lab, quiz: season.quiz });
      if (lesson.video) assets.push(`videos/${id}.mp4`);
      if (lesson.demo) assets.push(shotlistPathForLesson(id));
      if (lesson.lab) assets.push(sandboxPathForLesson(id));
    });
    if (season.quiz) assets.push(quizPathForSeason(s + 1));
  });
  const completedIds = refs.filter((_, i) => spec.completed[i] === true).map((ref) => ref.id);
  return {
    course,
    assets,
    refs,
    completedIds,
    totalSeasons: spec.seasons.length + (spec.capstone ? 1 : 0),
  };
}

/** Serves the course to the outline and lesson views. Unknown URLs answer 404. */
function serveCourse(fetchMock: ReturnType<typeof vi.fn>, built: BuiltCourse) {
  fetchMock.mockImplementation(async (input: string) => {
    const url = String(input);
    if (url.startsWith(`/api/learning/courses/${SLUG}`)) {
      return json({ progress: 0, completed_lesson_ids: built.completedIds, saved: false, completed_on: null });
    }
    if (url.startsWith(`/api/courses/${SLUG}`)) {
      const detail: Partial<CourseDetail> = {
        course: built.course,
        assets: built.assets.map((path) => ({ key: `courses/${SLUG}/${path}`, path })),
        lesson_availability: {},
      } as unknown as Partial<CourseDetail>;
      return json(detail);
    }
    if (url.startsWith('/api/learning/courses')) return json({ courses: [] });
    return json({ error: 'not_found' }, 404);
  });
}

/** The tab labels a lesson shows: Lesson, then only the tabs whose content it has. */
function expectedTabLabels(content: { demo: boolean; lab: boolean; quiz: boolean }): string[] {
  return [
    'Lesson',
    ...(content.demo ? ['Demo'] : []),
    ...(content.lab ? ['Lab'] : []),
    ...(content.quiz ? ['Check knowledge'] : []),
  ];
}

const findStartButton = (container: HTMLElement) =>
  Array.from(container.querySelectorAll('button')).find((button) => button.textContent?.startsWith('Start learning'));

describe('Property 33: lesson tabs and order helpers', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  /** **Validates: Requirements 13.3, 14.1, 14.6, 14.9** */
  it('shows Lesson plus the available tabs, keeps only the selected tab in the Tab order, and moves focus one visible tab per key', () => {
    const contentArb = fc.record({
      video: fc.option(fc.constant('videos/s1l1.mp4'), { nil: null }),
      demo: fc.boolean(),
      lab: fc.boolean(),
      quiz: fc.boolean(),
    });
    fc.assert(
      fc.property(contentArb, fc.nat(), fc.array(fc.constantFrom('ArrowRight', 'ArrowLeft', 'Home', 'End'), { maxLength: 8 }), (content, pick, keys) => {
        const tabs: TabItem[] = visibleTabs(content);
        const selected = pick % tabs.length;
        const onSelect = vi.fn();
        const { container, unmount } = render(
          <LessonTabs idPrefix="p" tabs={tabs} selected={tabs[selected].id} onSelect={onSelect} />,
        );
        try {
          const tablist = container.querySelector('[role="tablist"]') as HTMLElement;
          const buttons = within(tablist).getAllByRole('tab');
          expect(buttons.map((button) => button.textContent)).toEqual(expectedTabLabels(content));
          expect(buttons.map((button) => button.tabIndex)).toEqual(buttons.map((_, i) => (i === selected ? 0 : -1)));
          expect(buttons.map((button) => button.getAttribute('aria-selected'))).toEqual(
            buttons.map((_, i) => String(i === selected)),
          );

          const count = buttons.length;
          buttons[selected].focus();
          let at = selected;
          for (const key of keys) {
            fireEvent.keyDown(document.activeElement as HTMLElement, { key });
            if (key === 'ArrowRight') at = (at + 1) % count;
            else if (key === 'ArrowLeft') at = (at - 1 + count) % count;
            else if (key === 'Home') at = 0;
            else at = count - 1;
            expect(document.activeElement).toBe(buttons[at]);
          }
          expect(onSelect).not.toHaveBeenCalled();
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  });

  /** **Validates: Requirements 14.6, 14.10** */
  it('links each lesson to the lesson after it in course order, and to nothing after the last lesson', () => {
    fc.assert(
      fc.property(courseArb, (spec) => {
        const built = buildCourse(spec);
        const completed = new Set(built.completedIds);
        const ids = built.refs.map((ref) => ref.id);
        const startId = ids.find((id) => !completed.has(id)) ?? ids[0] ?? null;
        expect(firstLessonFor(built.course, completed)?.lesson.id ?? null).toBe(startId);
        ids.forEach((id, index) => {
          expect(nextLessonAfter(built.course, id)?.lesson.id ?? null).toBe(ids[index + 1] ?? null);
        });
      }),
      RUNS,
    );
  });

  /** **Validates: Requirements 13.3** */
  it('opens Start learning at the first uncompleted lesson, the first lesson when all are complete, and is disabled with no lesson', async () => {
    await fc.assert(
      fc.asyncProperty(courseArb, async (spec) => {
        const built = buildCourse(spec);
        serveCourse(fetchMock, built);
        const { container, unmount } = render(
          withProviders(
            <Routes>
              <Route path="/courses/:slug" element={<CourseOutlineView />} />
              <Route path="/courses/:slug/lessons/:lessonId" element={<LessonProbe />} />
            </Routes>,
            courseHref(SLUG),
          ),
        );
        try {
          await waitFor(() => expect(findStartButton(container)).toBeDefined());
          const start = findStartButton(container) as HTMLButtonElement;
          const ids = built.refs.map((ref) => ref.id);
          const completed = new Set(built.completedIds);
          const expected = ids.find((id) => !completed.has(id)) ?? ids[0] ?? null;

          expect(start.disabled).toBe(expected === null);
          if (expected !== null) {
            fireEvent.click(start);
            await waitFor(() =>
              expect(container.querySelector('[data-testid="lesson-probe"]')?.textContent).toBe(expected),
            );
          }
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, LONG);

  /** **Validates: Requirements 14.1, 14.6, 14.10** */
  it('shows the season eyebrow, and the next-lesson link when the lesson has no pending lab or quiz', async () => {
    await fc.assert(
      fc.asyncProperty(courseArb, fc.nat(), async (spec, pick) => {
        const base = buildCourse(spec);
        if (base.refs.length === 0) return;
        const index = pick % base.refs.length;
        const ref = base.refs[index];
        const next = base.refs[index + 1] ?? null;
        // The lesson is completed, so the next link depends only on its lab and season quiz.
        const built = { ...base, completedIds: Array.from(new Set([...base.completedIds, ref.id])) };
        serveCourse(fetchMock, built);

        const { container, unmount } = render(
          withProviders(
            <Routes>
              <Route path="/courses/:slug/lessons/:lessonId" element={<LessonView />} />
            </Routes>,
            lessonHref(SLUG, ref.id),
          ),
        );
        try {
          await waitFor(() => expect(container.querySelector('header p.eyebrow')).not.toBeNull());
          expect(container.querySelector('header p.eyebrow')?.textContent).toBe(
            `Season ${ref.seasonIndex + 1} of ${built.totalSeasons}`,
          );

          const link = Array.from(container.querySelectorAll('a')).find(
            (anchor) => anchor.textContent?.startsWith('Next lesson:') || anchor.textContent === 'Back to course overview',
          );
          if (ref.lab || ref.quiz) {
            expect(link).toBeUndefined();
          } else if (next !== null) {
            expect(link?.textContent).toBe(`Next lesson: ${next.title}`);
            expect(link?.getAttribute('href')).toBe(lessonHref(SLUG, next.id));
          } else {
            expect(link?.textContent).toBe('Back to course overview');
            expect(link?.getAttribute('href')).toBe(courseHref(SLUG));
          }
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, LONG);
});
