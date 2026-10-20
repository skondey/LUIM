import type { IconName } from './Icon';

export interface NavItem {
  label: string;
  to: string;
  icon: IconName;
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
          label: 'Courses dashboard',
          to: '/courses',
          icon: 'grid',
          isActive: (p) => exact('/courses')(p) || (COURSE_VIEW.test(p) && !COURSE_EDIT.test(p)),
        },
        { label: 'New program', to: '/courses/new', icon: 'plus', isActive: exact('/courses/new') },
        {
          label: lastRunId ? 'Latest run' : 'Runs',
          to: lastRunId ? `/runs/${encodeURIComponent(lastRunId)}` : '/courses',
          icon: 'activity',
          isActive: (p) => p.startsWith('/runs/'),
        },
      ],
    },
    {
      id: 'voice',
      title: 'Voice',
      items: [
        { label: 'Consent', to: '/consent', icon: 'shield', isActive: exact('/consent') },
        { label: 'Upload recording', to: '/enroll/upload', icon: 'upload', isActive: exact('/enroll/upload') },
        { label: 'Record with microphone', to: '/enroll/microphone', icon: 'mic', isActive: exact('/enroll/microphone') },
        { label: 'Voice profiles', to: '/profiles', icon: 'users', isActive: (p) => p === '/profiles' || p.startsWith('/profiles/') },
      ],
    },
    {
      id: 'edit',
      title: 'Edit',
      items: [
        {
          label: 'Edit program',
          to: EDIT_PICKER_PATH,
          icon: 'edit',
          isActive: (p) => exact(EDIT_PICKER_PATH)(p) || COURSE_EDIT.test(p),
        },
      ],
    },
    {
      id: 'profile',
      title: 'Profile',
      items: [{ label: 'My profile', to: '/profile', icon: 'user', isActive: exact('/profile') }],
    },
    {
      id: 'account',
      title: 'Account',
      items: [{ label: 'Account & security', to: '/account', icon: 'key', isActive: exact('/account') }],
    },
  ];
}
