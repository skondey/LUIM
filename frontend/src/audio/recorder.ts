import { analyzeSamples, type AudioAnalysis } from './levels';
import { downmixToMono, encodeWav } from './wav';

/**
 * Preferred MediaRecorder containers, best first. WebM/Opus is the target;
 * Safari only records audio/mp4, which it can still decode for WAV conversion.
 */
export const RECORDER_MIME_CANDIDATES = [
  'audio/webm;codecs=opus',
  'audio/webm',
  'audio/ogg;codecs=opus',
  'audio/mp4',
] as const;

export function pickRecorderMimeType(isSupported: (type: string) => boolean): string | undefined {
  return RECORDER_MIME_CANDIDATES.find((t) => isSupported(t));
}

export function createAudioContext(): AudioContext {
  const Ctor = window.AudioContext ?? window.webkitAudioContext;
  if (!Ctor) throw new Error('Web Audio API is not supported in this browser');
  return new Ctor();
}

export interface ActiveRecording {
  mimeType: string;
  /** Stops the recorder and resolves with the full recording. Safe to call twice. */
  stop: () => Promise<Blob>;
}

/** Start a MediaRecorder on the stream. Data is gathered in 250 ms chunks. */
export function startRecording(stream: MediaStream): ActiveRecording {
  if (typeof MediaRecorder === 'undefined') {
    throw new Error('Recording is not supported in this browser');
  }
  const mimeType = pickRecorderMimeType((t) => MediaRecorder.isTypeSupported(t));
  const recorder = new MediaRecorder(stream, mimeType ? { mimeType, audioBitsPerSecond: 128_000 } : undefined);
  const chunks: Blob[] = [];

  const done = new Promise<Blob>((resolve, reject) => {
    recorder.ondataavailable = (e) => {
      if (e.data && e.data.size > 0) chunks.push(e.data);
    };
    recorder.onstop = () => {
      resolve(new Blob(chunks, { type: recorder.mimeType || mimeType || 'audio/webm' }));
    };
    recorder.onerror = () => reject(new Error('The recorder stopped unexpectedly'));
  });

  recorder.start(250);

  return {
    mimeType: recorder.mimeType || mimeType || '',
    stop: () => {
      if (recorder.state !== 'inactive') recorder.stop();
      return done;
    },
  };
}

function decode(ctx: BaseAudioContext, data: ArrayBuffer): Promise<AudioBuffer> {
  // Older Safari only supports the callback form and returns undefined.
  return new Promise<AudioBuffer>((resolve, reject) => {
    const maybePromise = ctx.decodeAudioData(data, resolve, reject) as Promise<AudioBuffer> | undefined;
    if (maybePromise && typeof maybePromise.then === 'function') maybePromise.then(resolve, reject);
  });
}

export interface WavConversion {
  wav: Blob;
  sampleRate: number;
  durationSec: number;
  analysis: AudioAnalysis;
}

/** Decode a compressed recording with Web Audio and re-encode it as mono 16-bit PCM WAV. */
export async function convertToWav(recording: Blob): Promise<WavConversion> {
  const data = await recording.arrayBuffer();
  const ctx = createAudioContext();
  try {
    const audio = await decode(ctx, data);
    const channels: Float32Array[] = [];
    for (let c = 0; c < audio.numberOfChannels; c++) channels.push(audio.getChannelData(c));
    const mono = downmixToMono(channels);
    const analysis = analyzeSamples(mono, audio.sampleRate);
    const wav = new Blob([encodeWav(mono, audio.sampleRate)], { type: 'audio/wav' });
    return { wav, sampleRate: audio.sampleRate, durationSec: analysis.durationSec, analysis };
  } finally {
    void ctx.close();
  }
}
