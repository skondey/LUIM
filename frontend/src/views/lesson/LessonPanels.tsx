import { useRef, type KeyboardEvent } from 'react';
import { Link } from 'react-router-dom';
import type { Lesson, LessonAvailability } from '../../api/courses';
import LabView, { DemoStatusView } from '../../courses/LabView';
import QuizView from '../../courses/QuizView';
import VideoPlayer from '../../courses/VideoPlayer';
import { getDemoStatus, getLab, getQuiz } from '../../courses/labApi';
import type { LessonContent } from '../shared/courseModel';
import ErrorPanel from '../shared/ErrorPanel';
import { PRICING_PATH, MY_LEARNING_PATH, courseHref } from '../shared/paths';
import { nextTabIndex } from '../shared/tabs';
import { useAsync } from '../shared/useAsync';
import { useCourseFileUrl } from '../shared/useCourseFileUrl';
import type { TabId, TabItem } from './lessonTabs';

export function tabDomId(idPrefix: string, id: TabId): string {
  return `${idPrefix}-tab-${id}`;
}

export function panelDomId(idPrefix: string): string {
  return `${idPrefix}-panel`;
}

/**
 * An ARIA tab list. Only the selected tab is in the Tab sequence. Left and Right move focus with
 * wrap-around, Home and End go to the ends, and Enter or Space (the button's own click) selects (Req 14.9).
 */
export function LessonTabs({
  idPrefix,
  tabs,
  selected,
  onSelect,
}: {
  idPrefix: string;
  tabs: readonly TabItem[];
  selected: TabId;
  onSelect: (id: TabId) => void;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const selectedIndex = Math.max(0, tabs.findIndex((tab) => tab.id === selected));

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    // Arrows move from the tab that has focus, so repeated presses keep moving (Req 14.9).
    const focused = refs.current.indexOf(event.target as HTMLButtonElement);
    const next = nextTabIndex(focused >= 0 ? focused : selectedIndex, event.key, tabs.length);
    if (next === null) return;
    event.preventDefault();
    refs.current[next]?.focus();
  };

  return (
    <div role="tablist" aria-label="Lesson sections" onKeyDown={onKeyDown} className="flex flex-wrap gap-2">
      {tabs.map((tab, index) => {
        const active = tab.id === selected;
        return (
          <button
            key={tab.id}
            ref={(el) => {
              refs.current[index] = el;
            }}
            type="button"
            role="tab"
            id={tabDomId(idPrefix, tab.id)}
            aria-selected={active}
            aria-controls={panelDomId(idPrefix)}
            tabIndex={active ? 0 : -1}
            onClick={() => onSelect(tab.id)}
            className={active ? 'btn-primary' : 'btn-secondary'}
          >
            {tab.label}
          </button>
        );
      })}
    </div>
  );
}

/** The Lesson tab: the video or its unavailable message, the lesson text, completion and the next link (Req 14.2, 15.2). */
export function LessonTab({
  slug,
  lesson,
  content,
  availability,
  completed,
  saving,
  onComplete,
  nextLink,
}: {
  slug: string;
  lesson: Lesson;
  content: LessonContent;
  availability: LessonAvailability | undefined;
  completed: boolean;
  saving: boolean;
  onComplete: () => void;
  nextLink: { to: string; label: string } | null;
}) {
  const unavailable = availability?.available === false;
  const videoPath = unavailable ? null : content.video;
  const video = useCourseFileUrl(slug, videoPath);
  const captions = useCourseFileUrl(slug, videoPath ? videoPath.replace(/\.mp4$/, '.vtt') : null);

  return (
    <div className="space-y-5">
      {unavailable && (
        <p role="status" className="rounded-xl border border-danger p-3 text-sm text-fg">
          {availability?.message || 'This lesson is not available right now.'}
        </p>
      )}
      {!unavailable && videoPath === null && (
        <p className="text-sm text-muted">The video for this lesson is not available yet.</p>
      )}
      {videoPath !== null && video.status === 'loading' && <p role="status" className="text-sm">Loading video…</p>}
      {videoPath !== null && video.status === 'error' && (
        <p role="alert" className="text-sm text-danger">
          The video could not be loaded.
        </p>
      )}
      {videoPath !== null && video.status === 'ready' && (
        <VideoPlayer
          src={video.url}
          captionsSrc={captions.status === 'ready' ? captions.url : undefined}
          captionsLang="en"
          title={`Lesson video: ${lesson.title}`}
          onEnded={onComplete}
        />
      )}
      {lesson.summary && <p className="text-fg">{lesson.summary}</p>}

      <div className="flex flex-wrap items-center gap-3">
        {completed ? (
          <p role="status" className="badge-gold">
            Completed
          </p>
        ) : (
          <button type="button" onClick={onComplete} disabled={saving} className="btn-primary">
            Mark lesson complete
          </button>
        )}
        {nextLink && (
          <Link to={nextLink.to} className="btn-accent">
            {nextLink.label}
          </Link>
        )}
      </div>
    </div>
  );
}

