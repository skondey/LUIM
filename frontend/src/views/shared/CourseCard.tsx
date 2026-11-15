import { useId } from 'react';
import { useNavigate } from 'react-router-dom';
import type { LearningCourseItem } from '../../learning/api';
import { courseHref } from './paths';
import { progressPercent } from './courseOrder';
import { useSavedCourses } from './SavedCourses';

/** "1 season", "3 seasons". */
function seasonLabel(count: number): string {
  return `${count} ${count === 1 ? 'season' : 'seasons'}`;
}

/** "1 hour", "8 hours". */
function hoursLabel(hours: number): string {
  return `${hours} ${hours === 1 ? 'hour' : 'hours'}`;
}

/** The card's detail line: level, length and seasons. A missing level or length is left out with its separator (Req 12.6). */
export function courseDetailParts(course: Pick<LearningCourseItem, 'level' | 'hours' | 'seasons'>): string[] {
  const parts: string[] = [];
  if (course.level) parts.push(course.level);
  if (course.hours !== null && course.hours !== undefined) parts.push(hoursLabel(course.hours));
  parts.push(seasonLabel(course.seasons));
  return parts;
}

/** The fields the card reads. Search results (`SearchMineItem`) carry these too. */
export type CourseCardFields = Pick<LearningCourseItem, 'slug' | 'title' | 'level' | 'hours' | 'seasons' | 'icon' | 'progress' | 'saved'>;

/**
 * The course card of Req 12.5: icon, title, level, length, seasons, a progress bar, a Continue or
 * Review button that opens the outline, and a save toggle. Text comes from the course as plain text.
 */
export default function CourseCard({ course }: { course: CourseCardFields }) {
  const navigate = useNavigate();
  const saved = useSavedCourses();
  const titleId = useId();
  const percent = progressPercent(course.progress);
  const complete = percent >= 100;
  const isSaved = saved.isSaved(course.slug, course.saved);
  const pending = saved.isPending(course.slug);

  return (
    <article aria-labelledby={titleId} className="card-interactive flex flex-col gap-4 sm:flex-row sm:items-center">
      <div className="flex min-w-0 flex-1 items-start gap-4">
        {course.icon && (
          <span aria-hidden="true" className="icon-tile text-lg">
            {course.icon}
          </span>
        )}
        <div className="min-w-0 flex-1 space-y-2">
          <h3 id={titleId} className="break-words font-heading text-lg font-semibold text-fg">
            {course.title}
          </h3>
          <p className="text-sm text-muted">{courseDetailParts(course).join(' · ')}</p>
          <div className="flex items-center gap-3">
            <div
              role="progressbar"
              aria-label={`Course progress: ${course.title}`}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent}
              className="h-2 flex-1 overflow-hidden rounded-full bg-progress-track"
            >
              <div className="h-full rounded-full bg-accent-gradient" style={{ width: `${percent}%` }} />
            </div>
            <span className="text-sm font-semibold tabular-nums text-fg">{percent}%</span>
          </div>
        </div>
      </div>
      <div className="flex items-center gap-2">
        <button type="button" onClick={() => navigate(courseHref(course.slug))} className="btn-secondary">
          {complete ? 'Review' : 'Continue'}
        </button>
        <button
          type="button"
          aria-pressed={isSaved}
          aria-label={`Save ${course.title}`}
          disabled={pending}
          onClick={() => void saved.toggle(course.slug, isSaved)}
          className="btn-secondary px-3 text-lg"
        >
          <span aria-hidden="true">{isSaved ? '★' : '☆'}</span>
        </button>
      </div>
    </article>
  );
}
