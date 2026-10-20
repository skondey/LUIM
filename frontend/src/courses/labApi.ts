/**
 * Typed loaders for course JSON files used by the course page. Each one fetches through
 * the authed `getCourseJson` client and normalises the stored schema to a view model.
 */
import { getCourseJson } from '../api/courses';
import { normalizeAssessment, type Assessment } from './assessment';
import { normalizeQuiz, type Quiz } from './quiz';
import { normalizeSandbox, normalizeShotlist, sandboxPathForLesson, shotlistPathForLesson, type DemoStatus, type Lab } from './sandbox';

export class InvalidCourseFileError extends Error {}

export async function getQuiz(slug: string, path: string, signal?: AbortSignal): Promise<Quiz> {
  return normalizeQuiz(await getCourseJson<unknown>(slug, path, signal));
}

export async function getLab(slug: string, lessonId: string, signal?: AbortSignal): Promise<Lab> {
  const lab = normalizeSandbox(await getCourseJson<unknown>(slug, sandboxPathForLesson(lessonId), signal));
  if (!lab) throw new InvalidCourseFileError('The practice lab file could not be read.');
  return lab;
}

export async function getDemoStatus(slug: string, lessonId: string, signal?: AbortSignal): Promise<DemoStatus> {
  const demo = normalizeShotlist(await getCourseJson<unknown>(slug, shotlistPathForLesson(lessonId), signal));
  if (!demo) throw new InvalidCourseFileError('The demo shot list could not be read.');
  return demo;
}

export async function getAssessment(slug: string, path: string, signal?: AbortSignal): Promise<Assessment> {
  const a = normalizeAssessment(await getCourseJson<unknown>(slug, path, signal));
  if (!a) throw new InvalidCourseFileError('The project brief could not be read.');
  return a;
}
