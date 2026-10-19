/**
 * Pure TypeScript encoder for 16-bit PCM RIFF/WAVE files.
 * No DOM dependencies, so it is unit-testable in any environment.
 */

export const WAV_HEADER_BYTES = 44;
const BITS_PER_SAMPLE = 16;
const BYTES_PER_SAMPLE = BITS_PER_SAMPLE / 8;

/** Convert one float sample in [-1, 1] to a signed 16-bit integer (clamped, NaN -> 0). */
export function floatTo16BitPcm(sample: number): number {
  if (Number.isNaN(sample)) return 0;
  const s = Math.max(-1, Math.min(1, sample));
  return s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7fff);
}

/** Average all channels into one mono channel. */
export function downmixToMono(channels: readonly Float32Array[]): Float32Array {
  if (channels.length === 0) return new Float32Array(0);
  if (channels.length === 1) return channels[0];
  const length = channels[0].length;
  const out = new Float32Array(length);
  for (const ch of channels) {
    if (ch.length !== length) throw new Error('All channels must have the same length');
    for (let i = 0; i < length; i++) out[i] += ch[i];
  }
  for (let i = 0; i < length; i++) out[i] /= channels.length;
  return out;
}

function writeAscii(view: DataView, offset: number, text: string): void {
  for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i));
}

/**
 * Encode float PCM into a WAV file.
 * @param samples mono samples, or one Float32Array per channel (interleaved on write)
 * @param sampleRate samples per second, positive integer
 */
export function encodeWav(samples: Float32Array | readonly Float32Array[], sampleRate: number): ArrayBuffer {
  const channels: readonly Float32Array[] = samples instanceof Float32Array ? [samples] : samples;
  if (channels.length === 0) throw new Error('At least one channel is required');
  if (!Number.isInteger(sampleRate) || sampleRate <= 0) {
    throw new Error(`Invalid sample rate: ${sampleRate}`);
  }
  const frames = channels[0].length;
  if (channels.some((ch) => ch.length !== frames)) {
    throw new Error('All channels must have the same length');
  }

  const numChannels = channels.length;
  const blockAlign = numChannels * BYTES_PER_SAMPLE;
  const dataSize = frames * blockAlign;
  const buffer = new ArrayBuffer(WAV_HEADER_BYTES + dataSize);
  const view = new DataView(buffer);

  // RIFF chunk descriptor
  writeAscii(view, 0, 'RIFF');
  view.setUint32(4, 36 + dataSize, true);
  writeAscii(view, 8, 'WAVE');
  // fmt sub-chunk
  writeAscii(view, 12, 'fmt ');
  view.setUint32(16, 16, true); // sub-chunk size for PCM
  view.setUint16(20, 1, true); // audio format 1 = PCM
  view.setUint16(22, numChannels, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * blockAlign, true); // byte rate
  view.setUint16(32, blockAlign, true);
  view.setUint16(34, BITS_PER_SAMPLE, true);
  // data sub-chunk
  writeAscii(view, 36, 'data');
  view.setUint32(40, dataSize, true);

  let offset = WAV_HEADER_BYTES;
  for (let i = 0; i < frames; i++) {
    for (let c = 0; c < numChannels; c++) {
      view.setInt16(offset, floatTo16BitPcm(channels[c][i]), true);
      offset += BYTES_PER_SAMPLE;
    }
  }
  return buffer;
}
