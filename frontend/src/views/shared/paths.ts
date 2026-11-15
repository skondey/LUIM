/**
 * Dashboard paths the views link to, and the course-route matcher the Dashboard_Shell uses to
 * choose the course denial page (Req 13.6, 13.8).
 */

export const HOME_PATH = '/';
export const CREATE_PATH = '/courses/new';
export const MY_LEARNING_PATH = '/courses';
export const EXPLORE_PATH = '/catalogue';
export const CERTIFICATES_PATH = '/certificates';
export const ASSISTANT_PATH = '/assistant';
export const PRICING_PATH = '/pricing';

/** Course outline: `/courses/:slug`. */
export function courseHref(slug: string): string {
  return `/courses/${encodeURIComponent(slug)}`;
}

/** Lesson view: `/courses/:slug/lessons/:lessonId`. */
export function lessonHref(slug: string, lessonId: string): string {
  return `${courseHref(slug)}/lessons/${encodeURIComponent(lessonId)}`;
}

/** Capstone view: `/courses/:slug/capstone`. */
export function capstoneHref(slug: string): string {
  return `${courseHref(slug)}/capstone`;
}

/** True for a lesson path. The lesson view decides between a Preview_Lesson and the purchase prompt (Req 14.11). */
export function isLessonRoute(pathname: string): boolean {
  return /^\/courses\/[^/]+\/lessons\/[^/]+\/?$/.test(pathname);
}

/**
 * The course slug of a course-page path (`/courses/:slug`, `/courses/:slug/lessons/:id`,
 * `/courses/:slug/capstone`), or `null` for any other path. `/courses/new` is the Create view,
 * not a course.
 */
export function courseRouteSlug(pathname: string): string | null {
  const match = /^\/courses\/([^/]+)(?:\/capstone|\/lessons\/[^/]+)?\/?$/.exec(pathname);
  if (!match) return null;
  let slug: string;
  try {
    slug = decodeURIComponent(match[1]);
  } catch {
    return null;
  }
  return slug === 'new' ? null : slug;
}
