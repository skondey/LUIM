import { useId } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { withTimeout } from '../../api/timeout';
import { useBranding } from '../../branding/brandingContext';
import { getMyLearning, type LearningCourseItem } from '../../learning/api';
import { getCatalogue, type CatalogueCourse } from '../../pages/billing/billingApi';
import { CatalogueCard } from '../../pages/billing/CataloguePage';
import BuyCourseLink from '../shared/BuyCourseLink';
import CourseCard from '../shared/CourseCard';
import ErrorPanel from '../shared/ErrorPanel';
import IdeaCards from '../shared/IdeaCards';
import { SavedCoursesProvider } from '../shared/SavedCourses';
import { CREATE_PATH } from '../shared/paths';
import { topicsOf } from '../shared/topics';
import { useAsync, type AsyncResult } from '../shared/useAsync';
import { exploreRows, type ExploreRow } from './exploreRows';

/** Limit for the Explore course list (Req 16.7). */
export const CATALOGUE_TIMEOUT_MS = 10_000;

interface ExploreData {
  catalogue: CatalogueCourse[];
  mine: LearningCourseItem[];
}

/** Loads the Catalogue and the caller's My learning list together. Either failure fails the list. */
async function loadExplore(): Promise<ExploreData> {
  const [catalogue, mine] = await Promise.all([
    withTimeout(CATALOGUE_TIMEOUT_MS, () => getCatalogue()),
    withTimeout(CATALOGUE_TIMEOUT_MS, async () => (await getMyLearning()).courses),
  ]);
  return { catalogue, mine };
}

/**
 * The Explore view for a signed-in user (Req 16). Idea cards and the "Something else on your mind?"
 * panel load without the course list, so a failed course list leaves them usable.
 */
export default function ExploreView() {
  const navigate = useNavigate();
  const baseId = useId();
  const { values } = useBranding();
  const topics = topicsOf(values);
  const explore = useAsync('explore', loadExplore);

  // An Inspiration_Topic opens the Create view with the topic as the goal and does not submit it (Req 16.3).
  const createFromTopic = (label: string) => navigate(CREATE_PATH, { state: { goal: label } });

  return (
    <section aria-labelledby={`${baseId}-heading`} className="space-y-8">
      <header className="space-y-2">
        <p className="eyebrow">Follow your curiosity</p>
        <h1 id={`${baseId}-heading`} className="font-heading text-3xl font-semibold text-fg">
          A world of things to learn.
        </h1>
      </header>

      {topics.length > 0 && (
        <section aria-labelledby={`${baseId}-ideas`} className="space-y-4">
          <h2 id={`${baseId}-ideas`} className="font-heading text-xl font-semibold text-fg">
            Pick an idea to start
          </h2>
          <IdeaCards topics={topics} onSelect={createFromTopic} />
        </section>
      )}

      <section aria-labelledby={`${baseId}-courses`} className="space-y-4">
        <h2 id={`${baseId}-courses`} className="font-heading text-xl font-semibold text-fg">
          Courses
        </h2>
        <CourseList state={explore} />
      </section>

      <section aria-labelledby={`${baseId}-other`} className="card space-y-3">
        <h2 id={`${baseId}-other`} className="font-heading text-lg font-semibold text-fg">
          Something else on your mind?
        </h2>
        <p className="text-muted">Describe what you want to learn, and build a course around it.</p>
        <button type="button" onClick={() => navigate(CREATE_PATH)} className="btn-accent">
          Start a new course
        </button>
      </section>
    </section>
  );
}

function CourseList({ state }: { state: AsyncResult<ExploreData> }) {
  if (state.status === 'loading') {
    return (
      <p role="status" className="text-muted">
        Loading courses…
      </p>
    );
  }
  if (state.status === 'error') {
    return <ErrorPanel message="The courses could not be loaded." onRetry={state.retry} />;
  }
  const rows = exploreRows(state.value.catalogue, state.value.mine);
  if (rows.length === 0) {
    return <EmptyCourses />;
  }
  return (
    <SavedCoursesProvider>
      <ul className="grid gap-4 tablet:grid-cols-2">
        {rows.map((row) => (
          <li key={row.course.slug}>
            <ExploreCard row={row} />
          </li>
        ))}
      </ul>
    </SavedCoursesProvider>
  );
}

function ExploreCard({ row }: { row: ExploreRow }) {
  if (row.kind === 'owned') return <CourseCard course={row.course} />;
  return <CatalogueCard course={row.course} action={<BuyCourseLink planId={row.course.plan_id} />} />;
}

function EmptyCourses() {
  return (
    <div className="card space-y-3">
      <p className="font-heading text-lg text-fg">No courses are available yet.</p>
      <Link to={CREATE_PATH} className="text-sm font-semibold text-fg underline-offset-4 hover:underline">
        Create a course
      </Link>
    </div>
  );
}
