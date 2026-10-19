import { describe, expect, it } from 'vitest';
import {
  analyzeSamples,
  byteToFloatSamples,
  computePeak,
  computeRms,
  dbfsToMeterPercent,
  estimateNoiseFloorDb,
  estimateQuality,
  isClipping,
  isNoiseFloorHigh,
  MIN_DBFS,
  percentile,
  rmsToDbfs,
} from './levels';
import { pickRecorderMimeType } from './recorder';

function sine(amplitude: number, seconds: number, sampleRate = 16000, freq = 220): Float32Array {
  const out = new Float32Array(Math.round(seconds * sampleRate));
  for (let i = 0; i < out.length; i++) out[i] = amplitude * Math.sin((2 * Math.PI * freq * i) / sampleRate);
  return out;
}

describe('rms / peak / dBFS', () => {
  it('computes RMS and peak', () => {
    expect(computeRms([])).toBe(0);
    expect(computeRms([0.5, -0.5, 0.5, -0.5])).toBeCloseTo(0.5);
    expect(computePeak([0.1, -0.8, 0.3])).toBeCloseTo(0.8);
  });

  it('RMS of a full-scale sine is about 1/sqrt(2)', () => {
    expect(computeRms(sine(1, 1))).toBeCloseTo(Math.SQRT1_2, 2);
  });

  it('converts to dBFS with a floor for silence', () => {
    expect(rmsToDbfs(1)).toBeCloseTo(0);
    expect(rmsToDbfs(0.1)).toBeCloseTo(-20);
    expect(rmsToDbfs(0)).toBe(MIN_DBFS);
    expect(rmsToDbfs(Number.NaN)).toBe(MIN_DBFS);
  });

  it('maps dBFS onto 0..100 meter percent', () => {
    expect(dbfsToMeterPercent(0)).toBe(100);
    expect(dbfsToMeterPercent(-60)).toBe(0);
    expect(dbfsToMeterPercent(-30)).toBe(50);
    expect(dbfsToMeterPercent(-100)).toBe(0);
    expect(dbfsToMeterPercent(6)).toBe(100);
  });

  it('converts analyser byte data to floats', () => {
    const out = byteToFloatSamples(new Uint8Array([0, 128, 255]));
    expect(out[0]).toBe(-1);
    expect(out[1]).toBe(0);
    expect(out[2]).toBeCloseTo(127 / 128);
  });
});

describe('clipping', () => {
  it('flags peaks at or above 0.99', () => {
    expect(isClipping(0.99)).toBe(true);
    expect(isClipping(1)).toBe(true);
    expect(isClipping(0.989)).toBe(false);
  });
});

describe('noise floor', () => {
  it('needs enough frames before estimating', () => {
    expect(estimateNoiseFloorDb([-40, -45])).toBeNull();
  });

  it('uses the quiet end of the distribution', () => {
    const frames: number[] = [...Array(16).fill(-20), -70, -70, -70, -70];
    const floor = estimateNoiseFloorDb(frames);
    expect(floor).not.toBeNull();
    expect(floor!).toBeLessThan(-50);
    expect(isNoiseFloorHigh(floor)).toBe(false);
  });

  it('warns when the floor is above -50 dBFS', () => {
    expect(isNoiseFloorHigh(-40)).toBe(true);
    expect(isNoiseFloorHigh(-55)).toBe(false);
    expect(isNoiseFloorHigh(null)).toBe(false);
  });

  it('percentile interpolates', () => {
    expect(percentile([1, 2, 3, 4, 5], 50)).toBe(3);
    expect(percentile([0, 10], 25)).toBe(2.5);
    expect(Number.isNaN(percentile([], 50))).toBe(true);
  });
});

describe('analyzeSamples + estimateQuality', () => {
  const sampleRate = 16000;

  function speechWithPauses(speechAmp: number, noiseAmp: number): Float32Array {
    // 1 s of quiet "room", 2 s of tone, 1 s of quiet room.
    const quiet = sine(noiseAmp, 1, sampleRate, 50);
    const voice = sine(speechAmp, 2, sampleRate);
    const out = new Float32Array(quiet.length * 2 + voice.length);
    out.set(quiet, 0);
    out.set(voice, quiet.length);
    out.set(quiet, quiet.length + voice.length);
    return out;
  }

  it('rates a clean, well-levelled take as good', () => {
    const a = analyzeSamples(speechWithPauses(0.3, 0.001), sampleRate);
    expect(a.durationSec).toBeCloseTo(4);
    expect(a.snrDb).toBeGreaterThan(25);
    const q = estimateQuality(a);
    expect(q.grade).toBe('good');
    expect(q.issues).toHaveLength(0);
  });

  it('penalises clipping', () => {
    const clipped = speechWithPauses(1.5, 0.001).map((v) => Math.max(-1, Math.min(1, v)));
    const q = estimateQuality(analyzeSamples(clipped, sampleRate));
    expect(q.issues.some((i) => i.toLowerCase().includes('clipping'))).toBe(true);
    expect(q.score).toBeLessThan(100);
  });

  it('rates short noisy audio as poor', () => {
    const noisy = sine(0.05, 0.5, sampleRate);
    const q = estimateQuality(analyzeSamples(noisy, sampleRate));
    expect(q.grade).toBe('poor');
  });
});

describe('pickRecorderMimeType', () => {
  it('prefers webm/opus, falls back to mp4 for Safari, else undefined', () => {
    expect(pickRecorderMimeType(() => true)).toBe('audio/webm;codecs=opus');
    expect(pickRecorderMimeType((t) => t === 'audio/mp4')).toBe('audio/mp4');
    expect(pickRecorderMimeType(() => false)).toBeUndefined();
  });
});
