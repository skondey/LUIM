// Feature: luim-rebrand-and-custom-branding, Property 34: Create view prefill and validation
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import fc from 'fast-check';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { BrandingContext, contextFrom } from '../../branding/brandingContext';
import { type BrandingSnapshot } from '../../branding/snapshot';
import CreateView from './CreateView';

const RUNS = { numRuns: 100 };
const LONG = 120_000;
/** Each run mounts the whole Program_Builder form after the redirect, so the prefill run needs more time. */
const PREFILL_TIMEOUT = 600_000;

const actions = { refresh: async () => undefined, applyEffective: () => false };

// ------------------------------------------------------------ generators

/** A code point that is not white space, so a goal built from it has no leading or trailing blank. */
const contentCodePoint = fc
  .oneof(
    fc.integer({ min: 0x21, max: 0x7e }),
    fc.integer({ min: 0x80, max: 0xd7ff }),
    fc.integer({ min: 0xe000, max: 0x10ffff }),
  )
  .filter((cp) => !/\s/u.test(String.fromCodePoint(cp)));

/** Exactly `length` code points. Astral code points take two UTF-16 units each, so the UTF-16 length can exceed the character count. */
const coreOf = (length: number) =>
  fc.array(contentCodePoint, { minLength: length, maxLength: length }).map((cps) => String.fromCodePoint(...cps));

const padding = fc.constantFrom('', ' ', '\n', '\t  ', '\u3000');

const withPadding = (core: fc.Arbitrary<string>) =>
  fc.tuple(padding, core, padding).map(([before, text, after]) => `${before}${text}${after}`);

/** A goal of 1 to 200 characters after trimming. */
const validGoalArb = withPadding(fc.integer({ min: 1, max: 200 }).chain(coreOf));

/** An empty or white-space-only goal. */
const blankGoalArb = fc.array(fc.constantFrom(' ', '\n', '\t', '\u3000'), { maxLength: 8 }).map((parts) => parts.join(''));

/** A goal longer than 200 characters after trimming. */
const tooLongGoalArb = withPadding(fc.integer({ min: 201, max: 260 }).chain(coreOf));

const invalidGoalArb = fc.oneof(blankGoalArb, tooLongGoalArb);

const levelArb = fc.constantFrom('Beginner', 'Intermediate', 'Advanced');
const lengthArb = fc.constantFrom('', '2', '5', '10', '20');
const styleArb = fc.constantFrom('demo_heavy', 'balanced');

/** Characters after trimming, as a user counts them. */
const characterCount = (text: string) => [...text].length;

/** The validation message the Create view must show for a goal, or `null` when the goal is valid. */
function expectedProblem(goal: string): string | null {
  const trimmed = goal.trim();
  if (trimmed === '') return 'Enter a program name.';
  if (characterCount(trimmed) > 200) return 'Keep the program name under 200 characters.';
  return null;
}

// ------------------------------------------------------------ rendering

function renderCreate(values: Record<string, unknown> = {}) {
  const snapshot: BrandingSnapshot = {
    values,
    sources: {},
    locked_fields: [],
    replaced_colour_fields: [],
    version: 1,
    default_version: '',
  };
  return render(
    <BrandingContext.Provider value={contextFrom(snapshot, 'ready', actions)}>
      <AuthProvider>
        <MemoryRouter initialEntries={['/courses/new']}>
          <Routes>
            <Route path="/courses/new" element={<CreateView />} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </BrandingContext.Provider>,
  );
}

function setGoal(goal: string) {
  fireEvent.change(screen.getByLabelText('Your learning goal'), { target: { value: goal } });
}

function chooseOptions(level: string, length: string, style: string) {
  fireEvent.change(screen.getByLabelText('Learning level'), { target: { value: level } });
  fireEvent.change(screen.getByLabelText('Course length'), { target: { value: length } });
  fireEvent.change(screen.getByLabelText('Learning style'), { target: { value: style } });
}

function submit() {
  fireEvent.click(screen.getByRole('button', { name: /Build my learning path/ }));
}

/** The Program_Builder field values, read from the form controls. */
function builderState(container: HTMLElement) {
  const control = (id: string) =>
    container.querySelector<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>(`#course-${id}`);
  const text = (id: string) => control(id)?.value ?? null;
  const flag = (id: string) => (control(id) as HTMLInputElement | null)?.checked ?? null;
  const picked = (name: string) => container.querySelector<HTMLInputElement>(`input[name="${name}"]:checked`)?.value ?? null;
  return {
    program: text('program'),
    level: text('level'),
    language: text('language'),
    hours: text('hours'),
    mode: picked('mode'),
    demoEmphasis: picked('demoEmphasis'),
    visualStyle: picked('visualStyle'),
    // The narrator choice is shown by default; the profile and library selects only when chosen.
    voiceMode: picked('voiceMode'),
    costCap: text('costCap'),
    audience: text('audience'),
    goals: text('goals'),
    prerequisites: text('prerequisites'),
    focusTopics: text('focusTopics'),
    excludeTopics: text('excludeTopics'),
    includeQuizzes: flag('includeQuizzes'),
    includeLabs: flag('includeLabs'),
    childrenAnimation: flag('childrenAnimation'),
    certification: flag('certification'),
    sandboxLabs: flag('sandboxLabs'),
  };
}

