/**
 * Extension point for routes added by later tasks (course viewer, profile pages, ...).
 * App.tsx maps every entry into <Routes> inside the main Layout, so new pages can be
 * registered here without editing App.tsx. Set `protected: true` to require sign-in.
 */
import { EDIT_PICKER_PATH } from '../components/layout/navigation';
import AccountPage from '../pages/AccountPage';
import CourseDetailPage from '../pages/CourseDetailPage';
import CoursesPage from '../pages/CoursesPage';
import EditCoursePage from '../pages/EditCoursePage';
import EditCoursePickerPage from '../pages/EditCoursePickerPage';
import ProfileDetailPage from '../pages/ProfileDetailPage';
import ProfilePage from '../pages/ProfilePage';
import VerifyVoicePage from '../pages/VerifyVoicePage';

export interface ExtraRoute {
  path: string;
  element: JSX.Element;
  protected?: boolean;
}

export const extraRoutes: ExtraRoute[] = [
  // Task 29.2: course viewer (static /courses/new still wins over :slug).
  { path: '/courses', element: <CoursesPage />, protected: true },
  { path: '/courses/:slug', element: <CourseDetailPage />, protected: true },
  // Task 29.3: voice profile detail.
  { path: '/profiles/:id', element: <ProfileDetailPage />, protected: true },
  // Live random-phrase verification of a pending_verification profile (Req 11.2).
  { path: '/profiles/:id/verify', element: <VerifyVoicePage />, protected: true },
  // Sidebar redesign: edit program metadata, profile and account pages.
  { path: EDIT_PICKER_PATH, element: <EditCoursePickerPage />, protected: true },
  { path: '/courses/:slug/edit', element: <EditCoursePage />, protected: true },
  { path: '/profile', element: <ProfilePage />, protected: true },
  { path: '/account', element: <AccountPage />, protected: true },
];
