import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import NewCoursePage from './NewCoursePage';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const PROFILES = [
  { id: 'p1', name: 'kondeysvoice', status: 'active', version: 1 },
  { id: 'p2', name: 'oldvoice', status: 'revoked', version: 1 },
];
const LIBRARY = [
  { id: 'AbCdEfGh1234', name: 'Rachel', category: 'premade', preview_url: 'https://cdn.example/rachel.mp3' },
  { id: 'ZyXwVuTs9876', name: 'Adam', category: 'cloned', preview_url: null },
];
const RUN = { run_id: 'run-1', status: 'queued', mode: 'review', status_url: '/s', events_url: '/e' };

interface Api {
  library?: Response;
  generate?: Response;
}

const calls: { url: string; method: string; body: Record<string, unknown> | undefined }[] = [];

/** Answers the endpoints the form reads. Every other path is a 404. */
function stubApi({ library = res(200, LIBRARY), generate = res(202, RUN) }: Api = {}) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (url === '/api/auth/refresh') return res(401, { error: 'unauthenticated', message: 'Sign in.' });
    if (url === '/api/voices') return res(200, PROFILES);
    if (url === '/api/voice/provider-voices') return library;
    if (url === '/api/courses/generate' && method === 'POST') return generate;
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

const generateBody = () => calls.find((c) => c.url === '/api/courses/generate')?.body;

/** Types the program name, which is the only required field. */
function typeProgram(text = 'Docker for DevOps') {
  fireEvent.change(screen.getByRole('textbox', { name: 'Program' }), { target: { value: text } });
}

/** Picks the library narrator and waits until its voices are listed. */
async function chooseLibrary() {
  fireEvent.click(screen.getByRole('radio', { name: /A voice from the library/ }));
  await screen.findByRole('option', { name: 'Rachel (premade)' });
  return screen.getByLabelText('Library voice');
}

