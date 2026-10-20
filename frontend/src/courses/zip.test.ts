import { describe, expect, it } from 'vitest';
import { crc32, createZip } from './zip';

const enc = new TextEncoder();

describe('crc32', () => {
  it('matches the standard check value', () => {
    expect(crc32(enc.encode('123456789'))).toBe(0xcbf43926);
    expect(crc32(new Uint8Array())).toBe(0);
  });
});

describe('createZip (store-only)', () => {
  it('writes local headers, a central directory and the end record', () => {
    const zip = createZip(
      [
        { path: 'README.md', content: '# Hi\n' },
        { path: 'bin/run.sh', content: '#!/bin/sh\necho ok\n', executable: true },
        { path: '', content: 'skipped' },
      ],
      new Date(2024, 0, 2, 3, 4, 6),
    );
    const view = new DataView(zip.buffer, zip.byteOffset, zip.byteLength);
    expect(view.getUint32(0, true)).toBe(0x04034b50);

    const eocd = zip.length - 22;
    expect(view.getUint32(eocd, true)).toBe(0x06054b50);
    expect(view.getUint16(eocd + 10, true)).toBe(2); // entries
    const cdSize = view.getUint32(eocd + 12, true);
    const cdOffset = view.getUint32(eocd + 16, true);
    expect(cdOffset + cdSize).toBe(eocd);

    // First entry: stored, sizes and CRC match the content, name follows the header.
    const data = enc.encode('# Hi\n');
    expect(view.getUint16(8, true)).toBe(0);
    expect(view.getUint32(14, true)).toBe(crc32(data));
    expect(view.getUint32(18, true)).toBe(data.length);
    const nameLen = view.getUint16(26, true);
    expect(new TextDecoder().decode(zip.slice(30, 30 + nameLen))).toBe('README.md');
    expect(new TextDecoder().decode(zip.slice(30 + nameLen, 30 + nameLen + data.length))).toBe('# Hi\n');

    // Second central entry keeps the executable bit and points at its local header.
    const firstCentralLen = 46 + view.getUint16(cdOffset + 28, true);
    const second = cdOffset + firstCentralLen;
    expect(view.getUint32(second, true)).toBe(0x02014b50);
    expect(view.getUint32(second + 38, true) >>> 16).toBe(0o100755);
    const localOffset = view.getUint32(second + 42, true);
    expect(view.getUint32(localOffset, true)).toBe(0x04034b50);
  });

  it('produces a valid empty archive', () => {
    const zip = createZip([]);
    expect(zip.length).toBe(22);
    expect(new DataView(zip.buffer).getUint32(0, true)).toBe(0x06054b50);
  });
});
