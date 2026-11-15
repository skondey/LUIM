import { describe, expect, it } from 'vitest';
import type { Lesson, Season } from '../../api/courses';
import { quizPathForSeason } from '../../courses/quiz';
import { sandboxPathForLesson } from '../../courses/sandbox';
import {
  courseContentTypes,
  firstLessonFor,
  lessonVideoPath,
  locateLesson,
  nextLessonAfter,
  seasonContentTypes,
  totalSeasons,
  type CourseStructure,
} from './courseModel';

const lesson = (id: string): Lesson => ({ id, title: `Lesson ${id}` });
const season = (number: number, lessons: Lesson[]): Season => ({ number, title: `Season ${number}`, lessons });

const course: CourseStructure = {
  slug: 'docker',
  title: 'Docker',
  seasons: [season(1, [lesson('s1a'), lesson('s1b')]), season(2, [lesson('s2a')])],
  capstone: { title: 'Final project' },
};

describe('lesson order', () => {
  it('finds a lesson and its season', () => {
    expect(locateLesson(course, 's2a')?.season.number).toBe(2);
    expect(locateLesson(course, 'missing')).toBeNull();
  });

  it('opens the first lesson without a completion, else the first lesson of the course', () => {
    expect(firstLessonFor(course, new Set(['s1a']))?.lesson.id).toBe('s1b');
    expect(firstLessonFor(course, new Set(['s1a', 's1b', 's2a']))?.lesson.id).toBe('s1a');
    expect(firstLessonFor({ ...course, seasons: [] }, new Set())).toBeNull();
  });

  it('moves to the first lesson of the next season at a season end, and to nothing after the last lesson', () => {
    expect(nextLessonAfter(course, 's1b')?.lesson.id).toBe('s2a');
    expect(nextLessonAfter(course, 's2a')).toBeNull();
  });

  it('counts the capstone as a season', () => {
    expect(totalSeasons(course)).toBe(3);
    expect(totalSeasons({ ...course, capstone: null })).toBe(2);
  });
});

describe('lesson assets', () => {
  it('uses the conventional video path, else a file that ends with the lesson id', () => {
    expect(lessonVideoPath(new Set(['videos/s1a.mp4']), 's1a')).toBe('videos/s1a.mp4');
    expect(lessonVideoPath(new Set(['videos/extra/s1b.mp4']), 's1b')).toBe('videos/extra/s1b.mp4');
    expect(lessonVideoPath(new Set(['videos/other.mp4']), 's1a')).toBeNull();
  });

  it('lists content types in outline order and only those that exist', () => {
    const assets = new Set([quizPathForSeason(2), 'videos/s1a.mp4', sandboxPathForLesson('s1b')]);
    expect(seasonContentTypes(course.seasons[0], assets)).toEqual(['videos', 'labs']);
    expect(seasonContentTypes(course.seasons[1], assets)).toEqual(['quiz']);
    expect(courseContentTypes(course, assets)).toEqual(['videos', 'labs', 'quiz']);
  });
});
