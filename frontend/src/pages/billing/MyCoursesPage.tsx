import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { SafeText } from '../../components/SafeText';
import { getMyCourses, type MyCoursesResponse } from './billingApi';
import { CARD_CLASS, HEADING_CLASS, PAGE_CLASS, PRIMARY_BUTTON_CLASS, SECONDARY_LINK_CLASS, plural } from './CataloguePage';

export const NO_COURSES_MESSAGE = 'You have no courses yet.';

type LoadState = { kind: 'loading' } | { kind: 'ready'; data: MyCoursesResponse } | { kind: 'error' };

function courseHref(slug: string): string {
  return `/courses/${encodeURIComponent(slug)}`;
}

/**
 * My courses (Req 10.3, 10.4): the caller's Catalogue and custom courses from
 * `GET /api/me/courses`, plus the Preview_Lessons of listed courses. Access is still
 * enforced by the course page and its APIs.
 */
export default function MyCoursesPage() {
  const [state, setState] = useState<LoadState>({ kind: 'loading' });

  const load = useCallback(() => {
    setState({ kind: 'loading' });
    getMyCourses()
      .then((data) => setState({ kind: 'ready', data }))
      .catch(() => setState({ kind: 'error' }));
  }, []);

  useEffect(load, [load]);

  const ready = state.kind === 'ready' ? state.data : null;
  const previews = ready ? ready.previews.filter((p) => p.lesson_ids.length > 0) : [];

  return (
    <main className={PAGE_CLASS}>
      <h1 className={HEADING_CLASS}>My courses</h1>

      <div className="mt-6">
        {state.kind === 'loading' && (
          <p role="status" className="text-slate-700">
            Loading your courses…
          </p>
        )}
        {state.kind === 'error' && (
          <div role="alert" className="flex items-center gap-4 text-red-700">
            <span>Your courses could not be loaded.</span>
            <button type="button" onClick={load} className={PRIMARY_BUTTON_CLASS}>
              Try again
            </button>
          </div>
        )}

        {ready && ready.courses.length === 0 && (
          <p className="text-slate-700">
            <span>{NO_COURSES_MESSAGE}</span>{' '}
            <Link to="/catalogue" className={SECONDARY_LINK_CLASS}>
              Browse the catalogue
            </Link>
          </p>
        )}

        {ready && ready.courses.length > 0 && (
          <ul className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
            {ready.courses.map((course) => (
              <li key={course.slug} className={CARD_CLASS}>
                <p className="text-xs uppercase text-slate-500">{course.kind === 'custom' ? 'Custom course' : 'Catalogue course'}</p>
                <h2 className="mt-1 font-heading text-lg font-semibold text-brand-navy">
                  <Link to={courseHref(course.slug)} className="hover:underline">
                    <SafeText text={course.title} />
                  </Link>
                </h2>
                <SafeText as="p" text={course.summary} className="mt-2 text-sm text-slate-700" />
                <p className="mt-3 text-sm text-slate-700">
                  {plural(course.lesson_count, 'lesson', 'lessons')} · {plural(course.duration_minutes, 'minute', 'minutes')}
                </p>
              </li>
            ))}
          </ul>
        )}

        {previews.length > 0 && (
          <section aria-labelledby="previews-heading" className="mt-8">
            <h2 id="previews-heading" className="mb-4 font-heading text-xl font-semibold text-brand-navy">
              Preview lessons
            </h2>
            <ul className="space-y-2">
              {previews.map((preview) => (
                <li key={preview.slug} className="text-slate-700">
                  <Link to={courseHref(preview.slug)} className={SECONDARY_LINK_CLASS}>
                    <SafeText text={preview.title} />
                  </Link>{' '}
                  <span className="text-sm">({plural(preview.lesson_ids.length, 'free lesson', 'free lessons')})</span>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
    </main>
  );
}
