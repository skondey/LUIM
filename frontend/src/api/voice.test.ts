import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { approveClips } from '../components/upload/uploadApi';
import { setAccessToken } from './client';
import {
  attestOwnVoice,
  createVerificationChallenge,
  deleteVoice,
  deleteVoiceConfirmText,
  formatCountdown,
  listConsents,
  listProviderVoices,
  remainingMs,
  submitVerification,
  uploadMicrophoneEnrollment,
  verificationFileName,
} from './voice';

function res(status: number, body: unknown) {
  return { status, ok: status >= 200 && status < 300, text: async () => JSON.stringify(body) } as Response;
}

describe('listProviderVoices', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    setAccessToken('tok');
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('GETs the ElevenLabs library with the bearer token and returns the voices', async () => {
    const voices = [{ id: 'AbCdEfGh1234', name: 'Rachel', category: 'premade', preview_url: null }];
    fetchMock.mockResolvedValueOnce(res(200, voices));

    await expect(listProviderVoices()).resolves.toEqual(voices);

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/voice/provider-voices');
    expect(init.method ?? 'GET').toBe('GET');
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer tok');
  });

  it('rejects with the server message when ELEVENLABS_API_KEY is missing (503)', async () => {
    fetchMock.mockResolvedValueOnce(
      res(503, { error: 'service_unavailable', message: 'ElevenLabs is unavailable: ELEVENLABS_API_KEY is not set.' }),
    );

    await expect(listProviderVoices()).rejects.toMatchObject({
      status: 503,
      message: 'ElevenLabs is unavailable: ELEVENLABS_API_KEY is not set.',
    });
  });
});

describe('live verification API calls', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    setAccessToken('tok');
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('createVerificationChallenge POSTs to the challenge endpoint', async () => {
    const reply = { challenge_id: 'c1', phrase: 'apple river 1234', expires_at: '2030-01-01T00:00:00+00:00', max_attempts: 3 };
    fetchMock.mockResolvedValueOnce(res(201, reply));

    await expect(createVerificationChallenge('p/1')).resolves.toEqual(reply);

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/voice/profiles/p%2F1/verification/challenge');
    expect(init.method).toBe('POST');
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer tok');
  });

  it('submitVerification sends challenge_id and audio as multipart without a manual Content-Type', async () => {
    const reply = {
      passed: false,
      status: 'pending_verification',
      similarity: 0.5,
      wer: 0.4,
      reasons: ['phrase did not match'],
      attempts_remaining: 2,
      provider_voice_id: null,
    };
    fetchMock.mockResolvedValueOnce(res(200, reply));
    const blob = new Blob(['webm-bytes'], { type: 'audio/webm;codecs=opus' });

    await expect(submitVerification('p1', 'c1', blob)).resolves.toEqual(reply);

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/voice/profiles/p1/verification');
    expect(init.method).toBe('POST');
    expect(init.body).toBeInstanceOf(FormData);
    const form = init.body as FormData;
    expect(form.get('challenge_id')).toBe('c1');
    const audio = form.get('audio');
    expect(audio).toBeInstanceOf(Blob);
    expect((audio as File).name).toBe('verification.webm');
    expect((audio as Blob).size).toBe(blob.size);
    expect(new Headers(init.headers).has('Content-Type')).toBe(false);
  });

  it('attestOwnVoice POSTs {confirm: true} as JSON to the attest endpoint', async () => {
    const reply = { status: 'active', provider_voice_id: 'v1', attested_at: '2030-01-01T00:00:00+00:00' };
    fetchMock.mockResolvedValueOnce(res(200, reply));

    await expect(attestOwnVoice('p/1')).resolves.toEqual(reply);

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/voice/profiles/p%2F1/attest');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string)).toEqual({ confirm: true });
    const headers = new Headers(init.headers);
    expect(headers.get('Content-Type')).toBe('application/json');
    expect(headers.get('Authorization')).toBe('Bearer tok');
  });

  it('attestOwnVoice surfaces the 403 for another speaker', async () => {
    fetchMock.mockResolvedValueOnce(res(403, { detail: "enrolling another person's voice requires live verification" }));
    await expect(attestOwnVoice('p1')).rejects.toMatchObject({
      status: 403,
      message: "enrolling another person's voice requires live verification",
    });
  });

  it('approveClips sends attest_own_voice (false unless ticked)', async () => {
    const reply = { profile_id: 'p1', status: 'active', cloned: true, quality_score: 0.9, duration_seconds: 20, warnings: [] };
    fetchMock.mockResolvedValue(res(201, reply));

    await approveClips('u1', ['c001'], false, true);
    await approveClips('u1', ['c001'], false);

    expect(fetchMock.mock.calls[0][0]).toBe('/api/voice/uploads/u1/approve');
    expect(JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string)).toEqual({
      clip_ids: ['c001'],
      include_flagged: false,
      attest_own_voice: true,
    });
    expect(JSON.parse((fetchMock.mock.calls[1][1] as RequestInit).body as string).attest_own_voice).toBe(false);
  });

  it('uploadMicrophoneEnrollment adds attest_own_voice only when ticked', async () => {
    fetchMock.mockResolvedValue(res(201, { profile_id: 'p1', status: 'active' }));
    const items = [{ promptId: 'p00', wav: new Blob(['wav'], { type: 'audio/wav' }), durationSec: 1 }];

    await uploadMicrophoneEnrollment({ profileName: 'Jane', consentId: 'c1', items, attestOwnVoice: true });
    await uploadMicrophoneEnrollment({ profileName: 'Jane', consentId: 'c1', items });

    expect(((fetchMock.mock.calls[0][1] as RequestInit).body as FormData).get('attest_own_voice')).toBe('true');
    expect(((fetchMock.mock.calls[1][1] as RequestInit).body as FormData).has('attest_own_voice')).toBe(false);
  });

  it('deleteVoice sends DELETE /api/voices/{id} without a body', async () => {
    const reply = { deleted: true, provider_voice_deleted: true, warnings: [] };
    fetchMock.mockResolvedValueOnce(res(200, reply));

    await expect(deleteVoice('p/1')).resolves.toEqual(reply);

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/voices/p%2F1');
    expect(init.method).toBe('DELETE');
    expect(init.body).toBeUndefined();
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer tok');
  });

  it('deleteVoice surfaces 403 for another owner', async () => {
    fetchMock.mockResolvedValueOnce(res(403, { detail: 'only the owner or an admin can delete this voice profile' }));
    await expect(deleteVoice('p1')).rejects.toMatchObject({ status: 403 });
  });

  it('deleteVoiceConfirmText names the profile and the consequences', () => {
    expect(deleteVoiceConfirmText('Jane')).toBe(
      "Delete 'Jane'? This removes your recordings and the cloned voice at ElevenLabs. This can't be undone.",
    );
  });

  it('surfaces the backend detail on errors (e.g. 410 expired)', async () => {
    fetchMock.mockResolvedValueOnce(res(410, { detail: 'verification challenge expired; request a new phrase' }));
    await expect(submitVerification('p1', 'c1', new Blob(['x'], { type: 'audio/wav' }))).rejects.toMatchObject({
      status: 410,
      message: 'verification challenge expired; request a new phrase',
    });
  });
});

