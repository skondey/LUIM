// Feature: luim-rebrand-and-custom-branding, Property 31: Optional content hiding
import { render, waitFor } from '@testing-library/react';
import fc from 'fast-check';
import type { ReactElement } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { quizPathForSeason } from '../courses/quiz';
import { sandboxPathForLesson, shotlistPathForLesson } from '../courses/sandbox';
import { BrandingContext, contextFrom, type BrandingContextValue } from '../branding/brandingContext';
import { type BrandingSnapshot } from '../branding/snapshot';
import Footer from '../shell/Footer';
import { ShellContext, type ShellValue } from '../shell/shellContext';
import { ToastProvider } from '../shell/ToastProvider';
import CourseAccessDenied from './course-outline/CourseAccessDenied';
import CourseOutlineView from './course-outline/CourseOutlineView';
import CreateView from './create/CreateView';
import ExploreView from './explore/ExploreView';
import HeroPanel from './home/HeroPanel';
import HomeView from './home/HomeView';
import QuoteCard from './home/QuoteCard';
import { LessonTabs } from './lesson/LessonPanels';
import { visibleTabs } from './lesson/lessonTabs';
import { CONTENT_LABELS, type ContentType, type LessonContent } from './shared/courseModel';

const RUNS = { numRuns: 100 };
const LONG = 120_000;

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

/** The branding context for a set of presented values. Only the named values are present. */
function brandingFor(values: Record<string, unknown>): BrandingContextValue {
  const snapshot: BrandingSnapshot = {
    values,
    sources: {},
    locked_fields: [],
    replaced_colour_fields: [],
    version: 1,
    default_version: '',
  };
  return contextFrom(snapshot, 'ready', actions);
}

function withBranding(values: Record<string, unknown>, ui: ReactElement, path = '/') {
  return (
    <BrandingContext.Provider value={brandingFor(values)}>
      <ShellContext.Provider value={shell}>
        <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
      </ShellContext.Provider>
    </BrandingContext.Provider>
  );
}

// ------------------------------------------------------------ generators

const text = (maxLength: number) => fc.string({ maxLength });
const nonEmptyText = (maxLength: number) => fc.string({ minLength: 1, maxLength });
/** A valid colour: `#` and six hexadecimal digits. */
const colour = fc.hexaString({ minLength: 6, maxLength: 6 }).map((hex) => `#${hex}`);

/** Inspiration_Topics, up to the registry limit of 12. */
const topicsArb = fc.array(
  fc.record({ label: nonEmptyText(40), glyph: fc.constant('*'), tint: colour }),
  { maxLength: 12 },
);

/** Plain values for the topic-list checks: the labels in order. */
const labelsOf = (topics: readonly { label: string }[]) => topics.map((topic) => topic.label);

/** Labels of the idea cards under `root`, in document order. */
function ideaLabels(root: Element): (string | null)[] {
  return Array.from(root.querySelectorAll('li button')).map((button) => button.querySelector('span.font-semibold')?.textContent ?? null);
}

// ------------------------------------------------------------ branding fields

