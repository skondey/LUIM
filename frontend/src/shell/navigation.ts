/**
 * Dashboard_Shell navigation (Req 8, design Part F "Sidebar").
 *
 * `scripts/check-menu-icons.mjs` reads this file as text. Keep the format: a section is an object
 * literal with `title` and `items`; an item is an object literal with `id` and `label` (and `to`)
 * written as literals directly inside it.
 */

/** Every Sidebar item id. The Menu_Icon registry may have no glyph yet for some of them. */
export type NavItemId =
  | 'home'
  | 'create-course'
  | 'my-learning'
  | 'explore'
  | 'certificates'
  | 'saved'
  | 'settings'
  | 'runs'
  | 'consent'
  | 'upload-recording'
  | 'record-microphone'
  | 'voice-profiles'
  | 'edit-program'
  | 'admin-console'
  | 'org-branding';

export interface NavItem {
  id: NavItemId;
  label: string;
  to: string;
  /** Whether the item is the current page for `pathname` (Req 8.9). */
  isActive: (pathname: string) => boolean;
}

export interface NavSection {
  id: 'menu' | 'studio' | 'admin';
  title: string;
  items: NavItem[];
}

/** Picker route for "Edit program" (no slug yet). Kept outside /courses/* so no slug can shadow it. */
export const EDIT_PICKER_PATH = '/programs/edit';

export const editCoursePath = (slug: string) => `/courses/${encodeURIComponent(slug)}/edit`;

/** Path segments with empty parts removed: `/courses/a/` gives `['courses', 'a']`, `/` gives `[]`. */
export function segmentsOf(pathname: string): string[] {
  return pathname.split('/').filter((part) => part !== '');
}

/** True when `pathname` is exactly `path`. */
const is = (path: string) => (pathname: string) => {
  const actual = segmentsOf(pathname);
  const expected = segmentsOf(path);
  return actual.length === expected.length && expected.every((part, i) => actual[i] === part);
};

/** True when `pathname` is `path` or any path below it. */
const under = (path: string) => (pathname: string) => {
  const actual = segmentsOf(pathname);
  const expected = segmentsOf(path);
  return actual.length >= expected.length && expected.every((part, i) => actual[i] === part);
};

/** My learning: `/courses`, `/courses/:slug` and paths below it, except `/courses/new` and `/courses/:slug/edit`. */
function myLearningActive(pathname: string): boolean {
  const s = segmentsOf(pathname);
  if (s[0] !== 'courses') return false;
  if (s.length === 1) return true;
  if (s[1] === 'new') return false;
  return !(s.length >= 3 && s[2] === 'edit');
}

/** Edit program: `/programs/edit`, and `/courses/:slug/edit` with anything below it. */
function editProgramActive(pathname: string): boolean {
  const s = segmentsOf(pathname);
  if (is(EDIT_PICKER_PATH)(pathname)) return true;
  return s[0] === 'courses' && s.length >= 3 && s[2] === 'edit';
}

/** Runs: any path below `/runs/`. */
function runsActive(pathname: string): boolean {
  const s = segmentsOf(pathname);
  return s[0] === 'runs' && s.length >= 2;
}

/** Admin console: any `/admin/*` path. */
function adminActive(pathname: string): boolean {
  return segmentsOf(pathname)[0] === 'admin';
}

/**
 * Every Sidebar section, before role filtering. `latestRunId` makes Runs open the newest run;
 * without one, Runs opens the courses list (Req 8.3).
 */
export function buildNavSections(latestRunId: string | null): NavSection[] {
  return [
    {
      id: 'menu',
      title: 'Menu',
      items: [
        { id: 'home', label: 'Home', to: '/', isActive: is('/') },
        { id: 'create-course', label: 'Create a course', to: '/courses/new', isActive: is('/courses/new') },
        { id: 'my-learning', label: 'My learning', to: '/courses', isActive: myLearningActive },
        { id: 'explore', label: 'Explore', to: '/catalogue', isActive: is('/catalogue') },
        { id: 'certificates', label: 'Certificates', to: '/certificates', isActive: is('/certificates') },
        { id: 'saved', label: 'Saved', to: '/saved', isActive: is('/saved') },
        { id: 'settings', label: 'Settings', to: '/settings', isActive: under('/settings') },
      ],
    },
    {
      id: 'studio',
      title: 'Studio',
      items: [
        {
          id: 'runs',
          label: 'Runs',
          to: latestRunId ? `/runs/${encodeURIComponent(latestRunId)}` : '/courses',
          isActive: runsActive,
        },
        { id: 'consent', label: 'Consent', to: '/consent', isActive: is('/consent') },
        { id: 'upload-recording', label: 'Upload recording', to: '/enroll/upload', isActive: is('/enroll/upload') },
        {
          id: 'record-microphone',
          label: 'Record with microphone',
          to: '/enroll/microphone',
          isActive: is('/enroll/microphone'),
        },
        { id: 'voice-profiles', label: 'Voice profiles', to: '/profiles', isActive: under('/profiles') },
        { id: 'edit-program', label: 'Edit program', to: EDIT_PICKER_PATH, isActive: editProgramActive },
      ],
    },
    {
      id: 'admin',
      title: 'Admin',
      items: [
        { id: 'admin-console', label: 'Admin console', to: '/admin/users', isActive: adminActive },
        {
          id: 'org-branding',
          label: 'Organisation branding',
          to: '/organisation/branding',
          isActive: is('/organisation/branding'),
        },
      ],
    },
  ];
}

/**
 * Sections as the signed-in user sees them. The menu section always shows. Studio and Admin keep only
 * the items the server lists in `nav.allowed` (Req 8.5), and a section with no item is dropped.
 */
export function visibleSections(sections: NavSection[], allowed: readonly string[]): NavSection[] {
  const permitted = new Set<string>(allowed);
  return sections
    .map((section) => ({
      ...section,
      items: section.id === 'menu' ? section.items : section.items.filter((item) => permitted.has(item.id)),
    }))
    .filter((section) => section.items.length > 0);
}

/** The one visible item that is the current page for `pathname`, or `null` (Req 8.9). */
export function activeItem(pathname: string, sections: NavSection[]): NavItemId | null {
  for (const section of sections) {
    for (const item of section.items) {
      if (item.isActive(pathname)) return item.id;
    }
  }
  return null;
}
