import { describe, expect, it } from 'vitest';
import { ApiError } from '../../api/client';
import { ACCEPT_ATTR, hasAcceptedExtension, isConsentNotFoundError } from './uploadApi';

describe('upload file filter', () => {
  it('accepts MP4 video and the audio formats the backend sniffs', () => {
    expect(ACCEPT_ATTR).toBe('audio/*,video/mp4,.mp4,.m4a,.mp3,.wav,.flac,.ogg');
    expect(hasAcceptedExtension('Lecture.MP4')).toBe(true);
    expect(hasAcceptedExtension('notes.txt')).toBe(false);
  });
});

describe('isConsentNotFoundError', () => {
  it('matches only the 403 consent-not-found detail', () => {
    const detail = 'no signed consent found for consent_id; sign the consent form first';
    expect(isConsentNotFoundError(new ApiError(403, detail))).toBe(true);
    expect(isConsentNotFoundError(new ApiError(403, 'consent has expired'))).toBe(false);
    expect(isConsentNotFoundError(new ApiError(409, detail))).toBe(false);
    expect(isConsentNotFoundError(new Error(detail))).toBe(false);
  });
});
