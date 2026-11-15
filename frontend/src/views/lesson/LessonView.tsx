import { useId, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import type { CourseDetail, LessonAvailability } from '../../api/courses';
import { assetPathSet } from '../../courses/assets';
import { quizPathForSeason } from '../../courses/quiz';
import { getMyCourses } from '../../pages/billing/billingApi';
import {
  completeLesson,
  getCourseProgress,
  recordLearningEvent,
  type CourseProgressResponse,
} from '../../learning/api';
import { useToast } from '../../shell/ToastProvider';
import CourseAccessDenied, { previewLessonsOf } from '../course-outline/CourseAccessDenied';
import ErrorPanel from '../shared/ErrorPanel';
import { loadCourseDetail } from '../shared/courseData';
import {
  lessonContent,
  locateLesson,
  nextLessonAfter,
  totalSeasons,
  type CourseStructure,
  type LessonContent,
  type LessonRef,
} from '../shared/courseModel';
import { courseHref, lessonHref, MY_LEARNING_PATH } from '../shared/paths';
import { statusOf, useAsync } from '../shared/useAsync';
import { CheckPanel, DemoPanel, LabPanel, LessonPreview, LessonTab, LessonTabs, panelDomId, tabDomId } from './LessonPanels';
import { nextLinkReady, visibleTabs, type TabId } from './lessonTabs';

const SAVE_FAILED = 'Progress was not saved. Try again.';

type LessonResult =
  | {
      kind: 'ready';
      course: CourseStructure;
      assets: Set<string>;
      availability: Record<string, LessonAvailability>;
      progress: CourseProgressResponse;
      lessonRef: LessonRef;
    }
  | { kind: 'preview'; courseTitle: string; lessonTitle: string }
  | { kind: 'denied' }
  | { kind: 'unavailable' }
  | { kind: 'not-found' };

/**
 * Loads one lesson. Progress is read first. A 402 means no Entitlement: a Preview_Lesson opens with
 * its video only, and any other lesson gets the purchase prompt with no lesson content loaded
 * (Req 14.11). A lesson that the course does not contain is unavailable (Req 14.12).
 */
async function loadLesson(slug: string, lessonId: string): Promise<LessonResult> {
  let progress: CourseProgressResponse;
  try {
    progress = await getCourseProgress(slug);
  } catch (error) {
    const status = statusOf(error);
    if (status === 404) return { kind: 'not-found' };
    if (status !== 402) throw error;
    const previews = (await getMyCourses()).previews;
    const preview = previews.find((item) => item.slug === slug);
    const lesson = preview ? previewLessonsOf(preview).find((item) => item.id === lessonId) : undefined;
    if (preview && lesson) return { kind: 'preview', courseTitle: preview.title, lessonTitle: lesson.title };
    return { kind: 'denied' };
  }

  let detail: CourseDetail;
  try {
    detail = await loadCourseDetail(slug);
  } catch (error) {
    if (statusOf(error) === 404) return { kind: 'not-found' };
    throw error;
  }
  const lessonRef = locateLesson(detail.course, lessonId);
  if (lessonRef === null) return { kind: 'unavailable' };
  return {
    kind: 'ready',
    course: detail.course,
    assets: assetPathSet(detail.assets ?? [], slug),
    availability: detail.lesson_availability ?? {},
    progress,
    lessonRef,
  };
}

/** The lesson view at `/courses/:slug/lessons/:lessonId` (Req 14). */
export default function LessonView() {
  const { slug = '', lessonId = '' } = useParams();
  const lesson = useAsync(`${slug}|${lessonId}`, () => loadLesson(slug, lessonId));

  if (lesson.status === 'loading') {
    return (
      <p role="status" className="py-8 text-center text-sm text-muted">
        Loading lesson…
      </p>
    );
  }
  if (lesson.status === 'error') {
    return <ErrorPanel message="This lesson could not be loaded." onRetry={lesson.retry} />;
  }
  const value = lesson.value;
  if (value.kind === 'denied') return <CourseAccessDenied slug={slug} redirect={null} />;
  if (value.kind === 'preview') {
    return (
      <LessonPreview slug={slug} lessonId={lessonId} courseTitle={value.courseTitle} lessonTitle={value.lessonTitle} />
    );
  }
  if (value.kind === 'not-found') {
    return (
      <section aria-labelledby="lesson-course-not-found" className="card space-y-4">
        <h1 id="lesson-course-not-found" className="font-heading text-2xl font-semibold text-fg">
          Course not found
        </h1>
        <Link to={MY_LEARNING_PATH} className="btn-secondary">
          Back to My learning
        </Link>
      </section>
    );
  }
  if (value.kind === 'unavailable') {
    return (
      <section aria-labelledby="lesson-unavailable" className="card space-y-4">
        <h1 id="lesson-unavailable" className="font-heading text-2xl font-semibold text-fg">
          This lesson is not available.
        </h1>
        <Link to={courseHref(slug)} className="btn-secondary">
          Back to course overview
        </Link>
      </section>
    );
  }
  return (
    <LessonPage
      key={`${slug}|${lessonId}`}
      slug={slug}
      course={value.course}
      assets={value.assets}
      availability={value.availability}
      completedIds={value.progress.completed_lesson_ids}
      lessonRef={value.lessonRef}
    />
  );
}

interface LessonPageProps {
  slug: string;
  course: CourseStructure;
  assets: Set<string>;
  availability: Record<string, LessonAvailability>;
  completedIds: string[];
  lessonRef: LessonRef;
}

function LessonPage({ slug, course, assets, availability, completedIds, lessonRef }: LessonPageProps) {
  const toast = useToast();
  const idPrefix = useId();
  const [completed, setCompleted] = useState<ReadonlySet<string>>(() => new Set(completedIds));
  const [saving, setSaving] = useState(false);
  const [quizSubmitted, setQuizSubmitted] = useState(false);
  const [tab, setTab] = useState<TabId>('lesson');

  const lessonId = lessonRef.lesson.id;
  const isCompleted = completed.has(lessonId);
  const content: LessonContent = lessonContent(assets, lessonRef);
  const tabs = visibleTabs(content);
  const seasonNumber = course.seasons.findIndex((season) => season.number === lessonRef.season.number) + 1;
  const next = nextLessonAfter(course, lessonId);

  // Records the Lesson_Completion once. A failed request shows a Toast and leaves the lesson open (Req 15.10).
  const complete = async () => {
    if (isCompleted || saving) return;
    setSaving(true);
    try {
      await completeLesson(slug, lessonId);
      setCompleted((prev) => new Set(prev).add(lessonId));
    } catch {
      toast.show(SAVE_FAILED);
    } finally {
      setSaving(false);
    }
  };

  const submitQuiz = async () => {
    try {
      await recordLearningEvent(slug, { kind: 'quiz_submitted', season: lessonRef.season.number });
      setQuizSubmitted(true);
    } catch {
      toast.show(SAVE_FAILED);
    }
  };

  const nextLink = nextLinkReady(content, isCompleted, quizSubmitted)
    ? next
      ? { to: lessonHref(slug, next.lesson.id), label: `Next lesson: ${next.lesson.title}` }
      : { to: courseHref(slug), label: 'Back to course overview' }
    : null;

  return (
    <div className="space-y-6">
      <Link to={courseHref(slug)} className="text-sm font-semibold text-fg underline-offset-4 hover:underline">
        ← Course overview
      </Link>
      <header className="space-y-2">
        <p className="eyebrow">{`Season ${seasonNumber} of ${totalSeasons(course)}`}</p>
        <h1 className="break-words font-heading text-3xl font-semibold text-fg">{lessonRef.lesson.title}</h1>
        <p className="text-muted">{course.title}</p>
      </header>

      <div className="grid gap-6 laptop:grid-cols-[16rem_minmax(0,1fr)]">
        <nav aria-label="Lessons in this season" className="card min-w-0 p-4">
          <ol className="flex gap-2 overflow-x-auto laptop:block laptop:space-y-2">
            {lessonRef.season.lessons.map((item) => {
              const current = item.id === lessonId;
              const done = completed.has(item.id);
              return (
                <li key={item.id} className="min-w-[10rem] laptop:min-w-0">
                  <Link
                    to={lessonHref(slug, item.id)}
                    aria-current={current ? 'page' : undefined}
                    className={`block rounded-xl border px-3 py-2 text-sm ${
                      current ? 'border-active-border bg-hover font-semibold text-fg' : 'border-transparent text-fg hover:bg-hover'
                    }`}
                  >
                    <span className="break-words">{item.title}</span>
                    {done && (
                      <span className="ml-2 text-accent">
                        <span aria-hidden="true">✓</span>
                        <span className="sr-only">Completed</span>
                      </span>
                    )}
                  </Link>
                </li>
              );
            })}
          </ol>
        </nav>

        <section className="card min-w-0 space-y-5">
          <LessonTabs idPrefix={idPrefix} tabs={tabs} selected={tab} onSelect={setTab} />
          <div role="tabpanel" id={panelDomId(idPrefix)} aria-labelledby={tabDomId(idPrefix, tab)}>
            {tab === 'lesson' && (
              <LessonTab
                slug={slug}
                lesson={lessonRef.lesson}
                content={content}
                availability={availability[lessonId]}
                completed={isCompleted}
                saving={saving}
                onComplete={() => void complete()}
                nextLink={nextLink}
              />
            )}
            {tab === 'demo' && content.demo && <DemoPanel slug={slug} lessonId={lessonId} />}
            {tab === 'lab' && content.lab && <LabPanel slug={slug} lessonId={lessonId} />}
            {tab === 'check' && content.quiz && (
              <CheckPanel
                slug={slug}
                path={quizPathForSeason(lessonRef.season.number)}
                onSubmitted={() => void submitQuiz()}
              />
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
