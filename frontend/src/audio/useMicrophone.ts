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

export function useMicrophone() {
  const [status, setStatus] = useState<MicStatus>('idle');
  const [error, setError] = useState<MicError | null>(null);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [deviceId, setDeviceId] = useState('');
  const [stream, setStream] = useState<MediaStream | null>(null);
  const [level, setLevel] = useState<LevelReading>(EMPTY_LEVEL);

  const streamRef = useRef<MediaStream | null>(null);
  const ctxRef = useRef<AudioContext | null>(null);
  const rafRef = useRef<number | null>(null);
  const deviceIdRef = useRef('');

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
    setStream(null);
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
            channelCount: 1,
            // Raw signal is preferred for voice cloning; processing alters timbre.
            echoCancellation: false,
            noiseSuppression: false,
            autoGainControl: false,
          },
        });
        streamRef.current = s;
        setStream(s);
        const track = s.getAudioTracks()[0];
        const actualId = track?.getSettings().deviceId ?? requestedDeviceId ?? '';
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

  return { supported, status, error, devices, deviceId, stream, level, start, selectDevice, stop: teardown };
}
