import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError } from '../api/client';
import { listCourses, type CourseSummary } from '../api/courses';

type LoadState =
  | { state: 'loading' }
  | { state: 'error'; message: string }
  | { state: 'ready'; courses: CourseSummary[] };

export default function CoursesPage() {
  const [data, setData] = useState<LoadState>({ state: 'loading' });

  useEffect(() => {
    const controller = new AbortController();
    listCourses(controller.signal)
      .then((courses) => setData({ state: 'ready', courses }))
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setData({ state: 'error', message: err instanceof ApiError ? err.message : 'Courses could not be loaded.' });
      });
    return () => controller.abort();
  }, []);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-3xl">Courses</h1>
        <Link to="/courses/new" className="btn-accent">
          New course
        </Link>
      </div>
      <div aria-live="polite" aria-busy={data.state === 'loading'}>
        {data.state === 'loading' && <p className="card text-sm">Loading courses…</p>}
        {data.state === 'error' && (
          <p role="alert" className="card text-sm text-red-800">
            {data.message}
          </p>
        )}
        {data.state === 'ready' && data.courses.length === 0 && (
          <p className="card text-sm">No courses yet. Start one from “New course”.</p>
        )}
        {data.state === 'ready' && data.courses.length > 0 && (
          <ul className="grid gap-4 sm:grid-cols-2">
            {data.courses.map((c) => (
              <li key={c.slug} className="card">
                <h2 className="text-xl">
                  <Link to={`/courses/${encodeURIComponent(c.slug)}`} className="hover:underline">
                    {c.title}
                  </Link>
                </h2>
                <p className="mt-1 text-sm text-slate-600">{c.program_name}</p>
                <dl className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-sm">
                  <div>
                    <dt className="inline font-medium">Level: </dt>
                    <dd className="inline capitalize">{c.level}</dd>
                  </div>
                  <div>
                    <dt className="inline font-medium">Seasons: </dt>
                    <dd className="inline">{c.seasons}</dd>
                  </div>
                  <div>
                    <dt className="inline font-medium">Status: </dt>
                    <dd className="inline">{c.status}</dd>
                  </div>
                  <div>
                    <dt className="inline font-medium">Updated: </dt>
                    <dd className="inline">{new Date(c.updated_at).toLocaleDateString()}</dd>
                  </div>
                </dl>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
