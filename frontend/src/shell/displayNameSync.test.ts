import { describe, expect, it, vi } from 'vitest';
import { startDisplayNameSync } from './displayNameSync';

describe('startDisplayNameSync', () => {
  it('sends nothing when the server already holds a Display_Name', () => {
    const put = vi.fn(async (name: string) => name);
    const result = startDisplayNameSync({ userId: 'u-stored', storedOnServer: true, localName: 'Ada', put });
    expect(result).toBeNull();
    expect(put).not.toHaveBeenCalled();
  });

  it('sends nothing when the local value is not a valid name', () => {
    const put = vi.fn(async (name: string) => name);
    expect(startDisplayNameSync({ userId: 'u-empty', storedOnServer: false, localName: '   ', put })).toBeNull();
    expect(startDisplayNameSync({ userId: 'u-none', storedOnServer: false, localName: null, put })).toBeNull();
    expect(put).not.toHaveBeenCalled();
  });

  it('sends one save with the trimmed value and reports the stored name', async () => {
    const put = vi.fn(async (name: string) => name);
    const pending = startDisplayNameSync({ userId: 'u-once', storedOnServer: false, localName: '  Ada  ', put });
    expect(pending).not.toBeNull();
    await expect(pending).resolves.toEqual({ ok: true, name: 'Ada' });
    expect(put).toHaveBeenCalledTimes(1);
    expect(put).toHaveBeenCalledWith('Ada');
  });

  it('does not send a second save for the same user in the same page load', () => {
    const put = vi.fn(async (name: string) => name);
    startDisplayNameSync({ userId: 'u-twice', storedOnServer: false, localName: 'Ada', put });
    const second = startDisplayNameSync({ userId: 'u-twice', storedOnServer: false, localName: 'Ada', put });
    expect(second).toBeNull();
    expect(put).toHaveBeenCalledTimes(1);
  });

  it('reports a failed save and keeps the local value for this start', async () => {
    const put = vi.fn(async () => {
      throw new Error('503');
    });
    const pending = startDisplayNameSync({ userId: 'u-fail', storedOnServer: false, localName: 'Ada', put });
    await expect(pending).resolves.toEqual({ ok: false });
  });

  it('treats a synchronous throw from the save as a failed save', async () => {
    const put = vi.fn((): Promise<string> => {
      throw new Error('boom');
    });
    const pending = startDisplayNameSync({ userId: 'u-throw', storedOnServer: false, localName: 'Ada', put });
    await expect(pending).resolves.toEqual({ ok: false });
  });
});
