import { useId, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { assetPathSet } from '../../courses/assets';
import type { CourseDetail } from '../../api/courses';
import { practiceExamErrorMessage, startPracticeExam, type PracticeExamRunState } from '../../api/practiceExam';
import { getCourseProgress, getMyLearning, type CourseProgressResponse } from '../../learning/api';
import { progressPercent } from '../shared/courseOrder';
import ErrorPanel from '../shared/ErrorPanel';
import { SavedCoursesProvider, useSavedCourses } from '../shared/SavedCourses';
import {
  CONTENT_LABELS,
  courseContentTypes,
  firstLessonFor,
  seasonContentTypes,
  type CourseStructure,
  type ContentType,
} from '../shared/courseModel';
import { loadCourseDetail } from '../shared/courseData';
import { MY_LEARNING_PATH, capstoneHref, lessonHref } from '../shared/paths';
import { statusOf, useAsync } from '../shared/useAsync';
import CourseAccessDenied from './CourseAccessDenied';
import PracticeExamCard from './PracticeExamCard';
import PracticeExamRunner from './PracticeExamRunner';
import SandboxLabNote from './SandboxLabNote';

interface OutlineData {
  course: CourseStructure;
  assets: Set<string>;
  progress: CourseProgressResponse;
  level: string | null;
  hours: number | null;
  examSettings: NonNullable<CourseDetail['exam_settings']> | null;
  currentRunSandboxLabs: boolean | null;
}

type OutlineResult = { kind: 'ready'; data: OutlineData } | { kind: 'denied' } | { kind: 'not-found' };

/**
 * Loads the outline. Progress is read first: a 402 means the learner has no Entitlement, so the
 * course structure is not read at all and no module title reaches the page (Req 13.6).
 */
async function loadOutline(slug: string): Promise<OutlineResult> {
  let progress: CourseProgressResponse;
  try {
    progress = await getCourseProgress(slug);
  } catch (error) {
    const status = statusOf(error);
    if (status === 402) return { kind: 'denied' };
    if (status === 404) return { kind: 'not-found' };
    throw error;
  }

  let detail: CourseDetail;
  try {
    detail = await loadCourseDetail(slug);
  } catch (error) {
    if (statusOf(error) === 404) return { kind: 'not-found' };
    throw error;
  }

  // The level and length come from the My learning card. They are left out when that read fails.
  const card = await getMyLearning().then(
    (list) => list.courses.find((item) => item.slug === slug) ?? null,
    () => null,
  );
  return {
    kind: 'ready',
    data: {
      course: detail.course,
      assets: assetPathSet(detail.assets ?? [], slug),
      progress,
      level: card?.level ?? null,
      hours: card?.hours ?? null,
      examSettings: detail.exam_settings ?? null,
      currentRunSandboxLabs: detail.current_run_sandbox_labs ?? null,
    },
  };
}

/** The course outline at `/courses/:slug` (Req 13). */
export default function CourseOutlineView() {
  const { slug = '' } = useParams();
  const outline = useAsync(slug, () => loadOutline(slug));

  if (outline.status === 'loading') {
    return (
      <p role="status" className="py-8 text-center text-sm text-muted">
        Loading course…
      </p>
    );
  }
  if (outline.status === 'error') {
    return <ErrorPanel message="This course could not be loaded." onRetry={outline.retry} />;
  }
  if (outline.value.kind === 'denied') return <CourseAccessDenied slug={slug} redirect={null} />;
  if (outline.value.kind === 'not-found') return <CourseNotFound />;
  return <Outline slug={slug} data={outline.value.data} />;
}

function CourseNotFound() {
  return (
    <section aria-labelledby="outline-not-found" className="card space-y-4">
      <h1 id="outline-not-found" className="font-heading text-2xl font-semibold text-fg">
        Course not found
      </h1>
      <p className="text-muted">This course is not available to your account.</p>
      <Link to={MY_LEARNING_PATH} className="btn-secondary">
        Back to My learning
      </Link>
    </section>
  );
}

function Outline({ slug, data }: { slug: string; data: OutlineData }) {
  const { course, assets, progress, level, hours, examSettings, currentRunSandboxLabs } = data;
  const [examRun, setExamRun] = useState<PracticeExamRunState | null>(null);
  const [examStartError, setExamStartError] = useState<string | null>(null);
  const [startingExam, setStartingExam] = useState(false);
  const completed = useMemo(() => new Set(progress.completed_lesson_ids), [progress.completed_lesson_ids]);
  const types = courseContentTypes(course, assets);
  const percent = progressPercent(progress.progress);
  const detailParts = [level, hours !== null ? `${hours} ${hours === 1 ? 'hour' : 'hours'}` : null].filter(
    (part): part is string => part !== null && part !== '',
  );
  const startExam = async () => {
    setStartingExam(true);
    setExamStartError(null);
    try {
      setExamRun(await startPracticeExam(slug));
    } catch (error) {
      setExamStartError(practiceExamErrorMessage(error));
    } finally {
      setStartingExam(false);
    }
  };

  return (
    <SavedCoursesProvider>
      <div className="space-y-6">
        <Link to={MY_LEARNING_PATH} className="text-sm font-semibold text-fg underline-offset-4 hover:underline">
          ← My learning
        </Link>

        <header className="space-y-3">
          <p className="eyebrow">Your personal learning path</p>
          <h1 className="font-heading text-3xl font-semibold text-fg">{course.title}</h1>
          {detailParts.length > 0 && <p className="text-muted">{detailParts.join(' · ')}</p>}
          {types.length > 0 && <p className="text-sm text-muted">{types.map((type) => CONTENT_LABELS[type]).join(' · ')}</p>}
          <div className="flex max-w-md items-center gap-3">
            <div
              role="progressbar"
              aria-label="Course progress"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent}
              className="h-2 flex-1 overflow-hidden rounded-full bg-progress-track"
            >
              <div className="h-full rounded-full bg-accent-gradient" style={{ width: `${percent}%` }} />
            </div>
            <span className="text-sm font-semibold tabular-nums text-fg">{`${percent}% complete`}</span>
          </div>
          <ol aria-label="Steps" className="flex flex-wrap gap-2 text-sm">
            <li className="badge-outline">
              <span aria-hidden="true">✓</span> 01 Your idea<span className="sr-only"> (complete)</span>
            </li>
            <li aria-current="step" className="badge-gold">
              02 Your course
            </li>
            <li className="badge-outline">03 Learn by doing</li>
          </ol>
        </header>

        <Destination slug={slug} course={course} completed={completed} initialSaved={progress.saved} />

        <div className="space-y-4">
          {examSettings && <PracticeExamCard settings={examSettings} onStart={() => void startExam()} />}
          {startingExam && <p className="text-sm text-muted">Starting practice exam…</p>}
          {examStartError && <p role="alert" className="rounded-xl border border-danger bg-panel p-3 text-sm text-danger">{examStartError}</p>}
          {examRun && <PracticeExamRunner key={examRun.run_id} slug={slug} run={examRun} />}
          {currentRunSandboxLabs === false && <SandboxLabNote />}
        </div>

        <ol aria-label="Modules" className="space-y-4">
          {course.seasons.map((season, index) => {
            const first = season.lessons[0];
            return (
              <ModulePanel
                key={`${season.number}-${season.title}`}
                number={index + 1}
                title={season.title}
                types={seasonContentTypes(season, assets)}
                link={first ? { to: lessonHref(slug, first.id), label: 'Open module →' } : null}
              />
            );
          })}
          {course.capstone && (
            <ModulePanel
              number={course.seasons.length + 1}
              title={course.capstone.title || 'Capstone'}
              types={[]}
              link={{ to: capstoneHref(slug), label: 'Open capstone →' }}
            />
          )}
        </ol>
      </div>
    </SavedCoursesProvider>
  );
}

