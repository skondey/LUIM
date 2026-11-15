/**
 * Ordering and tab membership for My learning and Home (Req 12.2, 12.3, 12.11, 9.5, 9.7).
 */
import type { LearningCourseItem } from '../../learning/api';

export type CourseTab = 'in-progress' | 'completed' | 'saved';

/** Whole-number Course_Progress clamped to 0 to 100. */
export function progressPercent(progress: number): number {
  if (!Number.isFinite(progress)) return 0;
  return Math.min(100, Math.max(0, Math.floor(progress)));
}

export function isCompleted(course: LearningCourseItem): boolean {
  return progressPercent(course.progress) >= 100;
}

/** Newest Learning_Event first; courses without one follow, in title order (ignoring case). */
export function compareCourses(a: LearningCourseItem, b: LearningCourseItem): number {
  const ta = a.last_event_at ? Date.parse(a.last_event_at) : Number.NaN;
  const tb = b.last_event_at ? Date.parse(b.last_event_at) : Number.NaN;
  const hasA = Number.isFinite(ta);
  const hasB = Number.isFinite(tb);
  if (hasA && hasB && ta !== tb) return tb - ta;
  if (hasA !== hasB) return hasA ? -1 : 1;
  const byTitle = a.title.toLowerCase().localeCompare(b.title.toLowerCase());
  if (byTitle !== 0) return byTitle;
  return a.slug.localeCompare(b.slug);
}

export function sortCourses(courses: readonly LearningCourseItem[]): LearningCourseItem[] {
  return [...courses].sort(compareCourses);
}

/** The courses of one My learning tab, in display order. `isSaved` gives the current saved state. */
export function coursesForTab(
  courses: readonly LearningCourseItem[],
  tab: CourseTab,
  isSaved: (course: LearningCourseItem) => boolean,
): LearningCourseItem[] {
  const picked = courses.filter((course) => {
    if (tab === 'completed') return isCompleted(course);
    if (tab === 'saved') return isSaved(course);
    return !isCompleted(course);
  });
  return sortCourses(picked);
}
