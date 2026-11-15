import { useId } from 'react';
import { Link } from 'react-router-dom';
import type { LearningCourseItem } from '../../learning/api';
import { progressPercent, sortCourses } from '../shared/courseOrder';
import ErrorPanel from '../shared/ErrorPanel';
import { courseHref } from '../shared/paths';
import type { AsyncResult } from '../shared/useAsync';

const PATH_LIMIT = 3;

/** Up to three courses from My learning, completed ones included. Hidden when My learning is empty (Req 9.7). */
export default function LearningPathPanel({ courses }: { courses: AsyncResult<LearningCourseItem[]> }) {
  const headingId = useId();
  if (courses.status === 'ready' && courses.value.length === 0) return null;

  return (
    <section aria-labelledby={headingId} className="card space-y-3">
      <h2 id={headingId} className="font-heading text-lg font-semibold text-fg">
        Your learning path
      </h2>
      {courses.status === 'loading' && <p role="status" className="text-sm text-muted">Loading your path…</p>}
      {courses.status === 'error' && (
        <ErrorPanel message="Your learning path could not be loaded." onRetry={courses.retry} />
      )}
      {courses.status === 'ready' && (
        <ul className="divide-y divide-line">
          {sortCourses(courses.value)
            .slice(0, PATH_LIMIT)
            .map((course) => (
              <li key={course.slug} className="flex items-center gap-3 py-3">
                {course.icon && (
                  <span aria-hidden="true" className="icon-tile text-base">
                    {course.icon}
                  </span>
                )}
                <Link to={courseHref(course.slug)} className="min-w-0 flex-1 text-fg hover:underline">
                  <span className="block break-words font-semibold">{course.title}</span>
                  <span className="block text-xs text-muted">{progressPercent(course.progress)}% complete</span>
                </Link>
              </li>
            ))}
        </ul>
      )}
    </section>
  );
}