/** Every Program_Builder field at its existing default (Req 11.5). The prefilled fields are added on top. */
const builderDefaults = {
  language: 'en',
  mode: 'review',
  visualStyle: 'brand_gradient',
  voiceMode: 'luim',
  costCap: '',
  audience: '',
  goals: '',
  prerequisites: '',
  focusTopics: '',
  excludeTopics: '',
  includeQuizzes: true,
  includeLabs: true,
  childrenAnimation: false,
  certification: false,
  sandboxLabs: true,
};

describe('Property 34: Create view prefill and validation', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    // The auth session and the voice list load in the background. A pending request keeps them quiet.
    fetchMock.mockImplementation(() => new Promise<Response>(() => undefined));
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  /** **Validates: Requirements 9.11, 11.5** */
  it('opens the Program_Builder with the trimmed goal, the chosen level, length and style, and every other field at its default', async () => {
    await fc.assert(
      fc.asyncProperty(validGoalArb, levelArb, lengthArb, styleArb, async (goal, level, length, style) => {
        const { container, unmount } = renderCreate();
        try {
          setGoal(goal);
          chooseOptions(level, length, style);
          submit();
          await waitFor(() => expect(container.querySelector('#course-program')).not.toBeNull());
          expect(builderState(container)).toEqual({
            ...builderDefaults,
            program: goal.trim(),
            level,
            hours: length,
            demoEmphasis: style,
          });
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, PREFILL_TIMEOUT);

  /** **Validates: Requirements 11.8, 11.11** */
  it('shows the Program_Builder message for an empty or over-long goal, keeps the entered values and stays on the Create view', async () => {
    await fc.assert(
      fc.asyncProperty(invalidGoalArb, levelArb, lengthArb, styleArb, async (goal, level, length, style) => {
        const message = expectedProblem(goal);
        expect(message).not.toBeNull();
        const { container, unmount } = renderCreate();
        try {
          setGoal(goal);
          chooseOptions(level, length, style);
          submit();

          expect(screen.getByRole('alert').textContent).toBe(message);
          expect(screen.getByLabelText('Your learning goal')).toHaveValue(goal);
          expect(screen.getByLabelText('Learning level')).toHaveValue(level);
          expect(screen.getByLabelText('Course length')).toHaveValue(length);
          expect(screen.getByLabelText('Learning style')).toHaveValue(style);
          expect(container.querySelector('#course-program')).toBeNull();
          expect(screen.getByRole('heading', { level: 1, name: 'Start with curiosity' })).toBeInTheDocument();
        } finally {
          unmount();
        }
      }),
      RUNS,
    );
  }, LONG);

  /** **Validates: Requirements 11.7** */
  it('replaces only the goal text when an Inspiration_Topic is chosen, and leaves the selects as they are', async () => {
    const labelArb = fc.string({ minLength: 1, maxLength: 40 }).filter((label) => label.trim() !== '');
    await fc.assert(
      fc.asyncProperty(
        fc.array(labelArb, { minLength: 1, maxLength: 6 }),
        fc.nat(),
        fc.string({ maxLength: 40 }),
        levelArb,
        lengthArb,
        styleArb,
        async (labels, pick, typed, level, length, style) => {
          const topics = labels.map((label) => ({ label, glyph: '*', tint: null }));
          const { container, unmount } = renderCreate({ inspiration_topics: topics });
          try {
            setGoal(typed);
            chooseOptions(level, length, style);

            // Home and Create show the first four topics (Req 11.1).
            const shown = Math.min(4, topics.length);
            const cards = container.querySelectorAll<HTMLButtonElement>('section[aria-labelledby$="-ideas"] li button');
            expect(cards).toHaveLength(shown);

            const index = pick % shown;
            fireEvent.click(cards[index]);

            expect(screen.getByLabelText('Your learning goal')).toHaveValue(topics[index].label);
            expect(screen.getByLabelText('Learning level')).toHaveValue(level);
            expect(screen.getByLabelText('Course length')).toHaveValue(length);
            expect(screen.getByLabelText('Learning style')).toHaveValue(style);
          } finally {
            unmount();
          }
        },
      ),
      RUNS,
    );
  }, LONG);
});
