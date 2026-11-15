/**
 * Pure helpers over a course's structure (`GET /api/courses/{slug}`): lesson order, the lesson to
 * open next, the content types of each season, and the asset paths of each lesson.
 */
import type { CourseDetail, Lesson, Season } from '../../api/courses';
import { quizPathForSeason } from '../../courses/quiz';
import { sandboxPathForLesson, shotlistPathForLesson } from '../../courses/sandbox';

export type CourseStructure = CourseDetail['course'];

export interface LessonRef {
  season: Season;
  lesson: Lesson;
}

export type ContentType = 'videos' | 'demos' | 'labs' | 'quiz';

/** Labels in the order the outline lists them (Req 13.1, 13.4). */
export const CONTENT_ORDER: readonly ContentType[] = ['videos', 'demos', 'labs', 'quiz'];

export const CONTENT_LABELS: Readonly<Record<ContentType, string>> = {
  videos: 'Lesson videos',
  demos: 'Demos',
  labs: 'Labs',
  quiz: 'Quizzes',
};

/** Every lesson in course order: season by season, lesson by lesson. */
export function lessonsInOrder(course: CourseStructure): LessonRef[] {
  return course.seasons.flatMap((season) => season.lessons.map((lesson) => ({ season, lesson })));
}

/** Seasons plus the capstone, as the backend counts `total_seasons` (Req 14.1). */
export function totalSeasons(course: CourseStructure): number {
  return course.seasons.length + (course.capstone ? 1 : 0);
}

export function locateLesson(course: CourseStructure, lessonId: string): LessonRef | null {
  for (const season of course.seasons) {
    const lesson = season.lessons.find((item) => item.id === lessonId);
    if (lesson) return { season, lesson };
  }
  return null;
}

/** The first lesson, in course order, with no Lesson_Completion. Without one, the first lesson of the course. */
export function firstLessonFor(course: CourseStructure, completed: ReadonlySet<string>): LessonRef | null {
  const ordered = lessonsInOrder(course);
  return ordered.find((ref) => !completed.has(ref.lesson.id)) ?? ordered[0] ?? null;
}

/** The lesson after `lessonId` in course order (the first lesson of the next season at a season end). */
export function nextLessonAfter(course: CourseStructure, lessonId: string): LessonRef | null {
  const ordered = lessonsInOrder(course);
  const index = ordered.findIndex((ref) => ref.lesson.id === lessonId);
  if (index < 0) return null;
  return ordered[index + 1] ?? null;
}

/** The asset path of a lesson video: `videos/<id>.mp4`, else any asset that ends in `<id>.mp4`. */
export function lessonVideoPath(assets: ReadonlySet<string>, lessonId: string): string | null {
  const preferred = `videos/${lessonId}.mp4`;
  if (assets.has(preferred)) return preferred;
  const suffix = `${lessonId}.mp4`;
  for (const path of assets) {
    if (path === suffix || path.endsWith(`/${suffix}`)) return path;
  }
  return null;
}

/** What one lesson has: a video file, a demo, a lab and the season quiz (Req 14.6). */
export interface LessonContent {
  video: string | null;
  demo: boolean;
  lab: boolean;
  quiz: boolean;
}

export function lessonContent(assets: ReadonlySet<string>, ref: LessonRef): LessonContent {
  return {
    video: lessonVideoPath(assets, ref.lesson.id),
    demo: assets.has(shotlistPathForLesson(ref.lesson.id)),
    lab: assets.has(sandboxPathForLesson(ref.lesson.id)),
    quiz: assets.has(quizPathForSeason(ref.season.number)),
  };
}

/** The content types a season contains, in outline order (Req 13.4). */
export function seasonContentTypes(season: Season, assets: ReadonlySet<string>): ContentType[] {
  const found = new Set<ContentType>();
  for (const lesson of season.lessons) {
    const content = lessonContent(assets, { season, lesson });
    if (content.video) found.add('videos');
    if (content.demo) found.add('demos');
    if (content.lab) found.add('labs');
  }
  if (assets.has(quizPathForSeason(season.number))) found.add('quiz');
  return CONTENT_ORDER.filter((type) => found.has(type));
}

/** The content types in the whole course, in outline order (Req 13.1). */
export function courseContentTypes(course: CourseStructure, assets: ReadonlySet<string>): ContentType[] {
  const found = new Set<ContentType>();
  for (const season of course.seasons) {
    for (const type of seasonContentTypes(season, assets)) found.add(type);
  }
  return CONTENT_ORDER.filter((type) => found.has(type));
}
