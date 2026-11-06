import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import NarrationVoiceSection from './NarrationVoiceSection';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const VOICE_URL = '/api/courses/docker/voice';
const INFO = {
  slug: 'docker',
  narrator: { kind: 'stock', provider: 'piper', voice_id: 'en_US-lessac-medium' },
  run_voice_profile_id: null,
  can_edit: true,
  edit_blocked_reason: null,
};
const VOICES = [
  { id: 'p1', name: 'kondeysvoice', version: 1, status: 'active' },
  { id: 'p2', name: 'oldvoice', version: 1, status: 'revoked' },
];
const ESTIMATE = {
  estimate_id: 'est-1',
  voice_profile_id: 'p1',
  voice_name: 'kondeysvoice',
  voice_version: 1,
  provider: 'elevenlabs',
  current_narrator: INFO.narrator,
  characters: 1234,
  elevenlabs_credits: 1234,
  usd: null,
  usd_known: false,
  credit_cap: null,
  within_credit_cap: true,
  lessons: 32,
  lessons_with_scripts: 32,
  lessons_without_scripts: [],
  talk_only_hands_on: { checked: true, lesson_ids: [] },
  expires_at: '2030-01-01T12:00:00+00:00',
};

const fetchMock = vi.fn();

function mount(answers: { estimate?: Response; confirm?: Response } = {}) {
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    if (url === VOICE_URL && method === 'GET') return res(200, INFO);
    if (url === '/api/voices') return res(200, VOICES);
    if (url === VOICE_URL && method === 'POST') {
      const body = JSON.parse(String(init?.body));
      return body.confirm ? (answers.confirm ?? res(404)) : (answers.estimate ?? res(200, ESTIMATE));
    }
    return res(404, { error: 'not_found', message: 'Not found.' });
  });
  render(
    <MemoryRouter>
      <NarrationVoiceSection slug="docker" canEdit />
    </MemoryRouter>,
  );
}

const voicePosts = () =>
  fetchMock.mock.calls
    .filter(([url, init]) => url === VOICE_URL && (init as RequestInit | undefined)?.method === 'POST')
    .map(([, init]) => JSON.parse(String((init as RequestInit).body)));

describe('NarrationVoiceSection', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows the narrator and active voices, estimates first and queues only on confirm', async () => {
    const run = { run_id: 'run-1', status: 'queued', status_url: '/api/runs/run-1', events_url: '', slug: 'docker' };
    mount({ confirm: res(202, run) });

    expect(await screen.findByText('Stock voice: en_US-lessac-medium (piper)')).toBeInTheDocument();
    const select = screen.getByLabelText('New voice');
    expect(within(select).getByRole('option', { name: 'kondeysvoice v1' })).toBeInTheDocument();
    expect(within(select).queryByRole('option', { name: /oldvoice/ })).not.toBeInTheDocument();

    fireEvent.change(select, { target: { value: 'p1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Get estimate' }));

    expect(await screen.findByTestId('estimate-characters')).toHaveTextContent('1,234');
    expect(screen.getByTestId('estimate-credits')).toHaveTextContent('1,234');
    expect(screen.getByText('No price configured')).toBeInTheDocument();
    expect(voicePosts()).toEqual([{ voice_profile_id: 'p1' }]);

    fireEvent.click(screen.getByRole('button', { name: 'Confirm voice change' }));

    const link = await screen.findByRole('link', { name: 'Follow the run' });
    expect(link.getAttribute('href')).toBe('/runs/run-1');
    expect(voicePosts()[1]).toEqual({ voice_profile_id: 'p1', confirm: true, estimate_id: 'est-1' });
  });

  it('asks for a voice before estimating', async () => {
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Get estimate' }));
    expect(screen.getByText('Choose a voice profile.')).toBeInTheDocument();
    expect(voicePosts()).toEqual([]);
  });

  it('shows the owner message inline when the server refuses with 403', async () => {
    mount({ estimate: res(403, { error: 'forbidden', message: 'only the course owner or an Admin can edit this course' }) });
    fireEvent.change(await screen.findByLabelText('New voice'), { target: { value: 'p1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Get estimate' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Only the course owner or an Admin can change this course.');
  });
});