describe('Property 31: optional content hiding', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    // Pending requests keep the course lists in their loading state, which shows no content.
    fetchMock.mockImplementation(() => new Promise<Response>(() => undefined));
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  /** **Validates: Requirements 7.3** */
  it('shows the Footer Tagline and Footer_Text only when they are not empty', () => {
    fc.assert(
      fc.property(text(80), text(120), (tagline, footerText) => {
        const values = { product_name: 'Acme Learning', tagline, footer_text: footerText };
        const { container, unmount } = render(withBranding(values, <Footer />));
        try {
          const row = container.querySelector('footer > div');
          expect(row).not.toBeNull();
          const expected = ['Acme Learning', tagline, footerText].filter((part, index) => index === 0 || part !== '');
          expect(Array.from(row?.children ?? []).map((child) => child.textContent)).toEqual(expected);
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  });

  /** **Validates: Requirements 9.2, 9.8** */
  it('shows one chip per hero feature in order and hides each empty hero text', () => {
    fc.assert(
      fc.property(
        text(40),
        text(40),
        text(40),
        text(200),
        fc.array(nonEmptyText(40), { maxLength: 4 }),
        (eyebrow, headline, highlight, lead, features) => {
          const values = {
            hero_eyebrow: eyebrow,
            hero_headline: headline,
            hero_highlight: highlight,
            hero_lead: lead,
            hero_features: features,
          };
          const { container, unmount } = render(withBranding(values, <HeroPanel />));
          try {
            const section = container.querySelector('section[aria-label="Overview"]');
            expect(section).not.toBeNull();
            const root = section as Element;

            expect(root.querySelector('.eyebrow')?.textContent ?? '').toBe(eyebrow);
            expect(root.querySelector('.hero-lead')?.textContent ?? '').toBe(lead);
            expect(root.querySelector('.eyebrow') === null).toBe(eyebrow === '');
            expect(root.querySelector('.hero-lead') === null).toBe(lead === '');

            const title = root.querySelector('h2');
            expect(title === null).toBe(headline === '' && highlight === '');
            if (title !== null) {
              const parts = Array.from(title.querySelectorAll(':scope > span')).map((span) => span.textContent);
              expect(parts).toEqual([headline, highlight].filter((part) => part !== ''));
            }

            const chips = Array.from(root.querySelectorAll('ul[aria-label="Highlights"] > li'));
            expect(chips).toHaveLength(features.length);
            chips.forEach((chip, index) => {
              expect(chip.textContent?.endsWith(features[index])).toBe(true);
            });
          } finally {
            unmount();
          }
        },
      ),
      RUNS,
    );
  });

  /** **Validates: Requirements 9.8** */
  it('hides the quote card when the quote is empty, and the attribution alone when it is empty', () => {
    fc.assert(
      fc.property(text(280), text(80), (quote, attribution) => {
        const { container, unmount } = render(
          withBranding({ quote_text: quote, quote_attribution: attribution }, <QuoteCard />),
        );
        try {
          const figure = container.querySelector('figure');
          if (quote === '') {
            expect(figure).toBeNull();
            return;
          }
          expect(figure).not.toBeNull();
          expect(figure?.querySelector('blockquote')?.textContent).toContain(quote);
          const caption = figure?.querySelector('figcaption') ?? null;
          expect(caption === null).toBe(attribution === '');
          if (caption !== null) expect(caption.textContent).toBe(attribution);
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  });

  /** **Validates: Requirements 9.4** */
  it('shows the first min(4, n) Inspiration_Topics in order on Home', () => {
    fc.assert(
      fc.property(topicsArb, (topics) => {
        const { container, unmount } = render(
          withBranding({ inspiration_topics: topics }, <HomeView />, '/'),
        );
        try {
          const section = container.querySelector('section[aria-labelledby="home-inspiration"]');
          expect(section).not.toBeNull();
          expect(ideaLabels(section as Element)).toEqual(labelsOf(topics.slice(0, 4)));
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, LONG);

  /** **Validates: Requirements 11.1** */
  it('shows the first min(4, n) Inspiration_Topics in order on Create', () => {
    fc.assert(
      fc.property(topicsArb, (topics) => {
        const { container, unmount } = render(
          withBranding({ inspiration_topics: topics }, <CreateView />, '/courses/new'),
        );
        try {
          const ideas = container.querySelector('[aria-labelledby$="-ideas"]');
          expect(ideas === null).toBe(topics.length === 0);
          if (ideas !== null) expect(ideaLabels(ideas)).toEqual(labelsOf(topics.slice(0, 4)));
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, LONG);

  /** **Validates: Requirements 16.1** */
  it('shows every Inspiration_Topic in order on Explore, and hides the topic panel when there are none', () => {
    fc.assert(
      fc.property(topicsArb, (topics) => {
        const { container, unmount } = render(
          withBranding({ inspiration_topics: topics }, <ExploreView />, '/catalogue'),
        );
        try {
          const ideas = container.querySelector('[aria-labelledby$="-ideas"]');
          expect(ideas === null).toBe(topics.length === 0);
          if (ideas !== null) expect(ideaLabels(ideas)).toEqual(labelsOf(topics));
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, LONG);

  // ------------------------------------------------------------ course content

  /** **Validates: Requirements 13.3, 14.6** */
  it('renders only the lesson tabs whose content the lesson has, and no others', () => {
    const contentArb: fc.Arbitrary<LessonContent> = fc.record({
      video: fc.option(fc.constant('videos/s01l01.mp4'), { nil: null }),
      demo: fc.boolean(),
      lab: fc.boolean(),
      quiz: fc.boolean(),
    });
    fc.assert(
      fc.property(contentArb, (content) => {
        const tabs = visibleTabs(content);
        const { container, unmount } = render(
          <LessonTabs idPrefix="p" tabs={tabs} selected="lesson" onSelect={() => undefined} />,
        );
        try {
          const rendered = Array.from(container.querySelectorAll('[role="tab"]')).map((tab) => tab.textContent);
          const expected = [
            'Lesson',
            ...(content.demo ? ['Demo'] : []),
            ...(content.lab ? ['Lab'] : []),
            ...(content.quiz ? ['Check knowledge'] : []),
          ];
          expect(rendered).toEqual(expected);
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  });

  /** **Validates: Requirements 13.6, 13.8** */
  it('shows preview lesson links only when the course has preview lessons, and "Course not found" otherwise', async () => {
    await fc.assert(
      fc.asyncProperty(fc.boolean(), fc.integer({ min: 0, max: 4 }), async (hasPreview, lessonCount) => {
        const lessonIds = Array.from({ length: lessonCount }, (_, index) => `s1l${index + 1}`);
        const previews = hasPreview
          ? [
              {
                slug: 'docker',
                title: 'Docker',
                lesson_ids: lessonIds,
                lessons: lessonIds.map((id) => ({ id, title: `Lesson ${id}` })),
              },
            ]
          : [];
        fetchMock.mockResolvedValue(json({ courses: [], previews }));
        const { container, unmount } = render(
          withBranding({}, <CourseAccessDenied slug="docker" redirect={null} />, '/courses/docker'),
        );
        try {
          await waitFor(() => expect(container.querySelector('h1')).not.toBeNull());
          const lessonLinks = container.querySelectorAll('a[href^="/courses/docker/lessons/"]');
          const shown = hasPreview && lessonCount > 0;
          expect(lessonLinks).toHaveLength(shown ? lessonCount : 0);
          expect(container.querySelector('#course-previews') !== null).toBe(shown);
          expect(container.querySelector('#course-not-found') !== null).toBe(!shown);
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, LONG);

  /** **Validates: Requirements 13.1, 13.4, 13.5** */
  it('shows modules, the capstone and content labels only for the content the course has', async () => {
    const lessonArb = fc.record({ video: fc.boolean(), demo: fc.boolean(), lab: fc.boolean() });
    const seasonArb = fc.record({ lessons: fc.array(lessonArb, { minLength: 1, maxLength: 2 }), quiz: fc.boolean() });
    const courseArb = fc.record({ seasons: fc.array(seasonArb, { maxLength: 3 }), capstone: fc.boolean() });

    await fc.assert(
      fc.asyncProperty(courseArb, async (spec) => {
        const seasons = spec.seasons.map((season, seasonIndex) => ({
          number: seasonIndex + 1,
          title: `Season ${seasonIndex + 1}`,
          lessons: season.lessons.map((_, lessonIndex) => ({
            id: `s${seasonIndex + 1}l${lessonIndex + 1}`,
            title: `Lesson ${seasonIndex + 1}.${lessonIndex + 1}`,
          })),
        }));
        const assetPaths: string[] = [];
        spec.seasons.forEach((season, seasonIndex) => {
          season.lessons.forEach((lesson, lessonIndex) => {
            const id = `s${seasonIndex + 1}l${lessonIndex + 1}`;
            if (lesson.video) assetPaths.push(`videos/${id}.mp4`);
            if (lesson.demo) assetPaths.push(shotlistPathForLesson(id));
            if (lesson.lab) assetPaths.push(sandboxPathForLesson(id));
          });
          if (season.quiz) assetPaths.push(quizPathForSeason(seasonIndex + 1));
        });
        const detail = {
          course: { slug: 'docker', title: 'Docker', seasons, capstone: spec.capstone ? { title: 'Final project' } : null },
          assets: assetPaths.map((path) => ({ key: `courses/docker/${path}`, path })),
          lesson_availability: {},
        };
        fetchMock.mockImplementation(async (input: string) => {
          const url = String(input);
          if (url.startsWith('/api/learning/courses/docker')) {
            return json({ progress: 0, completed_lesson_ids: [], saved: false, completed_on: null });
          }
          if (url.startsWith('/api/courses/docker')) return json(detail);
          if (url.startsWith('/api/learning/courses')) return json({ courses: [] });
          return json({ error: 'not_found' }, 404);
        });

        const { container, unmount } = render(
          withBranding(
            {},
            <ToastProvider>
              <Routes>
                <Route path="/courses/:slug" element={<CourseOutlineView />} />
              </Routes>
            </ToastProvider>,
            '/courses/docker',
          ),
        );
        try {
          await waitFor(() => expect(container.querySelector('ol[aria-label="Modules"]')).not.toBeNull());
          const modules = Array.from(container.querySelector('ol[aria-label="Modules"]')?.children ?? []);
          expect(modules).toHaveLength(spec.seasons.length + (spec.capstone ? 1 : 0));
          expect(container.querySelector('a[href="/courses/docker/capstone"]') !== null).toBe(spec.capstone);

          spec.seasons.forEach((season, seasonIndex) => {
            const found: Record<ContentType, boolean> = {
              videos: season.lessons.some((lesson) => lesson.video),
              demos: season.lessons.some((lesson) => lesson.demo),
              labs: season.lessons.some((lesson) => lesson.lab),
              quiz: season.quiz,
            };
            const typeText = modules[seasonIndex]?.querySelector('p')?.textContent ?? '';
            for (const type of Object.keys(CONTENT_LABELS) as ContentType[]) {
              expect(typeText.includes(CONTENT_LABELS[type])).toBe(found[type]);
            }
          });

          const totalLessons = spec.seasons.reduce((sum, season) => sum + season.lessons.length, 0);
          const start = Array.from(container.querySelectorAll('button')).find((button) =>
            button.textContent?.startsWith('Start learning'),
          );
          expect(start?.disabled).toBe(totalLessons === 0);
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, LONG);
});
