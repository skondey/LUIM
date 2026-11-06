import { describe, expect, it } from 'vitest';
import { MIN_NOISE_FRAMES, NOISE_FLOOR_WARN_DBFS } from './levels';
import { assessPreRoll, describeCaptureSettings, NOISE_GUIDANCE } from './preroll';

const frames = (db: number, n = 60) => Array.from({ length: n }, () => db);

describe('assessPreRoll (bugfix 2.7)', () => {
  it('passes a quiet room with no guidance', () => {
    expect(assessPreRoll(frames(-70))).toEqual({ floorDb: -70, noisy: false, guidance: [] });
  });

  it('flags a noisy room and gives concrete guidance', () => {
    const result = assessPreRoll([...frames(-40), -10, -12, -8]); // a few loud frames do not decide it
    expect(result.floorDb).toBe(-40);
    expect(result.noisy).toBe(true);
    expect(result.guidance).toEqual([...NOISE_GUIDANCE]);
    expect(result.guidance.join(' ')).toMatch(/closer/);
    expect(result.guidance.join(' ')).toMatch(/background noise/);
    expect(result.guidance.join(' ')).toMatch(/device/i);
  });

  it('is strict at the threshold and honours a custom threshold', () => {
    expect(assessPreRoll(frames(NOISE_FLOOR_WARN_DBFS)).noisy).toBe(false);
    expect(assessPreRoll(frames(-55), -60).noisy).toBe(true);
  });

  it('reports no result when too few frames were measured', () => {
    expect(assessPreRoll(frames(-20, MIN_NOISE_FRAMES - 1))).toEqual({ floorDb: null, noisy: false, guidance: [] });
  });
});

describe('describeCaptureSettings (bugfix 2.6)', () => {
  it('summarises the applied settings', () => {
    expect(
      describeCaptureSettings({
        sampleRate: 48000,
        channelCount: 1,
        noiseSuppression: true,
        echoCancellation: true,
        autoGainControl: false,
      }),
    ).toBe('48 kHz · mono · noise suppression on · echo cancellation on · auto gain off');
  });

  it('skips unknown fields and returns null without settings', () => {
    expect(describeCaptureSettings({ deviceId: 'mic-1' })).toBeNull();
    expect(describeCaptureSettings(null)).toBeNull();
    expect(describeCaptureSettings({ channelCount: 2 })).toBe('2 channels');
  });
});
