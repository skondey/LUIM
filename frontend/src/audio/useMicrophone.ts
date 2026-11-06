import { useCallback, useEffect, useRef, useState } from 'react';
import { DISCONNECTED_ERROR, mapGetUserMediaError, UNSUPPORTED_ERROR, type MicError } from './errors';
import {
  byteToFloatSamples,
  computePeak,
  computeRms,
  dbfsToMeterPercent,
  estimateNoiseFloorDb,
  isClipping,
  isNoiseFloorHigh,
  MIN_DBFS,
  rmsToDbfs,
} from './levels';
import { PRE_ROLL_MS } from './preroll';
import { createAudioContext } from './recorder';

export type MicStatus = 'idle' | 'requesting' | 'granted' | 'denied' | 'error';

export interface LevelReading {
  db: number;
  percent: number;
  peak: number;
  /** Latched for a moment after any sample reaches the clip threshold. */
  clipping: boolean;
  noiseFloorDb: number | null;
  noisy: boolean;
}

const EMPTY_LEVEL: LevelReading = {
  db: MIN_DBFS,
  percent: 0,
  peak: 0,
  clipping: false,
  noiseFloorDb: null,
  noisy: false,
};

/** ~3 s of animation frames at 60 fps for the rolling noise-floor estimate. */
const NOISE_WINDOW_FRAMES = 180;
const CLIP_HOLD_MS = 1500;
const UI_UPDATE_MS = 50;

/**
 * Capture constraints (bugfix 2.6): the browser's noise suppression, echo cancellation and
 * automatic gain control are on, so room noise and level swings stay out of the enrolment
 * samples. Mono at 48 kHz where the device supports it (`ideal`, so other devices still open).
 * The constraints the browser actually applied are reported as `settings`.
 */
export const CAPTURE_CONSTRAINTS: MediaTrackConstraints = {
  channelCount: { ideal: 1 },
  sampleRate: { ideal: 48000 },
  echoCancellation: { ideal: true },
  noiseSuppression: { ideal: true },
  autoGainControl: { ideal: true },
};

