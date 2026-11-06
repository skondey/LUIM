import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ATTESTATION_TEXT } from '../api/voice';
import LinkElevenLabsVoice from './LinkElevenLabsVoice';

function res(status: number, body?: unknown) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers(),
    text: async () => (body === undefined ? '' : JSON.stringify(body)),
  } as Response;
}

const LINK_URL = '/api/voice/profiles/p1/link-provider-voice';
const VOICE_ID = 'AbCdEfGhIj0123456789';
const LINKED = {
  id: 'p1',
  name: 'kondeysvoice',
  status: 'active',
  version: 1,
  language: 'en',
  provider: 'elevenlabs',
  quality_score: null,
  created_at: '2030-01-01T00:00:00+00:00',
  provider_voice_id: VOICE_ID,
  voice_category: 'cloned',
  attested_at: '2030-01-02T00:00:00+00:00',
};

const fetchMock = vi.fn();

function fill(id: string) {
  fireEvent.change(screen.getByLabelText('ElevenLabs voice id'), { target: { value: id } });
}

describe('LinkElevenLabsVoice', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('needs the unticked attestation, posts the voice id and shows the profile as active', async () => {
    fetchMock.mockResolvedValue(res(200, LINKED));
    const onLinked = vi.fn();
    render(<LinkElevenLabsVoice profileId="p1" onLinked={onLinked} />);

    const box = screen.getByRole('checkbox', { name: ATTESTATION_TEXT });
    const submit = screen.getByRole('button', { name: 'Link voice' });
    expect(box).not.toBeChecked();
    expect(submit).toBeDisabled();

    fill(` ${VOICE_ID} `);
    fireEvent.click(box);
    expect(submit).toBeEnabled();
    fireEvent.click(submit);

    expect(await screen.findByRole('heading', { name: 'ElevenLabs voice linked' })).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Status: active');
    expect(onLinked).toHaveBeenCalledWith(LINKED);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(LINK_URL);
    expect((init as RequestInit).method).toBe('POST');
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({
      provider: 'elevenlabs',
      provider_voice_id: VOICE_ID,
      attest_own_voice: true,
    });
  });

  it('rejects a malformed id without calling the server', () => {
    render(<LinkElevenLabsVoice profileId="p1" />);
    fill('not a voice id!');
    fireEvent.click(screen.getByRole('checkbox', { name: ATTESTATION_TEXT }));
    fireEvent.click(screen.getByRole('button', { name: 'Link voice' }));
    expect(screen.getByRole('alert')).toHaveTextContent('10 to 64 letters or digits');
    expect(screen.getByLabelText('ElevenLabs voice id')).toHaveAttribute('aria-invalid', 'true');
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    [422, "ElevenLabs voice AbCdEfGhIj0123456789 is a 'premade' voice", 'ElevenLabs voice not accepted:'],
    [403, 'the consent does not cover course narration', 'Not allowed:'],
    [409, 'this ElevenLabs voice is already linked to another voice profile', "Can't link this voice:"],
    [503, 'ElevenLabs is unavailable: ELEVENLABS_API_KEY is not set', 'ElevenLabs is not available on the server:'],
  ])('shows the server reason inline for HTTP %i', async (status, message, prefix) => {
    fetchMock.mockResolvedValue(res(status, { error: 'refused', message }));
    const onLinked = vi.fn();
    render(<LinkElevenLabsVoice profileId="p1" onLinked={onLinked} />);
    fill(VOICE_ID);
    fireEvent.click(screen.getByRole('checkbox', { name: ATTESTATION_TEXT }));
    fireEvent.click(screen.getByRole('button', { name: 'Link voice' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(prefix);
    expect(alert).toHaveTextContent(message);
    expect(onLinked).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Link voice' })).toBeEnabled();
  });
});
