import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useMicrophone } from './useMicrophone';

/**
 * Bug-condition exploration test, spec `author-voice-and-video-quality-fix`, defect C2
 * (bugfix.md 1.4, 2.6): microphone enrolment must ask the browser for noise suppression,
 * echo cancellation and automatic gain control, mono, at 48 kHz where supported.
 *
 * This test encodes the EXPECTED behaviour. On the unfixed code it FAILS: `start()` asks
 * getUserMedia for `echoCancellation: false, noiseSuppression: false, autoGainControl: false`
 * ("raw signal is preferred"), so room noise reaches the enrolment samples.
 *
 * Only the browser capture API is replaced (jsdom has no microphone); the hook is the real one.
 */

type Constraint = boolean | number | { ideal?: unknown; exact?: unknown } | undefined;

/** `true`, `{ ideal: true }` or `{ exact: true }`. */
function requested(value: Constraint, wanted: boolean | number): boolean {
  if (value === wanted) return true;
  if (value && typeof value === 'object') return value.ideal === wanted || value.exact === wanted;
  return false;
}

function fakeStream(): MediaStream {
  const track = {
    kind: 'audio',
    getSettings: () => ({ deviceId: 'mic-1', echoCancellation: true, noiseSuppression: true, autoGainControl: true }),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    stop: vi.fn(),
  };
  return { getAudioTracks: () => [track], getTracks: () => [track] } as unknown as MediaStream;
}

describe('useMicrophone capture constraints (C2 exploration)', () => {
  let getUserMedia: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    getUserMedia = vi.fn().mockResolvedValue(fakeStream());
    Object.defineProperty(window.navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia,
        enumerateDevices: vi.fn().mockResolvedValue([]),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      },
    });
  });

  afterEach(() => {
    Reflect.deleteProperty(window.navigator, 'mediaDevices');
  });

  it('requests noise suppression, echo cancellation and auto gain, mono at 48 kHz', async () => {
    const { result } = renderHook(() => useMicrophone());
    await act(async () => {
      await result.current.start();
    });

    expect(getUserMedia).toHaveBeenCalledTimes(1);
    const audio = (getUserMedia.mock.calls[0][0] as MediaStreamConstraints).audio as unknown as Record<string, Constraint>;
    expect({
      noiseSuppression: requested(audio.noiseSuppression, true),
      echoCancellation: requested(audio.echoCancellation, true),
      autoGainControl: requested(audio.autoGainControl, true),
      channelCount: requested(audio.channelCount, 1),
      sampleRate: requested(audio.sampleRate, 48000),
    }).toEqual({
      noiseSuppression: true,
      echoCancellation: true,
      autoGainControl: true,
      channelCount: true,
      sampleRate: true,
    });
  });
});
