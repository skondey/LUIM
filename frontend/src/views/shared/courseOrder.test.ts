import { describe, expect, it } from 'vitest';
import type { LearningCourseItem } from '../../learning/api';
import { coursesForTab, isCompleted, progressPercent, sortCourses } from './courseOrder';

function course(overrides: Partial<LearningCourseItem> & Pick<LearningCourseItem, 'slug' | 'title'>): LearningCourseItem {
  return {
    level: null,
    hours: null,
    seasons: 1,
    icon: '',
    progress: 0,
    last_event_at: null,
    saved: false,
    completed_on: null,
    ...overrides,
  };
}

describe('progressPercent', () => {
  it('rounds down and keeps the value between 0 and 100', () => {
    expect(progressPercent(42.9)).toBe(42);
    expect(progressPercent(-5)).toBe(0);
    expect(progressPercent(140)).toBe(100);
    expect(progressPercent(Number.NaN)).toBe(0);
  });

  it('treats only 100 as completed', () => {
    expect(isCompleted(course({ slug: 'a', title: 'A', progress: 99 }))).toBe(false);
    expect(isCompleted(course({ slug: 'a', title: 'A', progress: 100 }))).toBe(true);
  });
});

describe('sortCourses', () => {
  it('puts the newest Learning_Event first and courses without one after them in title order', () => {
    const sorted = sortCourses([
      course({ slug: 'z', title: 'Zebra' }),
      course({ slug: 'old', title: 'Old', last_event_at: '2025-01-01T10:00:00Z' }),
      course({ slug: 'b', title: 'bravo' }),
      course({ slug: 'new', title: 'New', last_event_at: '2025-03-01T10:00:00Z' }),
      course({ slug: 'a', title: 'Alpha' }),
    ]);
    expect(sorted.map((item) => item.slug)).toEqual(['new', 'old', 'a', 'b', 'z']);
  });
});

describe('coursesForTab', () => {
  const items = [
    course({ slug: 'open', title: 'Open', progress: 40 }),
    course({ slug: 'done', title: 'Done', progress: 100 }),
    course({ slug: 'kept', title: 'Kept', progress: 0, saved: true }),
  ];
  const savedState = (item: LearningCourseItem) => item.saved;

  it('lists below-100% courses under In progress, including those with no progress', () => {
    expect(coursesForTab(items, 'in-progress', savedState).map((i) => i.slug)).toEqual(['kept', 'open']);
  });

  it('lists only 100% courses under Completed', () => {
    expect(coursesForTab(items, 'completed', savedState).map((i) => i.slug)).toEqual(['done']);
  });

  it('uses the effective saved state for the Saved tab', () => {
    expect(coursesForTab(items, 'saved', (item) => item.slug === 'open').map((i) => i.slug)).toEqual(['open']);
  });
});
