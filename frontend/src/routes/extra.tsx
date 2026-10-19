/**
 * Extension point for routes added by later tasks (course viewer, profile pages, ...).
 * App.tsx maps every entry into <Routes> inside the main Layout, so new pages can be
 * registered here without editing App.tsx. Set `protected: true` to require sign-in.
 */
import CourseDetailPage from '../pages/CourseDetailPage';
import CoursesPage from '../pages/CoursesPage';
import ProfileDetailPage from '../pages/ProfileDetailPage';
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
];
