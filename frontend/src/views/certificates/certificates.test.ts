import { describe, expect, it } from 'vitest';
import type { CertificateItem } from '../../learning/api';
import { formatCertificateDate, sortCertificates } from './certificates';

const cert = (course_slug: string, title: string, completed_on: string): CertificateItem => ({ course_slug, title, completed_on });

describe('formatCertificateDate', () => {
  it('writes the day without a leading zero, the full month and the year', () => {
    expect(formatCertificateDate('2025-03-05')).toBe('5 March 2025');
    expect(formatCertificateDate('2024-12-31')).toBe('31 December 2024');
  });

  it('returns a value that is not an ISO calendar date unchanged', () => {
    expect(formatCertificateDate('5 March 2025')).toBe('5 March 2025');
    expect(formatCertificateDate('2025-13-01')).toBe('2025-13-01');
  });
});

describe('sortCertificates', () => {
  it('puts the most recent completion first, then title order ignoring case for equal dates', () => {
    const sorted = sortCertificates([
      cert('b', 'beta', '2025-01-01'),
      cert('c', 'Zeta', '2025-03-05'),
      cert('a', 'alpha', '2025-03-05'),
    ]);
    expect(sorted.map((item) => item.course_slug)).toEqual(['a', 'c', 'b']);
  });
});
