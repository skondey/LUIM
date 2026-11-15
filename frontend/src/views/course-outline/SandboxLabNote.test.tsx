import axe from 'axe-core';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '../../shell/ToastProvider';
import CourseOutlineView from './CourseOutlineView';
import SandboxLabNote, { SANDBOX_LAB_NOTE_TEXT } from './SandboxLabNote';

const COURSE = {
  slug: 'sandbox-course',
  title: 'Sandbox course',
  seasons: [{ number: 1, title: 'Foundations', lessons: [{ id: 's1l1', title: 'First lesson' }] }],
  capstone: null,
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

function renderOutline(currentRunSandboxLabs?: boolean) {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.startsWith('/api/learning/courses/sandbox-course')) {
      return Promise.resolve(json({ progress: 0, completed_lesson_ids: [], saved: false, completed_on: null }));
    }
    if (url.startsWith('/api/courses/sandbox-course')) {
      return Promise.resolve(
        json({
          course: COURSE,
          assets: [],
          lesson_availability: {},
          ...(currentRunSandboxLabs === undefined ? {} : { current_run_sandbox_labs: currentRunSandboxLabs }),
        }),
      );
    }
    if (url.startsWith('/api/learning/courses?')) return Promise.resolve(json({ courses: [] }));
    return Promise.resolve(json({ error: 'unexpected' }, 500));
  });
  vi.stubGlobal('fetch', fetchMock);

  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/courses/sandbox-course']}>
        <Routes>
          <Route path="/courses/:slug" element={<CourseOutlineView />} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>,
  );
}

describe('SandboxLabNote', () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders the note as plain, accessible text with the existing muted semantic classes', async () => {
    const { container } = render(<SandboxLabNote />);

    const note = screen.getByText(SANDBOX_LAB_NOTE_TEXT);
    expect(note.tagName).toBe('P');
    expect(note).toHaveClass('text-sm', 'text-muted');
    expect(note).toHaveTextContent(SANDBOX_LAB_NOTE_TEXT);
    expect(note).not.toHaveAttribute('role');
    expect(note).not.toHaveAttribute('aria-live');
    expect(container.textContent).not.toMatch(/later|future|coming|will be added|will appear/i);

    const results = await axe.run(note);
    expect(results.violations).toEqual([]);
  });

  it.each([
    ['sandbox labs on', true, false],
    ['labs on with sandboxes off', false, true],
    ['labs off', false, true],
    ['no Current_Run', undefined, false],
  ] as const)('shows the note correctly when %s', async (_caseName, currentRunSandboxLabs, visible) => {
    renderOutline(currentRunSandboxLabs);

    await waitFor(() => expect(screen.getByRole('list', { name: 'Modules' })).toBeInTheDocument());

    const note = screen.queryByText(SANDBOX_LAB_NOTE_TEXT);
    expect(note !== null).toBe(visible);
  });
});
