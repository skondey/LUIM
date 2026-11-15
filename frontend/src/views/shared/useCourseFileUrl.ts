import { useEffect, useState } from 'react';
import { fetchCourseFileBlob } from '../../api/courses';

export type CourseFileUrl =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'ready'; url: string }
  | { status: 'error' };

/**
 * An object URL for a course file, fetched with the learner's session. The URL is revoked when the
 * path changes or the view unmounts. A missing file gives `error`; `path` null gives `idle`.
 */
export function useCourseFileUrl(slug: string, path: string | null): CourseFileUrl {
  const [state, setState] = useState<CourseFileUrl>({ status: 'idle' });

  useEffect(() => {
    if (path === null) {
      setState({ status: 'idle' });
      return;
    }
    const controller = new AbortController();
    let url: string | null = null;
    setState({ status: 'loading' });
    fetchCourseFileBlob(slug, path, controller.signal).then(
      (blob) => {
        if (controller.signal.aborted) return;
        url = URL.createObjectURL(blob);
        setState({ status: 'ready', url });
      },
      () => {
        if (!controller.signal.aborted) setState({ status: 'error' });
      },
    );
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [slug, path]);

  return state;
}
