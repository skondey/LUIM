import { useEffect, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ApiError } from '../api/client';
import {
  fetchCourseFileBlob,
  getCourse,
  getCourseJson,
  type CourseDetail,
  type Lesson,
  type Season,
} from '../api/courses';
import QuizView from '../courses/QuizView';
import WidgetView from '../courses/WidgetView';
import { quizPathForSeason, type Quiz } from '../courses/quiz';
import type { Widget } from '../courses/widgets';

type Load<T> = { state: 'idle' } | { state: 'loading' } | { state: 'error'; message: string } | { state: 'ready'; value: T };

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

function useJson<T>(slug: string, path: string | null): Load<T> {
  const [load, setLoad] = useState<Load<T>>({ state: 'idle' });
  useEffect(() => {
    if (!path) {
      setLoad({ state: 'idle' });
      return;
    }
    const controller = new AbortController();
    setLoad({ state: 'loading' });
    getCourseJson<T>(slug, path, controller.signal)
      .then((value) => setLoad({ state: 'ready', value }))
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setLoad({ state: 'error', message: errorText(err, 'File could not be loaded.') });
      });
    return () => controller.abort();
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

  const { course, assets } = detail.value;
  return (
    <CourseView
      slug={slug}
      course={course}
      assetPaths={new Set(assets.map((a) => a.path))}
      selected={selected}
      onSelect={setSelected}
    />
  );
}

function CourseView({
  slug,
  course,
  assetPaths,
  selected,
  onSelect,
}: {
  slug: string;
  course: CourseDetail['course'];
  assetPaths: Set<string>;
  selected: { season: Season; lesson: Lesson } | null;
  onSelect: (s: { season: Season; lesson: Lesson }) => void;
}) {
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
            <LessonPanel key={selected.lesson.id} slug={slug} lesson={selected.lesson} assetPaths={assetPaths} />
          ) : (
            <p className="card text-sm">This course has no lessons yet.</p>
          )}
          {selected && <SeasonQuiz key={selected.season.number} slug={slug} season={selected.season} assetPaths={assetPaths} />}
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
        </div>
      </div>
    </div>
  );
}

function LessonPanel({ slug, lesson, assetPaths }: { slug: string; lesson: Lesson; assetPaths: Set<string> }) {
  const videoPath = findAsset(assetPaths, `videos/${lesson.id}.mp4`, lesson.id, 'mp4');
  const vttPath = findAsset(assetPaths, `videos/${lesson.id}.vtt`, lesson.id, 'vtt');
  const video = useBlobUrl(slug, videoPath);
  const captions = useBlobUrl(slug, vttPath);

  return (
    <section className="card space-y-3" aria-labelledby="lesson-h">
      <h2 id="lesson-h" className="text-2xl">
        {lesson.title}
      </h2>
      {lesson.summary && <p className="text-slate-700">{lesson.summary}</p>}
      {!videoPath && <p className="text-sm text-slate-600">No video has been rendered for this lesson yet.</p>}
      {video.state === 'loading' && <p className="text-sm" aria-live="polite">Loading video…</p>}
      {video.state === 'error' && (
        <p role="alert" className="text-sm text-red-800">
          {video.message}
        </p>
      )}
      {video.state === 'ready' && (
        <video controls className="w-full rounded bg-black" src={video.value} aria-label={`Lesson video: ${lesson.title}`}>
          {captions.state === 'ready' && <track kind="captions" srcLang="en" label="English" src={captions.value} default />}
        </video>
      )}
      {video.state === 'ready' && vttPath && captions.state !== 'ready' && (
        <p className="text-sm text-slate-600">{captions.state === 'error' ? 'Captions could not be loaded.' : 'Loading captions…'}</p>
      )}
    </section>
  );
}

function SeasonQuiz({ slug, season, assetPaths }: { slug: string; season: Season; assetPaths: Set<string> }) {
  const path = quizPathForSeason(season.number);
  const [open, setOpen] = useState(false);
  const quiz = useJson<Quiz>(slug, open ? path : null);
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
      {quiz.state === 'loading' && <p className="text-sm">Loading quiz…</p>}
      {quiz.state === 'error' && (
        <p role="alert" className="text-sm text-red-800">
          {quiz.message}
        </p>
      )}
      {quiz.state === 'ready' && <QuizView quiz={{ ...quiz.value, questions: quiz.value.questions ?? [] }} />}
    </section>
  );
}

function WidgetLoader({ slug, path }: { slug: string; path: string }) {
  const widget = useJson<Widget>(slug, path);
  if (widget.state === 'loading' || widget.state === 'idle') return <p className="text-sm">Loading exercise…</p>;
  if (widget.state === 'error')
    return (
      <p role="alert" className="text-sm text-red-800">
        {widget.message}
      </p>
    );
  return <WidgetView widget={widget.value} />;
}
