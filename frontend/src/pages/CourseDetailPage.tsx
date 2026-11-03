import { useEffect, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ApiError } from '../api/client';
import {
  fetchCourseFileBlob,
  getCourse,
  getCourseJson,
  type CourseDetail,
  type Lesson,
  type LessonAvailability,
  type Season,
} from '../api/courses';
import AssessmentView from '../courses/AssessmentView';
import LabView, { DemoStatusView } from '../courses/LabView';
import QuizView from '../courses/QuizView';
import VideoPlayer from '../courses/VideoPlayer';
import WidgetView from '../courses/WidgetView';
import { CAPSTONE_PATH, seasonProjectPath } from '../courses/assessment';
import { assetPathSet } from '../courses/assets';
import { getAssessment, getDemoStatus, getLab, getQuiz } from '../courses/labApi';
import { quizPathForSeason } from '../courses/quiz';
import { sandboxPathForLesson, shotlistPathForLesson } from '../courses/sandbox';
import { useLoad, type Load } from '../courses/useLoad';
import type { Widget } from '../courses/widgets';

const errorText = (err: unknown, fallback: string) => (err instanceof ApiError ? err.message : fallback);

/** Fetches an authed course file as an object URL (revoked on change/unmount). */
function useBlobUrl(slug: string, path: string | null): Load<string> {
  const [load, setLoad] = useState<Load<string>>({ state: 'idle' });
  useEffect(() => {
    if (!path) {
      setLoad({ state: 'idle' });
      return;
    }
    const controller = new AbortController();
    let url: string | null = null;
    setLoad({ state: 'loading' });
    fetchCourseFileBlob(slug, path, controller.signal)
      .then((blob) => {
        url = URL.createObjectURL(blob);
        setLoad({ state: 'ready', value: url });
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setLoad({ state: 'error', message: errorText(err, 'File could not be loaded.') });
      });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [slug, path]);
  return load;
}

/** Prefer the conventional location, else any asset ending in `<lessonId>.<ext>`. */
function findAsset(paths: Set<string>, preferred: string, lessonId: string, ext: string): string | null {
  if (paths.has(preferred)) return preferred;
  const suffix = `${lessonId}.${ext}`;
  for (const p of paths) if (p.endsWith(`/${suffix}`) || p === suffix) return p;
  return null;
}

function LoadStatus({ load, what }: { load: Load<unknown>; what: string }) {
  if (load.state === 'loading') return <p className="text-sm" aria-live="polite">Loading {what}…</p>;
  if (load.state === 'error')
    return (
      <p role="alert" className="text-sm text-red-800">
        {load.message}
      </p>
    );
  return null;
}

export default function CourseDetailPage() {
  const { slug = '' } = useParams();
  const [detail, setDetail] = useState<Load<CourseDetail>>({ state: 'loading' });
  const [selected, setSelected] = useState<{ season: Season; lesson: Lesson } | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setDetail({ state: 'loading' });
    getCourse(slug, controller.signal)
      .then((value) => {
        setDetail({ state: 'ready', value });
        const s = value.course.seasons[0];
        if (s?.lessons[0]) setSelected({ season: s, lesson: s.lessons[0] });
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setDetail({ state: 'error', message: errorText(err, 'Course could not be loaded.') });
      });
    return () => controller.abort();
  }, [slug]);

  if (detail.state === 'loading' || detail.state === 'idle') return <p className="card text-sm">Loading course…</p>;
  if (detail.state === 'error')
    return (
      <div className="space-y-3">
        <p role="alert" className="card text-sm text-red-800">
          {detail.message}
        </p>
        <Link to="/courses" className="btn-secondary">
          Back to courses
        </Link>
      </div>
    );

  const { course, assets, lesson_availability } = detail.value;
  return (
    <CourseView
      slug={slug}
      course={course}
      assets={assets ?? []}
      availability={lesson_availability ?? {}}
      selected={selected}
      onSelect={setSelected}
    />
  );
}