export function useMicrophone() {
  const [status, setStatus] = useState<MicStatus>('idle');
  const [error, setError] = useState<MicError | null>(null);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [deviceId, setDeviceId] = useState('');
  const [stream, setStream] = useState<MediaStream | null>(null);
  const [level, setLevel] = useState<LevelReading>(EMPTY_LEVEL);
  const [settings, setSettings] = useState<MediaTrackSettings | null>(null);

  const streamRef = useRef<MediaStream | null>(null);
  const ctxRef = useRef<AudioContext | null>(null);
  const rafRef = useRef<number | null>(null);
  const deviceIdRef = useRef('');
  /** Frame levels collected while a silent pre-roll measurement runs. */
  const preRollRef = useRef<number[] | null>(null);

  const supported = typeof navigator !== 'undefined' && !!navigator.mediaDevices?.getUserMedia;

  const refreshDevices = useCallback(async (): Promise<MediaDeviceInfo[]> => {
    if (!navigator.mediaDevices?.enumerateDevices) return [];
    const all = await navigator.mediaDevices.enumerateDevices();
    const inputs = all.filter((d) => d.kind === 'audioinput');
    setDevices(inputs);
    return inputs;
  }, []);

  const teardown = useCallback(() => {
    if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
    rafRef.current = null;
    if (ctxRef.current) void ctxRef.current.close();
    ctxRef.current = null;
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    preRollRef.current = null;
    setStream(null);
    setSettings(null);
    setLevel(EMPTY_LEVEL);
  }, []);

  const startMeter = useCallback((s: MediaStream) => {
    const ctx = createAudioContext();
    ctxRef.current = ctx;
    void ctx.resume();
    const source = ctx.createMediaStreamSource(s);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 2048;
    analyser.smoothingTimeConstant = 0;
    source.connect(analyser);

    const floats = new Float32Array(analyser.fftSize);
    const bytes = new Uint8Array(analyser.fftSize);
    const hasFloat = typeof analyser.getFloatTimeDomainData === 'function';
    const frameDbs: number[] = [];
    let clipUntil = 0;
    let lastUpdate = 0;

    const tick = (now: number) => {
      if (hasFloat) {
        analyser.getFloatTimeDomainData(floats);
      } else {
        analyser.getByteTimeDomainData(bytes);
        byteToFloatSamples(bytes, floats);
      }
      const peak = computePeak(floats);
      const db = rmsToDbfs(computeRms(floats));
      preRollRef.current?.push(db);
      frameDbs.push(db);
      if (frameDbs.length > NOISE_WINDOW_FRAMES) frameDbs.shift();
      if (isClipping(peak)) clipUntil = now + CLIP_HOLD_MS;

      if (now - lastUpdate >= UI_UPDATE_MS) {
        lastUpdate = now;
        const noiseFloorDb = estimateNoiseFloorDb(frameDbs);
        setLevel({
          db,
          percent: dbfsToMeterPercent(db),
          peak,
          clipping: now < clipUntil,
          noiseFloorDb,
          noisy: isNoiseFloorHigh(noiseFloorDb),
        });
      }
      rafRef.current = requestAnimationFrame(tick);
    };
    rafRef.current = requestAnimationFrame(tick);
  }, []);

  const start = useCallback(
    async (requestedDeviceId?: string) => {
      if (!supported) {
        setError(UNSUPPORTED_ERROR);
        setStatus('error');
        return;
      }
      teardown();
      setError(null);
      setStatus('requesting');
      try {
        const s = await navigator.mediaDevices.getUserMedia({
          audio: {
            deviceId: requestedDeviceId ? { exact: requestedDeviceId } : undefined,
            // Browser processing on: room noise in the samples hurts the clone more than the
            // processing does; the server cleanup (high-pass, denoise, de-click) follows.
            ...CAPTURE_CONSTRAINTS,
          },
        });
        streamRef.current = s;
        setStream(s);
        const track = s.getAudioTracks()[0];
        const actual = track?.getSettings?.() ?? null;
        setSettings(actual);
        const actualId = actual?.deviceId ?? requestedDeviceId ?? '';
        deviceIdRef.current = actualId;
        setDeviceId(actualId);
        track?.addEventListener('ended', () => {
          if (streamRef.current !== s) return;
          teardown();
          setError(DISCONNECTED_ERROR);
          setStatus('error');
        });
        setStatus('granted');
        // Labels are only populated after permission is granted.
        await refreshDevices();
        startMeter(s);
      } catch (err) {
        const mapped = mapGetUserMediaError(err);
        setError(mapped);
        setStatus(mapped.kind === 'permission-denied' ? 'denied' : 'error');
      }
    },
    [supported, teardown, refreshDevices, startMeter],
  );

  const selectDevice = useCallback((id: string) => void start(id), [start]);

  /**
   * Silent pre-roll (bugfix 2.7): collect the meter's frame levels for `ms` while the speaker
   * stays quiet, then resolve with them (see `assessPreRoll`). Resolves early with whatever was
   * collected if the microphone stops; resolves `[]` when no microphone is open.
   */
  const measureNoiseFloor = useCallback(
    (ms: number = PRE_ROLL_MS) =>
      new Promise<number[]>((resolve) => {
        if (!streamRef.current) {
          resolve([]);
          return;
        }
        const frames: number[] = [];
        preRollRef.current = frames;
        window.setTimeout(() => {
          if (preRollRef.current === frames) preRollRef.current = null;
          resolve(frames);
        }, ms);
      }),
    [],
  );

  // Track plugged / unplugged microphones.
  useEffect(() => {
    const md = navigator.mediaDevices;
    if (!md?.addEventListener) return;
    const onChange = async () => {
      const inputs = await refreshDevices();
      const current = deviceIdRef.current;
      if (streamRef.current && current && !inputs.some((d) => d.deviceId === current)) {
        // Active device vanished: fall back to the system default.
        void start();
      }
    };
    md.addEventListener('devicechange', onChange);
    return () => md.removeEventListener('devicechange', onChange);
  }, [refreshDevices, start]);

  useEffect(() => teardown, [teardown]);

  return {
    supported,
    status,
    error,
    devices,
    deviceId,
    stream,
    level,
    /** What the browser actually applied (`track.getSettings()`), or null without a stream. */
    settings,
    start,
    selectDevice,
    measureNoiseFloor,
    stop: teardown,
  };
}
