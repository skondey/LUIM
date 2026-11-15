import { useId } from 'react';
import { Link } from 'react-router-dom';
import type { LearningCourseItem } from '../../learning/api';
import CourseCard from '../shared/CourseCard';
import { isCompleted, sortCourses } from '../shared/courseOrder';
import ErrorPanel from '../shared/ErrorPanel';
import { CREATE_PATH, MY_LEARNING_PATH } from '../shared/paths';
import type { AsyncResult } from '../shared/useAsync';

const PICK_UP_LIMIT = 2;

/** Up to two courses below 100%, newest activity first (Req 9.5, 9.6). */
export default function PickUpPanel({ courses }: { courses: AsyncResult<LearningCourseItem[]> }) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="space-y-4">
      <h2 id={headingId} className="font-heading text-xl font-semibold text-fg">
        Pick up where you left off
      </h2>
      {courses.status === 'loading' && <p role="status" className="text-sm text-muted">Loading your courses…</p>}
      {courses.status === 'error' && (
        <ErrorPanel message="Your courses could not be loaded." onRetry={courses.retry} />
      )}
      {courses.status === 'ready' && <PickUpList courses={courses.value} />}
      <Link to={MY_LEARNING_PATH} className="inline-block text-sm font-semibold text-fg underline-offset-4 hover:underline">
        My learning →
      </Link>
    </section>
  );
}

function PickUpList({ courses }: { courses: LearningCourseItem[] }) {
  const open = sortCourses(courses.filter((course) => !isCompleted(course))).slice(0, PICK_UP_LIMIT);
  if (open.length === 0) {
    return (
      <div className="card flex flex-col items-start gap-3">
        <p className="font-heading text-lg text-fg">Your next chapter is waiting.</p>
        <Link to={CREATE_PATH} className="btn-accent">
          Start a new course
        </Link>
      </div>
    );
  }
  return (
    <ul className="space-y-4">
      {open.map((course) => (
        <li key={course.slug}>
          <CourseCard course={course} />
        </li>
      ))}
    </ul>
  );
}
