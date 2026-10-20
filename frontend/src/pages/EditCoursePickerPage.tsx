import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError } from '../api/client';
import { listCourses, type CourseSummary } from '../api/courses';
import { useAuth } from '../auth/AuthContext';
import Icon from '../components/layout/Icon';
import PageHero from '../components/layout/PageHero';
import { editCoursePath } from '../components/layout/navigation';

type LoadState =
  | { state: 'loading' }
  | { state: 'error'; message: string }
  | { state: 'ready'; courses: CourseSummary[] };

/** "Edit program": choose which course to edit. */
export default function EditCoursePickerPage() {
  const { user } = useAuth();
  const [data, setData] = useState<LoadState>({ state: 'loading' });
  const canEdit = user?.role === 'admin' || user?.role === 'lecturer';

  useEffect(() => {
    const ctrl = new AbortController();
    listCourses(ctrl.signal)
      .then((courses) => setData({ state: 'ready', courses }))
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setData({ state: 'error', message: err instanceof ApiError ? err.message : 'Courses could not be loaded.' });
      });
    return () => ctrl.abort();
  }, []);

  return (
    <section aria-labelledby="edit-picker-heading">
      <PageHero
        headingId="edit-picker-heading"
        eyebrow="Edit"
        title="Edit a program"
        lead="Pick a course to update its title, subtitle, description, level or language."
      />
      {!canEdit && (
        <p className="card mb-4 text-sm text-slate-700">
          Your role can view courses but not edit them. Ask an admin or lecturer for help.
        </p>
      )}
      <div aria-live="polite" aria-busy={data.state === 'loading'}>
        {data.state === 'loading' && <p className="card text-sm">Loading courses…</p>}
        {data.state === 'error' && (
          <p role="alert" className="card text-sm text-red-800">
            {data.message}
          </p>
        )}
        {data.state === 'ready' && data.courses.length === 0 && (
          <p className="card text-sm">
            No courses yet.{' '}
            <Link to="/courses/new" className="font-semibold text-brand-navy underline">
              Start a new program
            </Link>
            .
          </p>
        )}
        {data.state === 'ready' && data.courses.length > 0 && (
          <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {data.courses.map((c) => (
              <li key={c.slug} className="card-interactive flex flex-col">
                <div className="flex items-start gap-3">
                  <span className="icon-tile">
                    <Icon name="book" />
                  </span>
                  <div className="min-w-0">
                    <h2 className="font-heading text-lg font-semibold">{c.title}</h2>
                    <p className="truncate text-sm text-slate-600">{c.program_name}</p>
                  </div>
                </div>
                <div className="mt-3 flex flex-wrap gap-2">
                  <span className="badge-outline capitalize">{c.level || 'level not set'}</span>
                  <span className="badge-outline uppercase">{c.language}</span>
                  <span className="badge-outline">{c.status}</span>
                </div>
                <div className="mt-auto flex gap-2 pt-4">
                  {canEdit && (
                    <Link to={editCoursePath(c.slug)} className="btn-primary" aria-label={`Edit ${c.title}`}>
                      <Icon name="edit" className="h-4 w-4" />
                      Edit
                    </Link>
                  )}
                  <Link to={`/courses/${encodeURIComponent(c.slug)}`} className="btn-secondary" aria-label={`View ${c.title}`}>
                    View
                  </Link>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
