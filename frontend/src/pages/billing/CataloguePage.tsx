import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { BrandImage } from '../../branding/BrandImage';
import { PublicHeader } from '../../components/PublicHeader';
import { SafeText } from '../../components/SafeText';
import { getCatalogue, type CatalogueCourse } from './billingApi';

/** Shared classes for the pricing and catalogue pages. */
export const PAGE_CLASS = 'mx-auto w-full max-w-5xl px-4 py-8';
export const HEADING_CLASS = 'font-heading text-2xl font-semibold text-fg';
export const CARD_CLASS = 'flex flex-col rounded-lg border border-line bg-panel p-5 shadow-sm';
export const PRIMARY_BUTTON_CLASS =
  'inline-flex items-center justify-center rounded bg-accent px-4 py-2 font-medium text-on-accent hover:bg-accent/90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus disabled:opacity-60';
export const SECONDARY_LINK_CLASS = 'font-medium text-fg underline hover:text-fg/80';

export function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** A listed course as the cards show it. A null duration is shown as "Not set". */
export type CatalogueCardCourse = Omit<CatalogueCourse, 'duration_minutes'> & { duration_minutes: number | null };

/**
 * Course thumbnail. Course files are only served through signed media URLs that need an
 * Entitlement, so a public card shows a branded placeholder labelled with the course's
 * alt text from the API (Req 10.2).
 */
function CourseThumbnail({ course }: { course: CatalogueCardCourse }) {
  const alt = course.thumbnail?.alt_text?.trim();
  return (
    <div
      role={alt ? 'img' : undefined}
      aria-label={alt || undefined}
      aria-hidden={alt ? undefined : true}
      className="mb-4 flex aspect-video items-center justify-center rounded bg-panel"
    >
      <BrandImage field="brand_mark" surface="panel" className="h-12 w-auto opacity-70" />
    </div>
  );
}

interface CatalogueCardProps {
  course: CatalogueCardCourse;
  /** Purchase control: a Buy button on the pricing page, a link to it on the catalogue page. */
  action: ReactNode;
  highlighted?: boolean;
}

/** One Catalogue course with the Req 10.2 fields; price and currency exactly as returned. */
export function CatalogueCard({ course, action, highlighted = false }: CatalogueCardProps) {
  const ring = highlighted ? ' ring-2 ring-focus' : '';
  return (
    <article className={`${CARD_CLASS}${ring}`} aria-labelledby={`course-${course.slug}-title`}>
      <CourseThumbnail course={course} />
      <h3 id={`course-${course.slug}-title`} className="font-heading text-lg font-semibold text-fg">
        <SafeText text={course.title} />
      </h3>
      <SafeText as="p" text={course.summary} className="mt-2 text-sm text-fg" />
      <dl className="mt-3 flex flex-wrap gap-x-6 gap-y-2 text-sm text-fg">
        <div>
          <dt className="text-xs uppercase text-muted">Level</dt>
          <dd>
            <SafeText text={course.level || 'Not set'} />
          </dd>
        </div>
        <div>
          <dt className="text-xs uppercase text-muted">Lessons</dt>
          <dd>{plural(course.lesson_count, 'lesson', 'lessons')}</dd>
        </div>
        <div>
          <dt className="text-xs uppercase text-muted">Duration</dt>
          <dd>
            {course.duration_minutes === null ? 'Not set' : plural(course.duration_minutes, 'minute', 'minutes')}
          </dd>
        </div>
      </dl>
      <p className="mt-4 text-lg font-semibold text-fg">
        <SafeText text={`${course.price} ${course.currency}`} />
      </p>
      <div className="mt-auto flex flex-wrap items-center gap-4 pt-4">
        {action}
        <Link to={`/courses/${encodeURIComponent(course.slug)}`} className={SECONDARY_LINK_CLASS}>
          Preview lessons
        </Link>
      </div>
    </article>
  );
}

type LoadState =
  | { kind: 'loading' }
  | { kind: 'ready'; courses: CatalogueCourse[] }
  | { kind: 'error' };

/** Public Catalogue: listed courses with their summary fields and a link to buy on the pricing page. */
export default function CataloguePage() {
  const [state, setState] = useState<LoadState>({ kind: 'loading' });

  const load = useCallback(() => {
    setState({ kind: 'loading' });
    getCatalogue()
      .then((courses) => setState({ kind: 'ready', courses }))
      .catch(() => setState({ kind: 'error' }));
  }, []);

  useEffect(load, [load]);

  return (
    <main className={PAGE_CLASS}>
      <PublicHeader logoClassName="mb-6 block h-12 w-auto">
        <h1 className={HEADING_CLASS}>Course catalogue</h1>
      </PublicHeader>
      <p className="mt-2 text-fg">Ready-made courses you can buy and start straight away.</p>
      <div className="mt-6">
        {state.kind === 'loading' && (
          <p role="status" className="text-fg">
            Loading courses…
          </p>
        )}
        {state.kind === 'error' && (
          <div role="alert" className="flex items-center gap-4 text-danger">
            <span>The course catalogue could not be loaded.</span>
            <button type="button" onClick={load} className={PRIMARY_BUTTON_CLASS}>
              Try again
            </button>
          </div>
        )}
        {state.kind === 'ready' && state.courses.length === 0 && (
          <p className="text-fg">No courses are available right now.</p>
        )}
        {state.kind === 'ready' && state.courses.length > 0 && (
          <div className="grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-3">
            {state.courses.map((course) => (
              <CatalogueCard
                key={course.slug}
                course={course}
                action={
                  <Link to={`/pricing?plan=${encodeURIComponent(course.plan_id)}`} className={PRIMARY_BUTTON_CLASS}>
                    Buy this course
                  </Link>
                }
              />
            ))}
          </div>
        )}
      </div>
    </main>
  );
}
