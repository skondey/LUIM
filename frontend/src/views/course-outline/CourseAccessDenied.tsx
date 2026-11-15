import { Link } from 'react-router-dom';
import { isSafeAppPath } from '../../routes/safePath';
import { getMyCourses, type MyCoursePreview } from '../../pages/billing/billingApi';
import ErrorPanel from '../shared/ErrorPanel';
import { MY_LEARNING_PATH, PRICING_PATH, lessonHref } from '../shared/paths';
import { useAsync } from '../shared/useAsync';

/** The lessons a preview lists: titles when the server sends them, otherwise the ids alone. */
export function previewLessonsOf(preview: MyCoursePreview): { id: string; title: string }[] {
  if (preview.lessons) return preview.lessons;
  return preview.lesson_ids.map((id) => ({ id, title: '' }));
}

/**
 * The course page for a learner without access (Req 13.6, 13.8). A course with Preview_Lessons
 * shows the purchase prompt and links to those lessons only. A course without any shows "course not
 * found". Module titles and lesson links beyond the previews are never shown.
 */
export default function CourseAccessDenied({ slug, redirect }: { slug: string; redirect: string | null }) {
  const previews = useAsync(`previews|${slug}`, async () => (await getMyCourses()).previews);

  if (previews.status === 'loading') {
    return (
      <p role="status" className="py-8 text-center text-sm text-muted">
        Checking this course…
      </p>
    );
  }
  if (previews.status === 'error') {
    return <ErrorPanel message="This course could not be checked." onRetry={previews.retry} />;
  }

  const preview = previews.value.find((item) => item.slug === slug);
  const lessons = preview ? previewLessonsOf(preview) : [];
  if (!preview || lessons.length === 0) {
    return (
      <section aria-labelledby="course-not-found" className="card space-y-4">
        <h1 id="course-not-found" className="font-heading text-2xl font-semibold text-fg">
          Course not found
        </h1>
        <p className="text-muted">This course is not available to your account.</p>
        <Link to={MY_LEARNING_PATH} className="btn-secondary">
          Back to My learning
        </Link>
      </section>
    );
  }

  const purchaseTo = isSafeAppPath(redirect) ? redirect : PRICING_PATH;
  return (
    <section aria-labelledby="course-denied" className="space-y-6">
      <div className="card space-y-4">
        <h1 id="course-denied" className="font-heading text-2xl font-semibold text-fg">
          {preview.title}
        </h1>
        <p className="text-muted">This course is not in your library yet.</p>
        <Link to={purchaseTo} className="btn-accent">
          See pricing
        </Link>
      </div>
      <section aria-labelledby="course-previews" className="card space-y-3">
        <h2 id="course-previews" className="font-heading text-lg font-semibold text-fg">
          Preview lessons
        </h2>
        <ul className="space-y-2">
          {lessons.map((lesson, index) => (
            <li key={lesson.id}>
              <Link to={lessonHref(slug, lesson.id)} className="text-fg underline-offset-4 hover:underline">
                {lesson.title || `Preview lesson ${index + 1}`}
              </Link>
            </li>
          ))}
        </ul>
      </section>
    </section>
  );
}
