import { describe, expect, it } from 'vitest';
import { downmixToMono, encodeWav, floatTo16BitPcm, WAV_HEADER_BYTES } from './wav';

function ascii(view: DataView, offset: number, length: number): string {
  let s = '';
  for (let i = 0; i < length; i++) s += String.fromCharCode(view.getUint8(offset + i));
  return s;
}

describe('floatTo16BitPcm', () => {
  it('maps full scale and zero correctly', () => {
    expect(floatTo16BitPcm(0)).toBe(0);
    expect(floatTo16BitPcm(1)).toBe(32767);
    expect(floatTo16BitPcm(-1)).toBe(-32768);
  });

  it('clamps out-of-range values and treats NaN as silence', () => {
    expect(floatTo16BitPcm(2.5)).toBe(32767);
    expect(floatTo16BitPcm(-3)).toBe(-32768);
    expect(floatTo16BitPcm(Number.NaN)).toBe(0);
  });
});

describe('encodeWav', () => {
  it('writes a valid 44-byte PCM header for mono audio', () => {
    const samples = new Float32Array([0, 0.5, -0.5, 1]);
    const buf = encodeWav(samples, 48000);
    const view = new DataView(buf);

    expect(ascii(view, 0, 4)).toBe('RIFF');
    expect(view.getUint32(4, true)).toBe(36 + samples.length * 2);
    expect(ascii(view, 8, 4)).toBe('WAVE');
    expect(ascii(view, 12, 4)).toBe('fmt ');
    expect(view.getUint32(16, true)).toBe(16);
    expect(view.getUint16(20, true)).toBe(1); // PCM
    expect(view.getUint16(22, true)).toBe(1); // channels
    expect(view.getUint32(24, true)).toBe(48000);
    expect(view.getUint32(28, true)).toBe(48000 * 2); // byte rate
    expect(view.getUint16(32, true)).toBe(2); // block align
    expect(view.getUint16(34, true)).toBe(16); // bits per sample
    expect(ascii(view, 36, 4)).toBe('data');
    expect(view.getUint32(40, true)).toBe(samples.length * 2);
  });

  it('has total length = header + 2 bytes per sample per channel', () => {
    expect(encodeWav(new Float32Array(1000), 16000).byteLength).toBe(WAV_HEADER_BYTES + 2000);
    expect(encodeWav([new Float32Array(10), new Float32Array(10)], 44100).byteLength).toBe(WAV_HEADER_BYTES + 40);
    expect(encodeWav(new Float32Array(0), 22050).byteLength).toBe(WAV_HEADER_BYTES);
  });

  it('writes little-endian samples and interleaves stereo', () => {
    const left = new Float32Array([1, 0]);
    const right = new Float32Array([-1, 0.5]);
    const view = new DataView(encodeWav([left, right], 8000));
    expect(view.getUint16(22, true)).toBe(2);
    expect(view.getUint16(32, true)).toBe(4);
    expect(view.getInt16(44, true)).toBe(32767); // L0
    expect(view.getInt16(46, true)).toBe(-32768); // R0
    expect(view.getInt16(48, true)).toBe(0); // L1
    expect(view.getInt16(50, true)).toBe(Math.round(0.5 * 0x7fff)); // R1
  });

  it('rejects invalid input', () => {
    expect(() => encodeWav(new Float32Array(4), 0)).toThrow();
    expect(() => encodeWav(new Float32Array(4), 44100.5)).toThrow();
    expect(() => encodeWav([], 44100)).toThrow();
    expect(() => encodeWav([new Float32Array(2), new Float32Array(3)], 44100)).toThrow();
  });
});

describe('downmixToMono', () => {
  it('averages channels', () => {
    const mono = downmixToMono([new Float32Array([1, 0.5]), new Float32Array([0, -0.5])]);
    expect(Array.from(mono)).toEqual([0.5, 0]);
  });
});
