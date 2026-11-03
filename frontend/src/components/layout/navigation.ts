import type { NavItemId } from './menuIcons/registry';

export interface NavItem {
  /** Stable id; selects the item's Menu_Icon (`scripts/check-menu-icons.mjs` requires a string literal). */
  id: NavItemId;
  label: string;
  to: string;
  /** Whether the item is the current page for `pathname`. */
  isActive: (pathname: string) => boolean;
}

export interface NavSection {
  id: string;
  title: string;
  items: NavItem[];
}

const exact = (path: string) => (p: string) => p === path || p === `${path}/`;
const COURSE_VIEW = /^\/courses\/(?!new\/?$)[^/]+\/?$/;
const COURSE_EDIT = /^\/courses\/[^/]+\/edit\/?$/;

/** Picker route for "Edit program" (no slug yet). Kept outside /courses/* so no slug can shadow it. */
export const EDIT_PICKER_PATH = '/programs/edit';

export const editCoursePath = (slug: string) => `/courses/${encodeURIComponent(slug)}/edit`;

/** Sidebar sections. `lastRunId` makes "Runs" open the latest run; otherwise it lists courses. */
export function buildNavSections(lastRunId: string | null): NavSection[] {
  return [
    {
      id: 'menu',
      title: 'Menu',
      items: [
        {
          id: 'courses-dashboard',
          label: 'Courses dashboard',
          to: '/courses',
          isActive: (p) => exact('/courses')(p) || (COURSE_VIEW.test(p) && !COURSE_EDIT.test(p)),
        },
        { id: 'new-program', label: 'New program', to: '/courses/new', isActive: exact('/courses/new') },
        {
          id: 'runs',
          label: lastRunId ? 'Latest run' : 'Runs',
          to: lastRunId ? `/runs/${encodeURIComponent(lastRunId)}` : '/courses',
          isActive: (p) => p.startsWith('/runs/'),
        },
      ],
    },
    {
      id: 'voice',
      title: 'Voice',
      items: [
        { id: 'consent', label: 'Consent', to: '/consent', isActive: exact('/consent') },
        { id: 'upload-recording', label: 'Upload recording', to: '/enroll/upload', isActive: exact('/enroll/upload') },
        {
          id: 'record-microphone',
          label: 'Record with microphone',
          to: '/enroll/microphone',
          isActive: exact('/enroll/microphone'),
        },
        {
          id: 'voice-profiles',
          label: 'Voice profiles',
          to: '/profiles',
          isActive: (p) => p === '/profiles' || p.startsWith('/profiles/'),
        },
      ],
    },
    {
      id: 'edit',
      title: 'Edit',
      items: [
        {
          id: 'edit-program',
          label: 'Edit program',
          to: EDIT_PICKER_PATH,
          isActive: (p) => exact(EDIT_PICKER_PATH)(p) || COURSE_EDIT.test(p),
        },
      ],
    },
    {
      id: 'profile',
      title: 'Profile',
      items: [{ id: 'my-profile', label: 'My profile', to: '/profile', isActive: exact('/profile') }],
    },
    {
      id: 'account',
      title: 'Account',
      items: [{ id: 'account-security', label: 'Account & security', to: '/account', isActive: exact('/account') }],
    },
  ];
}
