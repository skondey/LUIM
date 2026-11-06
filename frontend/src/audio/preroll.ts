/**
 * Silent pre-roll noise-floor check before microphone enrolment (bugfix 2.7) and a readable
 * summary of the capture settings the browser applied (bugfix 2.6). Pure, no DOM.
 */
import { MIN_NOISE_FRAMES, NOISE_FLOOR_WARN_DBFS, percentile } from './levels';

/** Length of the silent measurement before the first recording. */
export const PRE_ROLL_MS = 3000;

/** Concrete steps shown when the room is too noisy. */
export const NOISE_GUIDANCE: readonly string[] = [
  "Move closer to the microphone: about a hand's width from your mouth.",
  'Reduce background noise: close windows and doors, and switch off fans, air conditioning and notifications.',
  'Change device: a headset or USB microphone usually picks up less of the room.',
];

export interface PreRollResult {
  /** Median frame level (dBFS) over the silent interval; null when too few frames were measured. */
  floorDb: number | null;
  noisy: boolean;
  guidance: string[];
}

/**
 * Assess the frame levels collected while the speaker stayed silent. The median is used
 * (the room itself), so a single cough or click does not decide the result.
 * Noisy means strictly above `thresholdDb`, as in `isNoiseFloorHigh`.
 */
export function assessPreRoll(frameDbs: readonly number[], thresholdDb: number = NOISE_FLOOR_WARN_DBFS): PreRollResult {
  if (frameDbs.length < MIN_NOISE_FRAMES) return { floorDb: null, noisy: false, guidance: [] };
  const floorDb = percentile(frameDbs, 50);
  const noisy = floorDb > thresholdDb;
  return { floorDb, noisy, guidance: noisy ? [...NOISE_GUIDANCE] : [] };
}

function onOff(label: string, value: unknown): string | null {
  return typeof value === 'boolean' ? `${label} ${value ? 'on' : 'off'}` : null;
}

/** e.g. "48 kHz · mono · noise suppression on · echo cancellation on · auto gain on"; null when unknown. */
export function describeCaptureSettings(settings: MediaTrackSettings | null | undefined): string | null {
  if (!settings) return null;
  const parts = [
    typeof settings.sampleRate === 'number' ? `${settings.sampleRate / 1000} kHz` : null,
    typeof settings.channelCount === 'number'
      ? settings.channelCount === 1
        ? 'mono'
        : `${settings.channelCount} channels`
      : null,
    onOff('noise suppression', settings.noiseSuppression),
    onOff('echo cancellation', settings.echoCancellation),
    onOff('auto gain', settings.autoGainControl),
  ].filter((p): p is string => p !== null);
  return parts.length ? parts.join(' · ') : null;
}