function Destination({
  slug,
  course,
  completed,
  initialSaved,
}: {
  slug: string;
  course: CourseStructure;
  completed: ReadonlySet<string>;
  initialSaved: boolean;
}) {
  const navigate = useNavigate();
  const saved = useSavedCourses();
  const headingId = useId();
  const first = firstLessonFor(course, completed);
  const isSaved = saved.isSaved(slug, initialSaved);
  const pending = saved.isPending(slug);

  return (
    <section aria-labelledby={headingId} className="card space-y-4">
      <p className="eyebrow">The destination</p>
      <h2 id={headingId} className="font-heading text-2xl font-semibold text-fg">
        Understand it. Practice it. Make it your own.
      </h2>
      <div className="flex flex-wrap gap-3">
        <button
          type="button"
          disabled={first === null}
          onClick={() => {
            if (first) navigate(lessonHref(slug, first.lesson.id));
          }}
          className="btn-accent"
        >
          Start learning →
        </button>
        <button
          type="button"
          aria-pressed={isSaved}
          disabled={pending}
          onClick={() => void saved.toggle(slug, isSaved)}
          className="btn-secondary"
        >
          {isSaved ? 'Saved' : 'Save course'}
        </button>
      </div>
    </section>
  );
}

/** One numbered module: a season or the capstone (Req 13.4, 13.5). */
function ModulePanel({
  number,
  title,
  types,
  link,
}: {
  number: number;
  title: string;
  types: ContentType[];
  link: { to: string; label: string } | null;
}) {
  return (
    <li className="card flex flex-col gap-4 sm:flex-row sm:items-center">
      <span className="font-heading text-3xl font-semibold tabular-nums text-accent">
        {String(number).padStart(2, '0')}
      </span>
      <div className="min-w-0 flex-1 space-y-1">
        <h3 className="break-words font-heading text-lg font-semibold text-fg">{title}</h3>
        {types.length > 0 && <p className="text-sm text-muted">{types.map((type) => CONTENT_LABELS[type]).join(' · ')}</p>}
      </div>
      {link && (
        <Link to={link.to} className="btn-secondary">
          {link.label}
        </Link>
      )}
    </li>
  );
}
