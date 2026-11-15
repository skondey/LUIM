import { useId } from 'react';
import type { LearningStatsResponse } from '../../learning/api';
import ErrorPanel from '../shared/ErrorPanel';
import type { AsyncResult } from '../shared/useAsync';
import { weekPercent } from './goals';

/** Learning streak and course counts (Req 10.1). A failed load shows "stats unavailable" in place of the numbers (Req 10.12). */
export function StatsPanel({ stats }: { stats: AsyncResult<LearningStatsResponse> }) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="card space-y-4">
      <div>
        <p className="eyebrow">Small steps, big things</p>
        <h2 id={headingId} className="font-heading text-lg font-semibold text-fg">
          Your learning, at a glance
        </h2>
      </div>
      {stats.status === 'loading' && <p role="status" className="text-sm text-muted">Loading your stats…</p>}
      {stats.status === 'error' && <ErrorPanel message="Stats unavailable." onRetry={stats.retry} />}
      {stats.status === 'ready' && (
        <dl className="grid grid-cols-3 gap-3 text-center">
          <div>
            <dt className="text-xs text-muted">Day streak</dt>
            <dd className="font-heading text-2xl font-semibold tabular-nums text-fg">{stats.value.streak}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted">Courses</dt>
            <dd className="font-heading text-2xl font-semibold tabular-nums text-fg">{stats.value.courses_total}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted">Completed</dt>
            <dd className="font-heading text-2xl font-semibold tabular-nums text-fg">{stats.value.courses_completed}</dd>
          </div>
        </dl>
      )}
    </section>
  );
}

/** The Weekly_Goal progress and Milestone_Text (Req 10.4). */
export function MilestonePanel({
  stats,
  onEdit,
}: {
  stats: AsyncResult<LearningStatsResponse>;
  onEdit: () => void;
}) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="card space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id={headingId} className="font-heading text-lg font-semibold text-fg">
          Your next milestone
        </h2>
        {stats.status === 'ready' && (
          <button type="button" onClick={onEdit} className="btn-secondary">
            Edit learning goal
          </button>
        )}
      </div>
      {stats.status === 'loading' && <p role="status" className="text-sm text-muted">Loading your milestone…</p>}
      {stats.status === 'error' && <ErrorPanel message="Stats unavailable." onRetry={stats.retry} />}
      {stats.status === 'ready' && <MilestoneBody week={stats.value.week} />}
    </section>
  );
}

function MilestoneBody({ week }: { week: LearningStatsResponse['week'] }) {
  const percent = weekPercent(week.days, week.goal);
  return (
    <div className="space-y-3">
      <p className="text-fg">
        {week.milestone_source === 'unavailable' ? 'Your milestone is unavailable right now.' : week.milestone_text}
      </p>
      <div
        role="progressbar"
        aria-label="Weekly progress"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        className="h-2 overflow-hidden rounded-full bg-progress-track"
      >
        <div className="h-full rounded-full bg-accent-gradient" style={{ width: `${percent}%` }} />
      </div>
      <p className="text-sm text-muted">{`${week.days} of ${week.goal} learning days this week`}</p>
    </div>
  );
}
