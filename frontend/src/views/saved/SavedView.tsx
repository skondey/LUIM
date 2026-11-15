import { useId } from 'react';
import { Link } from 'react-router-dom';
import { getMyLearning, type LearningCourseItem } from '../../learning/api';
import CourseCard from '../shared/CourseCard';
import { coursesForTab } from '../shared/courseOrder';
import ErrorPanel from '../shared/ErrorPanel';
import { SavedCoursesProvider, useSavedCourses } from '../shared/SavedCourses';
import { EXPLORE_PATH } from '../shared/paths';
import { useAsync } from '../shared/useAsync';

/**
 * Saved courses at `/saved` (Req 12.7 to 12.12). The list comes from My learning, filtered to the saved
 * courses. Removing a course takes it off the list at once. A change the server rejects keeps the course
 * and shows a Toast (in the shared save toggle).
 */
export default function SavedView() {
  const baseId = useId();
  const courses = useAsync('saved', async () => (await getMyLearning()).courses);

  return (
    <section aria-labelledby={`${baseId}-heading`} className="space-y-6">
      <header className="space-y-2">
        <p className="eyebrow">Your collection</p>
        <h1 id={`${baseId}-heading`} className="font-heading text-3xl font-semibold text-fg">
          Saved courses
        </h1>
      </header>

      {courses.status === 'loading' && (
        <p role="status" className="text-muted">
          Loading saved courses…
        </p>
      )}
      {courses.status === 'error' && (
        <ErrorPanel message="Your saved courses could not be loaded." onRetry={courses.retry} />
      )}
      {courses.status === 'ready' && (
        <SavedCoursesProvider>
          <SavedList courses={courses.value} />
        </SavedCoursesProvider>
      )}
    </section>
  );
}

function SavedList({ courses }: { courses: LearningCourseItem[] }) {
  const saved = useSavedCourses();
  const visible = coursesForTab(courses, 'saved', (course) => saved.isSaved(course.slug, course.saved));
  if (visible.length === 0) {
    return (
      <div className="card space-y-3">
        <p className="font-heading text-lg text-fg">Nothing saved yet.</p>
        <Link to={EXPLORE_PATH} className="text-sm font-semibold text-fg underline-offset-4 hover:underline">
          Explore course ideas <span aria-hidden="true">→</span>
        </Link>
      </div>
    );
  }
  return (
    <ul className="space-y-4">
      {visible.map((course) => (
        <li key={course.slug}>
          <CourseCard course={course} />
        </li>
      ))}
    </ul>
  );
}
