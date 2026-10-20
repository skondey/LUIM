import { describe, expect, it } from 'vitest';
import { buildNavSections, EDIT_PICKER_PATH, editCoursePath } from './navigation';

const items = (lastRun: string | null = null) => buildNavSections(lastRun).flatMap((s) => s.items);
const activeFor = (pathname: string) => items().filter((i) => i.isActive(pathname)).map((i) => i.label);

describe('sidebar navigation', () => {
  it('has the Menu, Voice, Edit, Profile and Account sections', () => {
    expect(buildNavSections(null).map((s) => s.title)).toEqual(['Menu', 'Voice', 'Edit', 'Profile', 'Account']);
  });

  it('marks exactly one item active per page', () => {
    expect(activeFor('/courses')).toEqual(['Courses dashboard']);
    expect(activeFor('/courses/docker')).toEqual(['Courses dashboard']);
    expect(activeFor('/courses/new')).toEqual(['New program']);
    expect(activeFor('/courses/docker/edit')).toEqual(['Edit program']);
    expect(activeFor(EDIT_PICKER_PATH)).toEqual(['Edit program']);
    expect(activeFor('/runs/abc')).toEqual(['Runs']);
    expect(activeFor('/profiles/1/verify')).toEqual(['Voice profiles']);
    expect(activeFor('/profile')).toEqual(['My profile']);
    expect(activeFor('/account')).toEqual(['Account & security']);
  });

  it('links Runs to the last run when known, else to the courses list', () => {
    expect(items().find((i) => i.icon === 'activity')?.to).toBe('/courses');
    expect(items('r 1').find((i) => i.icon === 'activity')?.to).toBe('/runs/r%201');
  });

  it('encodes slugs in edit links', () => {
    expect(editCoursePath('a/b')).toBe('/courses/a%2Fb/edit');
  });
});
