import { describe, expect, it } from 'vitest';
import { capstoneHref, courseHref, courseRouteSlug, isLessonRoute, lessonHref } from './paths';

describe('courseRouteSlug', () => {
  it('returns the slug of the outline, lesson and capstone paths', () => {
    expect(courseRouteSlug('/courses/docker')).toBe('docker');
    expect(courseRouteSlug('/courses/docker/lessons/s01e01')).toBe('docker');
    expect(courseRouteSlug('/courses/docker/capstone')).toBe('docker');
  });

  it('returns null for pages that are not course pages', () => {
    expect(courseRouteSlug('/courses')).toBeNull();
    expect(courseRouteSlug('/courses/new')).toBeNull();
    expect(courseRouteSlug('/courses/docker/edit')).toBeNull();
    expect(courseRouteSlug('/')).toBeNull();
  });

  it('decodes an encoded slug and rejects malformed encodings', () => {
    expect(courseRouteSlug('/courses/a%20b')).toBe('a b');
    expect(courseRouteSlug('/courses/%E0%A4%A')).toBeNull();
  });
});

describe('isLessonRoute', () => {
  it('matches only the lesson path', () => {
    expect(isLessonRoute('/courses/docker/lessons/s1a')).toBe(true);
    expect(isLessonRoute('/courses/docker')).toBe(false);
    expect(isLessonRoute('/courses/docker/capstone')).toBe(false);
    expect(isLessonRoute('/courses/docker/lessons')).toBe(false);
  });
});

describe('course link builders', () => {
  it('encode the slug and lesson id', () => {
    expect(courseHref('a b')).toBe('/courses/a%20b');
    expect(lessonHref('docker', 'l 1')).toBe('/courses/docker/lessons/l%201');
    expect(capstoneHref('docker')).toBe('/courses/docker/capstone');
  });
});