describe('NewCoursePage course options', () => {
  beforeEach(() => {
    calls.length = 0;
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('starts with Luim as narrator, animation and certification off, and sandbox labs on', () => {
    stubApi();
    renderPage();

    expect(screen.getByRole('radio', { name: /Let Luim choose/ })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: /Animated lessons for children's courses/ })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: /Certification preparation/ })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: /Include hands-on sandbox labs/ })).toBeChecked();
    expect(screen.queryByLabelText('Voice profile')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Library voice')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Certification exam name (optional)')).not.toBeInTheDocument();
  });

  it('shows the profile select only for One of my voice profiles, with the active profiles', async () => {
    stubApi();
    renderPage();

    fireEvent.click(screen.getByRole('radio', { name: /One of my voice profiles/ }));
    const select = await screen.findByLabelText('Voice profile');
    expect(within(select).getAllByRole('option').map((o) => o.textContent)).toEqual([
      'Choose a voice profile',
      'kondeysvoice',
    ]);
    expect(screen.queryByLabelText('Library voice')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('radio', { name: /Let Luim choose/ }));
    expect(screen.queryByLabelText('Voice profile')).not.toBeInTheDocument();
  });

  it('lists the library voices, plays the preview of the chosen voice and names the linking step', async () => {
    stubApi();
    renderPage();

    const select = await chooseLibrary();
    expect(within(select).getAllByRole('option').map((o) => o.textContent)).toEqual([
      'Choose a library voice',
      'Rachel (premade)',
      'Adam (cloned)',
    ]);
    expect(screen.queryByLabelText(/Preview of/)).not.toBeInTheDocument();

    fireEvent.change(select, { target: { value: 'AbCdEfGh1234' } });
    expect(screen.getByLabelText('Preview of Rachel')).toHaveAttribute('src', 'https://cdn.example/rachel.mp3');
    expect(screen.getByRole('link', { name: 'voice profiles' })).toHaveAttribute('href', '/profiles');
    expect(screen.getByRole('link', { name: 'enroll a voice' })).toHaveAttribute('href', '/enroll');
  });

  it('shows the server message when the library cannot load and keeps the other narrator choices', async () => {
    stubApi({
      library: res(503, { error: 'service_unavailable', message: 'ElevenLabs is unavailable: ELEVENLABS_API_KEY is not set.' }),
    });
    renderPage();

    fireEvent.click(screen.getByRole('radio', { name: /A voice from the library/ }));
    expect(await screen.findByText(/ELEVENLABS_API_KEY is not set/)).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /Let Luim choose/ })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /One of my voice profiles/ })).toBeInTheDocument();
  });

  it('sends the course options with the program fields and opens the run', async () => {
    stubApi();
    renderPage();

    typeProgram('Cloud basics for kids');
    fireEvent.click(screen.getByRole('checkbox', { name: /Animated lessons for children's courses/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: /Certification preparation/ }));
    fireEvent.change(await screen.findByLabelText('Certification exam name (optional)'), {
      target: { value: 'AZ-900' },
    });
    fireEvent.click(screen.getByRole('checkbox', { name: /Include hands-on sandbox labs/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Generate program' }));

    expect(await screen.findByText('Run page')).toBeInTheDocument();
    expect(generateBody()).toEqual({
      program: 'Cloud basics for kids',
      level: 'beginner',
      language: 'en',
      mode: 'review',
      include_quizzes: true,
      include_labs: false,
      demo_emphasis: 'demo_heavy',
      visual_style: 'brand_gradient',
      children_animation: true,
      voice: { mode: 'luim' },
      certification: { enabled: true, exam_name: 'AZ-900' },
      labs: false,
      lab_options: { sandboxes: true, demos: true },
    });
  });

  it('sends a library voice as a provider voice choice, not as voice_profile_id', async () => {
    stubApi();
    renderPage();

    typeProgram();
    const select = await chooseLibrary();
    fireEvent.change(select, { target: { value: 'AbCdEfGh1234' } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate program' }));

    await screen.findByText('Run page');
    expect(generateBody()).toMatchObject({
      voice: { mode: 'provider', provider: 'elevenlabs', provider_voice_id: 'AbCdEfGh1234' },
    });
    expect(generateBody()).not.toHaveProperty('voice_profile_id');
  });

  it('asks for a library voice before submitting and does not call the generate endpoint', async () => {
    stubApi();
    renderPage();

    typeProgram();
    await chooseLibrary();
    fireEvent.click(screen.getByRole('button', { name: 'Generate program' }));

    expect(await screen.findByText('Choose a voice from the library.')).toBeInTheDocument();
    expect(calls.some((c) => c.url === '/api/courses/generate')).toBe(false);
  });

  it('shows the 403 ownership hint next to the library voice', async () => {
    stubApi({
      generate: res(403, {
        error: 'forbidden',
        message: 'this ElevenLabs voice is not one of your voice profiles; link it to a profile first',
      }),
    });
    renderPage();

    typeProgram();
    fireEvent.change(await chooseLibrary(), { target: { value: 'AbCdEfGh1234' } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate program' }));

    const hint = await screen.findByText(/not one of your voice profiles/);
    expect(hint).toHaveAttribute('id', 'course-providerVoiceId-error');
    const select = screen.getByLabelText('Library voice');
    expect(select).toHaveAttribute('aria-invalid', 'true');
    expect(select.getAttribute('aria-describedby')).toContain('course-providerVoiceId-error');
  });

  it('shows a 422 field message next to the certification exam name', async () => {
    stubApi({
      generate: res(422, {
        error: 'invalid_input',
        message: 'Some input is not valid.',
        fields: [{ name: 'certification.exam_name', rule: 'string_too_long' }],
      }),
    });
    renderPage();

    typeProgram();
    fireEvent.click(screen.getByRole('checkbox', { name: /Certification preparation/ }));
    fireEvent.change(await screen.findByLabelText('Certification exam name (optional)'), {
      target: { value: 'AZ-900' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Generate program' }));

    const message = await screen.findByText('Some input is not valid. (string too long)');
    expect(message).toHaveAttribute('id', 'course-examName-error');
    await waitFor(() =>
      expect(screen.getByLabelText('Certification exam name (optional)')).toHaveAttribute('aria-invalid', 'true'),
    );
  });
});
