import { describe, expect, it } from 'vitest';
import {
  activeItem,
  buildNavSections,
  EDIT_PICKER_PATH,
  editCoursePath,
  visibleSections,
} from '../../shell/navigation';

const ALL_ALLOWED = [
  'runs',
  'consent',
  'upload-recording',
  'record-microphone',
  'voice-profiles',
  'edit-program',
  'admin-console',
  'org-branding',
];

const sectionsFor = (lastRun: string | null = null, allowed: string[] = ALL_ALLOWED) =>
  visibleSections(buildNavSections(lastRun), allowed);

const itemsFor = (lastRun: string | null = null, allowed: string[] = ALL_ALLOWED) =>
  sectionsFor(lastRun, allowed).flatMap((section) => section.items);

const activeFor = (pathname: string, allowed: string[] = ALL_ALLOWED) =>
  activeItem(pathname, sectionsFor(null, allowed));

describe('Dashboard_Shell navigation', () => {
  it('has the Menu, Studio and Admin sections, with the seven menu items in order', () => {
    const sections = buildNavSections(null);
    expect(sections.map((s) => s.title)).toEqual(['Menu', 'Studio', 'Admin']);
    expect(sections[0].items.map((i) => i.label)).toEqual([
      'Home',
      'Create a course',
      'My learning',
      'Explore',
      'Certificates',
      'Saved',
      'Settings',
    ]);
  });

  it('lists the Studio and Admin items in the order of Req 8.3 and 8.4', () => {
    const sections = buildNavSections(null);
    expect(sections[1].items.map((i) => i.label)).toEqual([
      'Runs',
      'Consent',
      'Upload recording',
      'Record with microphone',
      'Voice profiles',
      'Edit program',
    ]);
    expect(sections[2].items.map((i) => i.label)).toEqual(['Admin console', 'Organisation branding']);
  });

  it('keeps every menu item for every user, and filters Studio and Admin by the allowed ids', () => {
    expect(sectionsFor(null, []).map((s) => s.id)).toEqual(['menu']);
    expect(sectionsFor(null, []).flatMap((s) => s.items).map((i) => i.id)).toHaveLength(7);

    const onlyConsent = sectionsFor(null, ['consent']);
    expect(onlyConsent.map((s) => s.id)).toEqual(['menu', 'studio']);
    expect(onlyConsent[1].items.map((i) => i.id)).toEqual(['consent']);
  });

  it('routes Runs to the latest run, or to the courses list when there is none', () => {
    expect(itemsFor(null).find((i) => i.id === 'runs')?.to).toBe('/courses');
    expect(itemsFor('r 1').find((i) => i.id === 'runs')?.to).toBe('/runs/r%201');
  });

  it('routes the menu items to the paths of Req 8.2', () => {
    const to = Object.fromEntries(itemsFor().map((i) => [i.id, i.to]));
    expect(to).toMatchObject({
      home: '/',
      'create-course': '/courses/new',
      'my-learning': '/courses',
      explore: '/catalogue',
      certificates: '/certificates',
      saved: '/saved',
      settings: '/settings',
      consent: '/consent',
      'upload-recording': '/enroll/upload',
      'record-microphone': '/enroll/microphone',
      'voice-profiles': '/profiles',
      'edit-program': EDIT_PICKER_PATH,
      'admin-console': '/admin/users',
      'org-branding': '/organisation/branding',
    });
  });

  it('marks exactly one item active for each mapped path', () => {
    expect(activeFor('/')).toBe('home');
    expect(activeFor('/courses/new')).toBe('create-course');
    expect(activeFor('/courses')).toBe('my-learning');
    expect(activeFor('/courses/docker')).toBe('my-learning');
    expect(activeFor('/courses/docker/lessons/s01e01')).toBe('my-learning');
    expect(activeFor('/courses/docker/edit')).toBe('edit-program');
    expect(activeFor(EDIT_PICKER_PATH)).toBe('edit-program');
    expect(activeFor('/catalogue')).toBe('explore');
    expect(activeFor('/certificates')).toBe('certificates');
    expect(activeFor('/saved')).toBe('saved');
    expect(activeFor('/settings')).toBe('settings');
    expect(activeFor('/settings/privacy')).toBe('settings');
    expect(activeFor('/runs/abc')).toBe('runs');
    expect(activeFor('/consent')).toBe('consent');
    expect(activeFor('/enroll/upload')).toBe('upload-recording');
    expect(activeFor('/enroll/microphone')).toBe('record-microphone');
    expect(activeFor('/profiles')).toBe('voice-profiles');
    expect(activeFor('/profiles/1/verify')).toBe('voice-profiles');
    expect(activeFor('/admin/users')).toBe('admin-console');
    expect(activeFor('/organisation/branding')).toBe('org-branding');
  });

  it('marks no item active on a path without an item', () => {
    expect(activeFor('/search')).toBeNull();
    expect(activeFor('/assistant')).toBeNull();
    expect(activeFor('/account')).toBeNull();
    expect(activeFor('/billing')).toBeNull();
  });

  it('does not mark a hidden Studio item active', () => {
    expect(activeFor('/consent', [])).toBeNull();
  });

  it('encodes slugs in edit links', () => {
    expect(editCoursePath('a/b')).toBe('/courses/a%2Fb/edit');
  });
});
