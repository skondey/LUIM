/**
 * Certificate helpers: the completion date as the certificate shows it, and the order of the list
 * (Req 17.1, 17.2).
 */
import type { CertificateItem } from '../../learning/api';

const MONTHS = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December',
] as const;

/** `2025-03-05` as "5 March 2025". A value that is not an ISO calendar date is returned unchanged. */
export function formatCertificateDate(isoDate: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate);
  if (!match) return isoDate;
  const month = Number(match[2]);
  if (month < 1 || month > 12) return isoDate;
  return `${Number(match[3])} ${MONTHS[month - 1]} ${match[1]}`;
}

/** Most recent completion first; equal dates by course title, ignoring case; then by slug. */
export function sortCertificates(items: readonly CertificateItem[]): CertificateItem[] {
  return [...items].sort((a, b) => {
    if (a.completed_on !== b.completed_on) return a.completed_on < b.completed_on ? 1 : -1;
    const byTitle = a.title.toLowerCase().localeCompare(b.title.toLowerCase());
    if (byTitle !== 0) return byTitle;
    return a.course_slug.localeCompare(b.course_slug);
  });
}
