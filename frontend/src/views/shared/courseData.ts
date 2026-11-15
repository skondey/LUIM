/**
 * Course structure loading for the outline, lesson and capstone views. A course that takes longer
 * than 10 s to load fails (Req 13.9).
 */
import { getCourse, type CourseDetail } from '../../api/courses';
import { withTimeout } from '../../api/timeout';

export const COURSE_LOAD_TIMEOUT_MS = 10_000;

/** `GET /api/courses/{slug}` with the 10 s limit. Rejects with the API error on failure. */
export function loadCourseDetail(slug: string): Promise<CourseDetail> {
  return withTimeout(COURSE_LOAD_TIMEOUT_MS, (signal) => getCourse(slug, signal));
}