function CourseView({
  slug,
  course,
  assets,
  availability,
  selected,
  onSelect,
}: {
  slug: string;
  course: CourseDetail['course'];
  assets: CourseDetail['assets'];
  availability: Record<string, LessonAvailability>;
  selected: { season: Season; lesson: Lesson } | null;
  onSelect: (s: { season: Season; lesson: Lesson }) => void;
}) {
  const assetPaths = useMemo(() => assetPathSet(assets, slug), [assets, slug]);
  const widgetPaths = useMemo(
    () => [...assetPaths].filter((p) => p.startsWith('widgets/') && p.endsWith('.json')).sort(),
    [assetPaths],
  );
  const [widgetPath, setWidgetPath] = useState<string | null>(null);

  return (
    <div className="space-y-6">
      <div>
        <Link to="/courses" className="text-sm text-brand-navy hover:underline">
          ← All courses
        </Link>
        <h1 className="mt-1 text-3xl">{course.title}</h1>
      </div>

      <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
        <nav aria-label="Curriculum" className="card space-y-4 p-4">
          {course.seasons.map((s) => (
            <div key={s.number}>
              <h2 className="text-base font-semibold">
                Season {s.number}: {s.title}
              </h2>
              <ol className="mt-1 space-y-1">
                {s.lessons.map((l) => {
                  const active = selected?.lesson.id === l.id;
                  const hasLab = assetPaths.has(sandboxPathForLesson(l.id));
                  return (
                    <li key={l.id}>
                      <button
                        type="button"
                        aria-current={active ? 'true' : undefined}
                        onClick={() => onSelect({ season: s, lesson: l })}
                        className={`w-full rounded px-2 py-1 text-left text-sm ${active ? 'bg-brand-navy text-white' : 'hover:bg-brand-surface'}`}
                      >
                        {l.title}
                        {l.duration_minutes ? <span className="opacity-75"> · {l.duration_minutes} min</span> : null}
                        {hasLab && <span className="opacity-75"> · lab</span>}
                      </button>
                    </li>
                  );
                })}
              </ol>
            </div>
          ))}
          {course.capstone?.title && (
            <div className="border-t border-slate-200 pt-3">
              <h2 className="text-base font-semibold">Capstone</h2>
              <p className="text-sm font-medium">{course.capstone.title}</p>
              {course.capstone.brief && <p className="mt-1 text-sm text-slate-700">{course.capstone.brief}</p>}
            </div>
          )}
        </nav>

        <div className="space-y-6">
          {selected ? (
            <>
              <LessonPanel
                key={selected.lesson.id}
                slug={slug}
                lesson={selected.lesson}
                assetPaths={assetPaths}
                availability={availability[selected.lesson.id]}
              />
              <PracticeLab key={`lab-${selected.lesson.id}`} slug={slug} lesson={selected.lesson} assetPaths={assetPaths} />
            </>
          ) : (
            <p className="card text-sm">This course has no lessons yet.</p>
          )}
          {selected && <SeasonQuiz key={selected.season.number} slug={slug} season={selected.season} assetPaths={assetPaths} />}
          {selected && (
            <SeasonProject key={`project-${selected.season.number}`} slug={slug} season={selected.season} assetPaths={assetPaths} />
          )}
          {widgetPaths.length > 0 && (
            <section className="card space-y-3" aria-labelledby="widgets-h">
              <h2 id="widgets-h" className="text-xl">
                Interactive exercises
              </h2>
              <label htmlFor="widget-select" className="field-label">
                Choose an exercise
              </label>
              <select
                id="widget-select"
                className="field-input max-w-md"
                value={widgetPath ?? ''}
                onChange={(e) => setWidgetPath(e.target.value || null)}
              >
                <option value="">Select…</option>
                {widgetPaths.map((p) => (
                  <option key={p} value={p}>
                    {p.slice('widgets/'.length, -'.json'.length)}
                  </option>
                ))}
              </select>
              {widgetPath && <WidgetLoader key={widgetPath} slug={slug} path={widgetPath} />}
            </section>
          )}
          {assetPaths.has(CAPSTONE_PATH) && <Capstone slug={slug} />}
        </div>
      </div>
    </div>
  );
}

function LessonPanel({
  slug,
  lesson,
  assetPaths,
  availability,
}: {
  slug: string;
  lesson: Lesson;
  assetPaths: Set<string>;
  availability?: LessonAvailability;
}) {
  // A lesson that failed quality checks is not playable; its files answer 409, so don't fetch them (Req 32.6).
  const unavailable = availability?.available === false;
  const videoPath = unavailable ? null : findAsset(assetPaths, `videos/${lesson.id}.mp4`, lesson.id, 'mp4');
  const vttPath = unavailable ? null : findAsset(assetPaths, `videos/${lesson.id}.vtt`, lesson.id, 'vtt');
  const video = useBlobUrl(slug, videoPath);
  const captions = useBlobUrl(slug, vttPath);
  const hasDemo = assetPaths.has(shotlistPathForLesson(lesson.id));
  const demo = useLoad(hasDemo ? `${slug}/${lesson.id}` : null, (signal) => getDemoStatus(slug, lesson.id, signal));

  return (
    <section className="card space-y-3" aria-labelledby="lesson-h">
      <h2 id="lesson-h" className="text-2xl">
        {lesson.title}
      </h2>
      {lesson.summary && <p className="text-slate-700">{lesson.summary}</p>}
      {unavailable && (
        <p role="status" className="rounded border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
          {availability?.message || 'This lesson is not available right now.'}
        </p>
      )}
      {!unavailable && !videoPath && <p className="text-sm text-slate-600">No video has been rendered for this lesson yet.</p>}
      {video.state === 'loading' && <p className="text-sm" aria-live="polite">Loading video…</p>}
      {video.state === 'error' && (
        <p role="alert" className="text-sm text-red-800">
          {video.message}
        </p>
      )}
      {video.state === 'ready' && (
        <VideoPlayer
          src={video.value}
          captionsSrc={captions.state === 'ready' ? captions.value : undefined}
          captionsLang="en"
          title={`Lesson video: ${lesson.title}`}
        />
      )}
      {video.state === 'ready' && vttPath && captions.state !== 'ready' && (
        <p className="text-sm text-slate-600">{captions.state === 'error' ? 'Captions could not be loaded.' : 'Loading captions…'}</p>
      )}
      {hasDemo && (
        <div className="border-t border-slate-200 pt-3">
          <h3 className="mb-1 font-semibold">Terminal demo</h3>
          <LoadStatus load={demo} what="demo status" />
          {demo.state === 'ready' && <DemoStatusView demo={demo.value} />}
        </div>
      )}
    </section>
  );
}

