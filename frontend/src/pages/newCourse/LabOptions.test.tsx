import axe from 'axe-core';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import NewCoursePage from '../NewCoursePage';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const RUN = { run_id: 'run-1', status: 'queued', mode: 'review', status_url: '/s', events_url: '/e' };
const calls: { url: string; method: string; body: Record<string, unknown> | undefined }[] = [];

function stubApi() {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (url === '/api/auth/refresh') return res(401, { error: 'unauthenticated', message: 'Sign in.' });
    if (url === '/api/voices') return res(200, []);
    if (url === '/api/voice/provider-voices') return res(200, []);
    if (url === '/api/courses/generate' && method === 'POST') return res(202, RUN);
    return res(404, { error: 'not_found', message: 'Not found.' });
  });
  vi.stubGlobal('fetch', fetchMock);
}

function renderPage() {
  return render(
    <AuthProvider>
      <MemoryRouter initialEntries={['/courses/new']}>
        <Routes>
          <Route path="/courses/new" element={<NewCoursePage />} />
          <Route path="/runs/:id" element={<p>Run page</p>} />
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  );
}

function generateBody() {
  return calls.find((call) => call.url === '/api/courses/generate')?.body;
}

describe('NewCoursePage lab options', () => {
  beforeEach(() => {
    calls.length = 0;
    window.localStorage.clear();
    stubApi();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('keeps Include labs and Include hands-on sandbox labs as one shared state', () => {
    renderPage();

    const includeLabs = screen.getByRole('checkbox', { name: /^Include labs/ });
    const sandboxLabs = screen.getByRole('checkbox', { name: /^Include hands-on sandbox labs/ });
    expect(includeLabs).toBeChecked();
    expect(sandboxLabs).toBeChecked();

    fireEvent.click(includeLabs);
    expect(includeLabs).not.toBeChecked();
    expect(sandboxLabs).not.toBeChecked();

    fireEvent.click(sandboxLabs);
    expect(includeLabs).toBeChecked();
    expect(sandboxLabs).toBeChecked();
  });

  it('follows the sandbox toggle for sub-options while keeping them keyboard reachable', () => {
    renderPage();

    const sandboxLabs = screen.getByRole('checkbox', { name: /^Include hands-on sandbox labs/ });
    const suboptions = [
      screen.getByRole('checkbox', { name: /^Sandbox labs/ }),
      screen.getByRole('checkbox', { name: /^Demo recordings/ }),
    ];
    for (const suboption of suboptions) {
      expect(suboption).toBeChecked();
      expect(suboption).not.toBeDisabled();
      expect((suboption as HTMLInputElement).tabIndex).toBe(0);
    }

    fireEvent.click(sandboxLabs);
    for (const suboption of suboptions) {
      expect(suboption).not.toBeChecked();
      expect(suboption).not.toBeDisabled();
      expect(suboption).toHaveAttribute('aria-disabled', 'true');
      expect((suboption as HTMLInputElement).tabIndex).toBe(0);
    }

    fireEvent.click(suboptions[0]);
    expect(suboptions[0]).not.toBeChecked();

    fireEvent.click(sandboxLabs);
    expect(suboptions[0]).toBeChecked();
    expect(suboptions[1]).toBeChecked();
  });

  it('keeps Animated lessons enabled independently of the lab state', () => {
    renderPage();

    const animatedLessons = screen.getByRole('checkbox', { name: /Animated lessons for children's courses/ });
    fireEvent.click(screen.getByRole('checkbox', { name: /^Include labs/ }));

    expect(animatedLessons).toBeEnabled();
    fireEvent.click(animatedLessons);
    expect(animatedLessons).toBeChecked();
  });

  it('sends equal labs and include_labs values with the selected lab options', async () => {
    renderPage();

    fireEvent.change(screen.getByRole('textbox', { name: 'Program' }), {
      target: { value: 'Cloud basics' },
    });
    fireEvent.click(screen.getByRole('checkbox', { name: /^Sandbox labs/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: /^Include labs/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: /Animated lessons for children's courses/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Generate program' }));

    expect(await screen.findByText('Run page')).toBeInTheDocument();
    const body = generateBody();
    expect(body).toMatchObject({
      labs: false,
      include_labs: false,
      lab_options: { sandboxes: false, demos: true },
      children_animation: true,
    });
    expect(body?.labs).toBe(body?.include_labs);
  });

  it('has no axe accessibility violations in the lab controls', async () => {
    renderPage();
    const labGroup = screen.getByRole('group', { name: 'Hands-on labs' });
    const results = await axe.run(labGroup);
    expect(results.violations).toEqual([]);
  });
});
