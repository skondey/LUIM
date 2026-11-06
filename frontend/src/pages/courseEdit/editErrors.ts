import { ApiError } from '../../api/client';

/** Readable message for a failed course-edit request (the server's message when it sent one). */
export function editErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return 'Only the course owner or an Admin can change this course.';
    return err.message || fallback;
  }
  return err instanceof Error && err.message ? err.message : fallback;
}
