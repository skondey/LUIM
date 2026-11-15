import { Link, useParams } from 'react-router-dom';
import type { CourseDetail } from '../../api/courses';
import type { Assessment } from '../../courses/assessment';
import AssessmentView from '../../courses/AssessmentView';
import { CAPSTONE_PATH } from '../../courses/assessment';
import { getAssessment } from '../../courses/labApi';
import ErrorPanel from '../shared/ErrorPanel';
import { loadCourseDetail } from '../shared/courseData';
import { courseHref, MY_LEARNING_PATH } from '../shared/paths';
import { statusOf, useAsync } from '../shared/useAsync';

type CapstoneResult =
  | { kind: 'ready'; title: string; assessment: Assessment }
  | { kind: 'none' }
  | { kind: 'not-found' };

async function loadCapstone(slug: string): Promise<CapstoneResult> {
  let detail: CourseDetail;
  try {
    detail = await loadCourseDetail(slug);
  } catch (error) {
    if (statusOf(error) === 404) return { kind: 'not-found' };
    throw error;
  }
  const capstone = detail.course.capstone;
  if (!capstone) return { kind: 'none' };
  const assessment = await getAssessment(slug, CAPSTONE_PATH);
  return { kind: 'ready', title: capstone.title || 'Capstone', assessment };
}

/** The capstone at `/courses/:slug/capstone`, shown with the existing assessment view (Req 13.5). */
export default function CapstoneView() {
  const { slug = '' } = useParams();
  const capstone = useAsync(slug, () => loadCapstone(slug));

  if (capstone.status === 'loading') {
    return (
      <p role="status" className="py-8 text-center text-sm text-muted">
        Loading capstone…
      </p>
    );
  }
  if (capstone.status === 'error') {
    return <ErrorPanel message="The capstone could not be loaded." onRetry={capstone.retry} />;
  }
  if (capstone.value.kind === 'not-found') {
    return (
      <section aria-labelledby="capstone-not-found" className="card space-y-4">
        <h1 id="capstone-not-found" className="font-heading text-2xl font-semibold text-fg">
          Course not found
        </h1>
        <Link to={MY_LEARNING_PATH} className="btn-secondary">
          Back to My learning
        </Link>
      </section>
    );
  }
  if (capstone.value.kind === 'none') {
    return (
      <section aria-labelledby="capstone-none" className="card space-y-4">
        <h1 id="capstone-none" className="font-heading text-2xl font-semibold text-fg">
          This course has no capstone.
        </h1>
        <Link to={courseHref(slug)} className="btn-secondary">
          Back to course overview
        </Link>
      </section>
    );
  }

  return (
    <div className="space-y-6">
      <Link to={courseHref(slug)} className="text-sm font-semibold text-fg underline-offset-4 hover:underline">
        ← Course overview
      </Link>
      <header className="space-y-2">
        <p className="eyebrow">Capstone</p>
        <h1 className="break-words font-heading text-3xl font-semibold text-fg">{capstone.value.title}</h1>
      </header>
      <AssessmentView assessment={capstone.value.assessment} />
    </div>
  );
}