describe('listConsents', () => {
  const fetchMock = vi.fn();
  const consent = {
    consent_id: 'c1',
    speaker_name: 'Jane Lecturer',
    signed_at: '2030-01-01T00:00:00+00:00',
    expires_at: '2031-01-01T00:00:00+00:00',
    status: 'in_force',
    linked_profile_id: null,
  };

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    setAccessToken('tok');
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('GETs /api/voice/consents with the bearer token', async () => {
    fetchMock.mockResolvedValueOnce(res(200, [consent]));

    await expect(listConsents()).resolves.toEqual([consent]);

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/voice/consents');
    expect(init.method ?? 'GET').toBe('GET');
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer tok');
  });

  it('passes speaker_id (admins) and accepts an {items} body', async () => {
    fetchMock.mockResolvedValueOnce(res(200, { items: [consent] }));

    await expect(listConsents(undefined, 'user 2')).resolves.toEqual([consent]);
    expect(fetchMock.mock.calls[0][0]).toBe('/api/voice/consents?speaker_id=user%202');
  });

  it('surfaces errors such as 403 for other users', async () => {
    fetchMock.mockResolvedValueOnce(res(403, { detail: "only admins can list other users' consents" }));
    await expect(listConsents(undefined, 'user-2')).rejects.toMatchObject({ status: 403 });
  });
});

describe('verificationFileName', () => {
  it('maps recorder MIME types to accepted extensions', () => {
    expect(verificationFileName('audio/webm;codecs=opus')).toBe('verification.webm');
    expect(verificationFileName('audio/ogg;codecs=opus')).toBe('verification.ogg');
    expect(verificationFileName('audio/wav')).toBe('verification.wav');
  });
});

describe('formatCountdown', () => {
  it('formats minutes and zero-padded seconds, rounding partial seconds up', () => {
    expect(formatCountdown(300_000)).toBe('5:00');
    expect(formatCountdown(65_000)).toBe('1:05');
    expect(formatCountdown(59_001)).toBe('1:00');
    expect(formatCountdown(400)).toBe('0:01');
  });

  it('shows hours when needed', () => {
    expect(formatCountdown(3_723_000)).toBe('1:02:03');
  });

  it('clamps expired, negative and invalid values to 0:00', () => {
    expect(formatCountdown(0)).toBe('0:00');
    expect(formatCountdown(-5_000)).toBe('0:00');
    expect(formatCountdown(Number.NaN)).toBe('0:00');
  });
});

describe('remainingMs', () => {
  const now = Date.parse('2030-01-01T00:00:00Z');

  it('handles Python isoformat with microseconds and an offset', () => {
    expect(remainingMs('2030-01-01T00:05:00.123456+00:00', now)).toBe(300_123);
  });

  it('reads naive timestamps as UTC', () => {
    expect(remainingMs('2030-01-01T00:01:00', now)).toBe(60_000);
  });

  it('returns 0 for past or unparsable timestamps', () => {
    expect(remainingMs('2029-12-31T23:59:00Z', now)).toBe(0);
    expect(remainingMs('not a date', now)).toBe(0);
  });
});
