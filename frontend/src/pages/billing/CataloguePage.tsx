import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import mark from '@brand/logo_full_color_mark.png';
import { SafeText } from '../../components/SafeText';
import { getCatalogue, type CatalogueCourse } from './billingApi';

/** Shared classes for the pricing and catalogue pages. */
export const PAGE_CLASS = 'mx-auto w-full max-w-5xl px-4 py-8';
export const HEADING_CLASS = 'font-heading text-2xl font-semibold text-brand-navy';
export const CARD_CLASS = 'flex flex-col rounded-lg border border-slate-200 bg-white p-5 shadow-sm';
export const PRIMARY_BUTTON_CLASS =
  'inline-flex items-center justify-center rounded bg-brand-navy px-4 py-2 font-medium text-white hover:bg-brand-navy/90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-gold disabled:opacity-60';
export const SECONDARY_LINK_CLASS = 'font-medium text-brand-navy underline hover:text-brand-navy/80';

export function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/**
 * Course thumbnail. Course files are only served through signed media URLs that need an
 * Entitlement, so a public card shows a branded placeholder labelled with the course's
 * alt text from the API (Req 10.2).
 */
function CourseThumbnail({ course }: { course: CatalogueCourse }) {
  const alt = course.thumbnail?.alt_text?.trim();
  return (
    <div
      role={alt ? 'img' : undefined}
      aria-label={alt || undefined}
      aria-hidden={alt ? undefined : true}
      className="mb-4 flex aspect-video items-center justify-center rounded bg-brand-surface"
    >
      <img src={mark} alt="" className="h-12 w-auto opacity-70" />
    </div>
  );
}

interface CatalogueCardProps {
  course: CatalogueCourse;
  /** Purchase control: a Buy button on the pricing page, a link to it on the catalogue page. */
  action: ReactNode;
  highlighted?: boolean;
}

/** One Catalogue course with the Req 10.2 fields; price and currency exactly as returned. */
export function CatalogueCard({ course, action, highlighted = false }: CatalogueCardProps) {
  const ring = highlighted ? ' ring-2 ring-brand-gold' : '';
  return (
    <article className={`${CARD_CLASS}${ring}`} aria-labelledby={`course-${course.slug}-title`}>
      <CourseThumbnail course={course} />
      <h3 id={`course-${course.slug}-title`} className="font-heading text-lg font-semibold text-brand-navy">
        <SafeText text={course.title} />
      </h3>
      <SafeText as="p" text={course.summary} className="mt-2 text-sm text-slate-700" />
      <dl className="mt-3 grid grid-cols-3 gap-2 text-sm text-slate-700">
        <div>
          <dt className="text-xs uppercase text-slate-500">Level</dt>
          <dd>
            <SafeText text={course.level || 'Not set'} />
          </dd>
        </div>
        <div>
          <dt className="text-xs uppercase text-slate-500">Lessons</dt>
          <dd>{plural(course.lesson_count, 'lesson', 'lessons')}</dd>
        </div>
        <div>
          <dt className="text-xs uppercase text-slate-500">Duration</dt>
          <dd>{plural(course.duration_minutes, 'minute', 'minutes')}</dd>
        </div>
      </dl>
      <p className="mt-4 text-lg font-semibold text-slate-900">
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
      <h1 className={HEADING_CLASS}>Course catalogue</h1>
      <p className="mt-2 text-slate-700">Ready-made courses you can buy and start straight away.</p>
      <div className="mt-6">
        {state.kind === 'loading' && (
          <p role="status" className="text-slate-700">
            Loading courses…
          </p>
        )}
        {state.kind === 'error' && (
          <div role="alert" className="flex items-center gap-4 text-red-700">
            <span>The course catalogue could not be loaded.</span>
            <button type="button" onClick={load} className={PRIMARY_BUTTON_CLASS}>
              Try again
            </button>
          </div>
        )}
        {state.kind === 'ready' && state.courses.length === 0 && (
          <p className="text-slate-700">No courses are available right now.</p>
        )}
        {state.kind === 'ready' && state.courses.length > 0 && (
          <div className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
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