function PracticeLab({ slug, lesson, assetPaths }: { slug: string; lesson: Lesson; assetPaths: Set<string> }) {
  const hasLab = assetPaths.has(sandboxPathForLesson(lesson.id));
  const lab = useLoad(hasLab ? `${slug}/${lesson.id}` : null, (signal) => getLab(slug, lesson.id, signal), 'The practice lab could not be loaded.');
  return (
    <section className="card space-y-3" aria-labelledby="lab-h">
      <h2 id="lab-h" className="text-xl">
        Practice lab
      </h2>
      {!hasLab && (
        <p className="text-sm text-slate-600">
          There is no hands-on lab for this lesson. Pick a lesson marked “lab” in the curriculum, or try the season quiz
          below.
        </p>
      )}
      <LoadStatus load={lab} what="practice lab" />
      {lab.state === 'ready' && <LabView lab={lab.value} />}
    </section>
  );
}

function SeasonQuiz({ slug, season, assetPaths }: { slug: string; season: Season; assetPaths: Set<string> }) {
  const path = quizPathForSeason(season.number);
  const [open, setOpen] = useState(false);
  const quiz = useLoad(open ? path : null, (signal) => getQuiz(slug, path, signal), 'The quiz could not be loaded.');
  if (!assetPaths.has(path)) return null;
  return (
    <section className="card space-y-3" aria-labelledby="quiz-h">
      <h2 id="quiz-h" className="text-xl">
        Season {season.number} practice quiz
      </h2>
      {!open && (
        <button type="button" className="btn-secondary" onClick={() => setOpen(true)}>
          Start quiz
        </button>
      )}
      <LoadStatus load={quiz} what="quiz" />
      {quiz.state === 'ready' && <QuizView quiz={quiz.value} />}
    </section>
  );
}

function SeasonProject({ slug, season, assetPaths }: { slug: string; season: Season; assetPaths: Set<string> }) {
  const path = seasonProjectPath(season.number);
  const exists = assetPaths.has(path);
  const project = useLoad(exists ? path : null, (signal) => getAssessment(slug, path, signal), 'The project brief could not be loaded.');
  if (!exists) return null;
  return (
    <section className="card space-y-3" aria-labelledby="project-h">
      <h2 id="project-h" className="text-xl">
        Season {season.number} project
      </h2>
      <LoadStatus load={project} what="project brief" />
      {project.state === 'ready' && <AssessmentView assessment={project.value} />}
    </section>
  );
}

function Capstone({ slug }: { slug: string }) {
  const capstone = useLoad(CAPSTONE_PATH, (signal) => getAssessment(slug, CAPSTONE_PATH, signal), 'The capstone brief could not be loaded.');
  return (
    <section className="card space-y-3" aria-labelledby="capstone-h">
      <h2 id="capstone-h" className="text-xl">
        Capstone
      </h2>
      <LoadStatus load={capstone} what="capstone brief" />
      {capstone.state === 'ready' && <AssessmentView assessment={capstone.value} />}
    </section>
  );
}

function WidgetLoader({ slug, path }: { slug: string; path: string }) {
  const widget = useLoad(path, (signal) => getCourseJson<Widget>(slug, path, signal));
  if (widget.state === 'loading' || widget.state === 'idle') return <p className="text-sm">Loading exercise…</p>;
  if (widget.state === 'error')
    return (
      <p role="alert" className="text-sm text-red-800">
        {widget.message}
      </p>
    );
  return <WidgetView widget={widget.value} />;
}
