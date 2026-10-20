import { beforeEach, describe, expect, it } from 'vitest';
import {
  fallbackDisplayName,
  getDefaultVoiceId,
  getLastRunId,
  runIdFromPath,
  setDefaultVoiceId,
  setLastRunId,
} from './preferences';

describe('preferences', () => {
  beforeEach(() => localStorage.clear());

  it('stores the default voice per user and clears it with null', () => {
    setDefaultVoiceId('u1', 'v1');
    expect(getDefaultVoiceId('u1')).toBe('v1');
    expect(getDefaultVoiceId('u2')).toBeNull();
    setDefaultVoiceId('u1', null);
    expect(getDefaultVoiceId('u1')).toBeNull();
  });

  it('remembers the last run id', () => {
    setLastRunId('u1', 'r1');
    expect(getLastRunId('u1')).toBe('r1');
  });

  it('extracts run ids from run paths only', () => {
    expect(runIdFromPath('/runs/abc%20d')).toBe('abc d');
    expect(runIdFromPath('/runs/abc/')).toBe('abc');
    expect(runIdFromPath('/runs')).toBeNull();
    expect(runIdFromPath('/courses/abc')).toBeNull();
  });

  it('derives a display name from the email', () => {
    expect(fallbackDisplayName('jane.doe@example.com')).toBe('Jane Doe');
    expect(fallbackDisplayName(undefined)).toBe('');
  });
});
