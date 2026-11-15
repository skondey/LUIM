import { describe, expect, it } from 'vitest';
import type { LearningCourseItem } from '../../learning/api';
import type { CatalogueCourse } from '../../pages/billing/billingApi';
import { exploreRows } from './exploreRows';

const catalogue = (slug: string, title: string): CatalogueCourse => ({
  slug,
  title,
  summary: '',
  level: null,
  lesson_count: 0,
  duration_minutes: 0,
  thumbnail: null,
  plan_id: `plan-${slug}`,
  price: '12.00',
  currency: 'EUR',
});

const mine = (slug: string, progress: number): LearningCourseItem => ({
  slug,
  title: slug,
  level: null,
  hours: null,
  seasons: 1,
  icon: '',
  progress,
  last_event_at: null,
  saved: false,
  completed_on: null,
});

describe('exploreRows', () => {
  it('keeps the Catalogue order and gives progress only to courses on My learning', () => {
    const rows = exploreRows([catalogue('docker', 'Docker'), catalogue('kubernetes', 'Kubernetes')], [mine('kubernetes', 40)]);
    expect(rows.map((row) => row.kind)).toEqual(['offer', 'owned']);
    expect(rows[1]).toEqual({ kind: 'owned', course: mine('kubernetes', 40) });
    expect(rows[0]).toEqual({ kind: 'offer', course: catalogue('docker', 'Docker') });
  });

  it('leaves out My learning courses that are not in the Catalogue', () => {
    const rows = exploreRows([catalogue('docker', 'Docker')], [mine('custom-only', 10)]);
    expect(rows).toEqual([{ kind: 'offer', course: catalogue('docker', 'Docker') }]);
  });

  it('returns no rows for an empty Catalogue', () => {
    expect(exploreRows([], [mine('docker', 100)])).toEqual([]);
  });
});