export function DemoPanel({ slug, lessonId }: { slug: string; lessonId: string }) {
  const demo = useAsync(`${slug}|${lessonId}|demo`, () => getDemoStatus(slug, lessonId));
  if (demo.status === 'loading') return <p role="status" className="text-sm">Loading demo…</p>;
  if (demo.status === 'error') return <ErrorPanel message="The demo could not be loaded." onRetry={demo.retry} />;
  return <DemoStatusView demo={demo.value} />;
}

export function LabPanel({ slug, lessonId }: { slug: string; lessonId: string }) {
  const lab = useAsync(`${slug}|${lessonId}|lab`, () => getLab(slug, lessonId));
  if (lab.status === 'loading') return <p role="status" className="text-sm">Loading lab…</p>;
  if (lab.status === 'error') return <ErrorPanel message="The lab could not be loaded." onRetry={lab.retry} />;
  return <LabView lab={lab.value} />;
}

/** The season quiz. A submission is recorded as a Learning_Event through `onSubmitted` (Req 15.3). */
export function CheckPanel({
  slug,
  path,
  onSubmitted,
}: {
  slug: string;
  path: string;
  onSubmitted: () => void;
}) {
  const quiz = useAsync(`${slug}|${path}`, () => getQuiz(slug, path));
  if (quiz.status === 'loading') return <p role="status" className="text-sm">Loading quiz…</p>;
  if (quiz.status === 'error') return <ErrorPanel message="The quiz could not be loaded." onRetry={quiz.retry} />;
  // The server route is keyed by the quiz file name without `.json` (e.g. `s01-quiz`).
  const quizId = path.replace(/^quizzes\//, '').replace(/\.json$/, '');
  return <QuizView slug={slug} quizId={quizId} quiz={quiz.value} onSubmitted={() => onSubmitted()} />;
}

/**
 * A Preview_Lesson for a learner without the course: the lesson video, and no completion, lab or
 * quiz (Req 13.6, 16.2). The course is not shown beyond the lesson's own title.
 */
export function LessonPreview({
  slug,
  lessonId,
  courseTitle,
  lessonTitle,
}: {
  slug: string;
  lessonId: string;
  courseTitle: string;
  lessonTitle: string;
}) {
  const videoPath = `videos/${lessonId}.mp4`;
  const video = useCourseFileUrl(slug, videoPath);
  const captions = useCourseFileUrl(slug, `videos/${lessonId}.vtt`);

  return (
    <div className="space-y-6">
      <Link to={courseHref(slug)} className="text-sm font-semibold text-fg underline-offset-4 hover:underline">
        ← Course overview
      </Link>
      <header className="space-y-2">
        <p className="eyebrow">Preview lesson</p>
        <h1 className="break-words font-heading text-3xl font-semibold text-fg">{lessonTitle || 'Preview lesson'}</h1>
        <p className="text-muted">{courseTitle}</p>
      </header>
      <section className="card space-y-5">
        {video.status === 'loading' && <p role="status" className="text-sm">Loading video…</p>}
        {video.status === 'error' && <p className="text-sm text-muted">The video for this lesson is not available yet.</p>}
        {video.status === 'ready' && (
          <VideoPlayer
            src={video.url}
            captionsSrc={captions.status === 'ready' ? captions.url : undefined}
            captionsLang="en"
            title={`Lesson video: ${lessonTitle || 'Preview lesson'}`}
          />
        )}
        <div className="flex flex-wrap gap-3">
          <Link to={PRICING_PATH} className="btn-accent">
            See pricing
          </Link>
          <Link to={MY_LEARNING_PATH} className="btn-secondary">
            Back to My learning
          </Link>
        </div>
      </section>
    </div>
  );
}
