/**
 * Pure level / clipping / noise / quality math used by the live meter and the
 * post-recording quality estimate. No DOM dependencies.
 */

/** Peak absolute sample value at or above which we treat the signal as clipping. */
export const CLIP_THRESHOLD = 0.99;
/** Lowest dBFS we report; digital silence maps here instead of -Infinity. */
export const MIN_DBFS = -100;
/** dBFS that maps to an empty meter bar. */
export const METER_FLOOR_DBFS = -60;
/** Noise floor (measured during pauses) above this is flagged as a noisy room. */
export const NOISE_FLOOR_WARN_DBFS = -50;
/** Minimum frames needed before the noise floor estimate is trusted. */
export const MIN_NOISE_FRAMES = 10;

export function computeRms(samples: ArrayLike<number>): number {
  const n = samples.length;
  if (n === 0) return 0;
  let sum = 0;
  for (let i = 0; i < n; i++) sum += samples[i] * samples[i];
  return Math.sqrt(sum / n);
}

export function computePeak(samples: ArrayLike<number>): number {
  let peak = 0;
  for (let i = 0; i < samples.length; i++) {
    const v = Math.abs(samples[i]);
    if (v > peak) peak = v;
  }
  return peak;
}

export function rmsToDbfs(rms: number): number {
  if (!Number.isFinite(rms) || rms <= 0) return MIN_DBFS;
  return Math.max(MIN_DBFS, 20 * Math.log10(rms));
}

/** Map dBFS onto a 0..100 meter percentage (floor -> 0, 0 dBFS -> 100). */
export function dbfsToMeterPercent(db: number, floorDb: number = METER_FLOOR_DBFS): number {
  if (!Number.isFinite(db)) return 0;
  const pct = ((db - floorDb) / (0 - floorDb)) * 100;
  return Math.min(100, Math.max(0, pct));
}

export function isClipping(peak: number, threshold: number = CLIP_THRESHOLD): boolean {
  return peak >= threshold;
}

/** Convert AnalyserNode byte time-domain data (128 = zero) to floats in [-1, 1). */
export function byteToFloatSamples(bytes: Uint8Array, out: Float32Array = new Float32Array(bytes.length)): Float32Array {
  for (let i = 0; i < bytes.length; i++) out[i] = (bytes[i] - 128) / 128;
  return out;
}

/** Linear-interpolated percentile, p in [0, 100]. Returns NaN for an empty list. */
export function percentile(values: readonly number[], p: number): number {
  if (values.length === 0) return Number.NaN;
  const sorted = [...values].sort((a, b) => a - b);
  const rank = (Math.min(100, Math.max(0, p)) / 100) * (sorted.length - 1);
  const lo = Math.floor(rank);
  const hi = Math.ceil(rank);
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (rank - lo);
}

/**
 * Estimate the noise floor from a window of per-frame dBFS values.
 * The quietest 10% of frames approximates the level during silence/pauses.
 */
export function estimateNoiseFloorDb(frameDbs: readonly number[]): number | null {
  if (frameDbs.length < MIN_NOISE_FRAMES) return null;
  return percentile(frameDbs, 10);
}

export function isNoiseFloorHigh(floorDb: number | null, threshold: number = NOISE_FLOOR_WARN_DBFS): boolean {
  return floorDb !== null && floorDb > threshold;
}

export interface AudioAnalysis {
  durationSec: number;
  peak: number;
  rmsDb: number;
  /** ~10th percentile frame level: the room during pauses. */
  noiseFloorDb: number;
  /** ~90th percentile frame level: the voice while speaking. */
  speechLevelDb: number;
  snrDb: number;
  /** Fraction of samples at or above the clip threshold. */
  clippedRatio: number;
}

export function analyzeSamples(samples: Float32Array, sampleRate: number, frameMs = 20): AudioAnalysis {
  const durationSec = sampleRate > 0 ? samples.length / sampleRate : 0;
  const frameSize = Math.max(1, Math.round((sampleRate * frameMs) / 1000));
  const frameDbs: number[] = [];
  for (let start = 0; start + frameSize <= samples.length; start += frameSize) {
    frameDbs.push(rmsToDbfs(computeRms(samples.subarray(start, start + frameSize))));
  }
  let clipped = 0;
  for (let i = 0; i < samples.length; i++) if (Math.abs(samples[i]) >= CLIP_THRESHOLD) clipped++;

  const noiseFloorDb = frameDbs.length ? percentile(frameDbs, 10) : MIN_DBFS;
  const speechLevelDb = frameDbs.length ? percentile(frameDbs, 90) : MIN_DBFS;
  return {
    durationSec,
    peak: computePeak(samples),
    rmsDb: rmsToDbfs(computeRms(samples)),
    noiseFloorDb,
    speechLevelDb,
    snrDb: speechLevelDb - noiseFloorDb,
    clippedRatio: samples.length ? clipped / samples.length : 0,
  };
}

export type QualityGrade = 'good' | 'fair' | 'poor';

export interface QualityEstimate {
  score: number;
  grade: QualityGrade;
  issues: string[];
}

export interface QualityOptions {
  minDurationSec?: number;
}

/**
 * Heuristic 0-100 quality estimate for one prompt recording.
 * Covers duration, clipping, loudness and signal-to-noise. Echo/reverb detection
 * needs heavier DSP and is left to the backend pipeline.
 */
export function estimateQuality(a: AudioAnalysis, opts: QualityOptions = {}): QualityEstimate {
  const minDurationSec = opts.minDurationSec ?? 2;
  let score = 100;
  const issues: string[] = [];

  if (a.durationSec < minDurationSec) {
    score -= 40;
    issues.push('Recording is very short. Read the whole sentence.');
  }
  if (a.clippedRatio > 0.001) {
    score -= 30;
    issues.push('Clipping detected. Lower your input gain or move back from the mic.');
  } else if (a.peak >= CLIP_THRESHOLD) {
    score -= 10;
    issues.push('Brief clipping detected.');
  }
  if (a.speechLevelDb < -35) {
    score -= 20;
    issues.push('Voice is quiet. Move closer to the microphone.');
  }
  if (a.snrDb < 15) {
    score -= 30;
    issues.push('Background noise is high compared to your voice.');
  } else if (a.snrDb < 25) {
    score -= 15;
    issues.push('Some background noise detected.');
  }

  score = Math.max(0, Math.min(100, score));
  const grade: QualityGrade = score >= 75 ? 'good' : score >= 50 ? 'fair' : 'poor';
  return { score, grade, issues };
}
