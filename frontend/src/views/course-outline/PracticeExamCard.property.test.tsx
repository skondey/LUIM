// Feature: luim-advisor-and-course-creation, Property 20: Outline visibility and card content
import { render, waitFor, within } from '@testing-library/react';
import fc from 'fast-check';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '../../shell/ToastProvider';
import CourseOutlineView from './CourseOutlineView';

const RUNS = { numRuns: 100 };
const LONG = 120_000;
const QUESTION_PROMPT = 'What is the hidden practice-exam question?';
const ANSWER_OPTION = 'The hidden answer option';

const COURSE = {
  slug: 'property-course',
  title: 'Property course',
  seasons: [{ number: 1, title: 'Foundations', lessons: [{ id: 's1l1', title: 'First lesson' }] }],
  capstone: null,
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

function renderOutline() {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/courses/property-course']}>
        <Routes>
          <Route path="/courses/:slug" element={<CourseOutlineView />} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>,
  );
}

describe('Property 20: outline visibility and card content', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  /** **Validates: Requirements 7.1, 7.2, 7.3, 7.4, 8.1, 8.2** */
  it('shows only the configured outline additions and keeps exam answers out of the card', async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.boolean(),
        fc.integer({ min: 1, max: 100 }),
        fc.integer({ min: 0, max: 100 }),
        fc.constantFrom<boolean | null>(true, false, null),
        async (certification, questionCount, passPercent, currentRunSandboxLabs) => {
          const examSettings = certification ? { question_count: questionCount, pass_mark: passPercent / 100 } : null;
          const detail = {
            course: COURSE,
            assets: [],
            current_run_certification: certification,
            current_run_sandbox_labs: currentRunSandboxLabs,
            exam_settings: examSettings,
            // These fields model content that must never appear on the outline card.
            question_prompt: QUESTION_PROMPT,
            answer_option: ANSWER_OPTION,
          };

          fetchMock.mockImplementation((input: string) => {
            const url = String(input);
            if (url.startsWith('/api/learning/courses/property-course')) {
              return Promise.resolve(json({ progress: 0, completed_lesson_ids: [], saved: false, completed_on: null }));
            }
            if (url.startsWith('/api/courses/property-course')) return Promise.resolve(json(detail));
            if (url.startsWith('/api/learning/courses')) return Promise.resolve(json({ courses: [] }));
            return Promise.resolve(json({ error: 'unexpected' }, 500));
          });

          const { container, unmount } = renderOutline();
          try {
            await waitFor(() => expect(container.querySelector('[aria-label="Modules"]')).not.toBeNull());

            const cardHeading = within(container).queryByRole('heading', { name: 'Practice exam' });
            expect(cardHeading !== null).toBe(certification);

            if (certification) {
              const card = cardHeading?.closest('section');
              expect(card).not.toBeNull();
              expect(within(card as HTMLElement).getByText(String(questionCount))).toBeInTheDocument();
              expect(within(card as HTMLElement).getByText(`${passPercent}%`)).toBeInTheDocument();
              expect(within(card as HTMLElement).queryByText(/time limit/i)).not.toBeInTheDocument();
            }

            expect(container.textContent).not.toContain(QUESTION_PROMPT);
            expect(container.textContent).not.toContain(ANSWER_OPTION);
            expect(container.textContent).not.toMatch(/time limit|minutes? remaining|countdown/i);

            const note = within(container).queryByText('This course has no sandbox labs.');
            expect(note !== null).toBe(currentRunSandboxLabs === false);
            if (currentRunSandboxLabs === null) {
              expect(note).not.toBeInTheDocument();
            }
          } finally {
            unmount();
          }
        },
      ),
      RUNS,
    );
  }, LONG);
});
