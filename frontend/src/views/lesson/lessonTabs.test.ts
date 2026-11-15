import { describe, expect, it } from 'vitest';
import { nextLinkReady, visibleTabs } from './lessonTabs';

describe('visibleTabs', () => {
  it('always shows Lesson and adds only the tabs whose content exists', () => {
    expect(visibleTabs({ video: null, demo: false, lab: false, quiz: false }).map((t) => t.id)).toEqual(['lesson']);
    expect(visibleTabs({ video: 'videos/a.mp4', demo: true, lab: false, quiz: true }).map((t) => t.id)).toEqual([
      'lesson',
      'demo',
      'check',
    ]);
  });
});

describe('nextLinkReady', () => {
  it('needs a completion and a submitted quiz when the lesson has one', () => {
    const plain = { video: null, demo: false, lab: false, quiz: false };
    const withQuiz = { ...plain, quiz: true };
    expect(nextLinkReady(plain, false, false)).toBe(false);
    expect(nextLinkReady(plain, true, false)).toBe(true);
    expect(nextLinkReady(withQuiz, true, false)).toBe(false);
    expect(nextLinkReady(withQuiz, true, true)).toBe(true);
  });

  it('keeps the link hidden for a lesson with a lab, since no lab pass is reported', () => {
    expect(nextLinkReady({ video: null, demo: false, lab: true, quiz: false }, true, true)).toBe(false);
  });
});
