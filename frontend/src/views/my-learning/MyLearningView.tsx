import { useId, useRef, useState, type KeyboardEvent } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { getMyLearning, type LearningCourseItem } from '../../learning/api';
import CourseCard from '../shared/CourseCard';
import { coursesForTab, type CourseTab } from '../shared/courseOrder';
import ErrorPanel from '../shared/ErrorPanel';
import { SavedCoursesProvider, useSavedCourses } from '../shared/SavedCourses';
import { CREATE_PATH, EXPLORE_PATH } from '../shared/paths';
import { nextTabIndex } from '../shared/tabs';
import { useAsync } from '../shared/useAsync';

const TABS: readonly { id: CourseTab; label: string }[] = [
  { id: 'in-progress', label: 'In progress' },
  { id: 'completed', label: 'Completed' },
  { id: 'saved', label: 'Saved' },
];

/** My learning at `/courses` (Req 12). */
export default function MyLearningView() {
  const navigate = useNavigate();
  const baseId = useId();
  const courses = useAsync('my-learning', async () => (await getMyLearning()).courses);

  return (
    <section aria-labelledby={`${baseId}-heading`} className="space-y-6">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="space-y-2">
          <p className="eyebrow">One step closer</p>
          <h1 id={`${baseId}-heading`} className="font-heading text-3xl font-semibold text-fg">
            Your learning journey.
          </h1>
          <p className="text-muted">Every lesson is a little progress. Keep going.</p>
        </div>
        <button type="button" onClick={() => navigate(CREATE_PATH)} className="btn-accent">
          + New course
        </button>
      </header>

      {courses.status === 'loading' && <p role="status" className="text-sm text-muted">Loading your courses…</p>}
      {courses.status === 'error' && (
        <ErrorPanel message="Your courses could not be loaded." onRetry={courses.retry} />
      )}
      {courses.status === 'ready' && (
        <SavedCoursesProvider>
          <CourseTabs courses={courses.value} baseId={baseId} />
        </SavedCoursesProvider>
      )}
    </section>
  );
}

function CourseTabs({ courses, baseId }: { courses: LearningCourseItem[]; baseId: string }) {
  const [selected, setSelected] = useState(0);
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const saved = useSavedCourses();
  const tab = TABS[selected];
  const visible = coursesForTab(courses, tab.id, (course) => saved.isSaved(course.slug, course.saved));

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const next = nextTabIndex(selected, event.key, TABS.length);
    if (next === null) return;
    event.preventDefault();
    tabRefs.current[next]?.focus();
  };

  return (
    <div className="space-y-6">
      <div role="tablist" aria-label="My learning" onKeyDown={onKeyDown} className="flex flex-wrap gap-2">
        {TABS.map((item, index) => {
          const active = index === selected;
          return (
            <button
              key={item.id}
              ref={(el) => {
                tabRefs.current[index] = el;
              }}
              type="button"
              role="tab"
              id={`${baseId}-tab-${item.id}`}
              aria-selected={active}
              aria-controls={`${baseId}-panel`}
              tabIndex={active ? 0 : -1}
              onClick={() => setSelected(index)}
              className={active ? 'btn-primary' : 'btn-secondary'}
            >
              {item.label}
            </button>
          );
        })}
      </div>

      <div role="tabpanel" id={`${baseId}-panel`} aria-labelledby={`${baseId}-tab-${tab.id}`}>
        {visible.length === 0 ? (
          <div className="card space-y-3">
            <p className="font-heading text-lg text-fg">Your next chapter is waiting.</p>
            <Link to={EXPLORE_PATH} className="text-sm font-semibold text-fg underline-offset-4 hover:underline">
              Explore course ideas →
            </Link>
          </div>
        ) : (
          <ul className="space-y-4">
            {visible.map((course) => (
              <li key={course.slug}>
                <CourseCard course={course} />
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
