import { Navigate, Route, Routes } from 'react-router-dom';
import Assistant from './assistant/Assistant';
import { AssistantProvider } from './assistant/AssistantContext';
import { useAuth } from './auth/AuthContext';
import RequireAccess from './auth/RequireAccess';
import CookieBanner from './components/CookieBanner';
import ConsentPage from './pages/ConsentPage';
import EnrollMicrophonePage from './pages/EnrollMicrophonePage';
import EnrollUploadPage from './pages/EnrollUploadPage';
import NotFoundPage from './pages/NotFoundPage';
import ProfilesPage from './pages/ProfilesPage';
import RunPage from './pages/RunPage';
import { accountRoutes } from './pages/account/routes';
import { adminRoutes } from './pages/admin/routes';
import LandingPage from './pages/landing/LandingPage';
import { billingAccountRoutes, billingCatalogueRoutes } from './pages/billing/routes';
import { legalRoutes } from './pages/legal/routes';
import { privacyRoutes } from './pages/privacy/routes';
import { publicAuthRoutes } from './pages/public/routes';
import { extraRoutes } from './routes/extra';
import DashboardShell from './shell/DashboardShell';
import PublicLayout from './shell/PublicLayout';
import { ToastProvider } from './shell/ToastProvider';
import AssistantView from './views/assistant/AssistantView';
import BrandingEditorView from './views/branding-editor/BrandingEditorView';
import CapstoneView from './views/capstone/CapstoneView';
import CertificatesView from './views/certificates/CertificatesView';
import CatalogueRoute from './views/explore/CatalogueRoute';
import CourseOutlineView from './views/course-outline/CourseOutlineView';
import CreateView from './views/create/CreateView';
import HomeView from './views/home/HomeView';
import LessonView from './views/lesson/LessonView';
import MyLearningView from './views/my-learning/MyLearningView';
import SavedView from './views/saved/SavedView';
import SearchView from './views/search/SearchView';
import SettingsView from './views/settings/SettingsView';

export default function App() {
  const { user, initializing } = useAuth();
  // `/` is the public landing page for a signed-out visitor and the Home view for a signed-in user.
  // While the session check runs, the Home route's access gate shows its loading state.
  const signedOut = !initializing && user === null;
  return (
    <AssistantProvider>
      <ToastProvider>
        <Routes>
          {/* Old sign-in path; access-check redirects use /sign-in (luim/api/routers/access.py). */}
          <Route path="login" element={<Navigate to="/sign-in" replace />} />
          <Route path="reset-password" element={<Navigate to="/reset" replace />} />
          {/* The Catalogue is public for a signed-out visitor and the Explore view for a signed-in user. */}
          <Route path="catalogue" element={<CatalogueRoute />} />
          {/* Public_Pages: no RequireAccess, and their own branding provider (Req 26.1). */}
          <Route element={<PublicLayout />}>
            {signedOut && <Route index element={<LandingPage />} />}
            {publicAuthRoutes}
            {legalRoutes}
            {billingCatalogueRoutes}
            {extraRoutes
              .filter((r) => !r.protected)
              .map((r) => (
                <Route key={r.path} path={r.path} element={r.element} />
              ))}
            <Route path="*" element={<NotFoundPage />} />
          </Route>
          {/* Every signed-in route is a child of the Dashboard_Shell, which runs RequireAccess around the page. */}
          <Route element={<DashboardShell />}>
            {!signedOut && <Route index element={<HomeView />} />}
            <Route path="courses/new" element={<CreateView />} />
            <Route path="courses" element={<MyLearningView />} />
            <Route path="courses/:slug" element={<CourseOutlineView />} />
            <Route path="courses/:slug/lessons/:lessonId" element={<LessonView />} />
            <Route path="courses/:slug/capstone" element={<CapstoneView />} />
            <Route path="runs/:id" element={<RunPage />} />
            <Route path="consent" element={<ConsentPage />} />
            {/* Upload is the default enrollment path (works in noisy rooms, accepts MP4). */}
            <Route path="enroll" element={<Navigate to="/enroll/upload" replace />} />
            <Route path="enroll/upload" element={<EnrollUploadPage />} />
            <Route path="enroll/microphone" element={<EnrollMicrophonePage />} />
            <Route path="profiles" element={<ProfilesPage />} />
            <Route path="certificates" element={<CertificatesView />} />
            <Route path="saved" element={<SavedView />} />
            <Route path="settings" element={<SettingsView />} />
            <Route path="settings/branding" element={<BrandingEditorView mode="user" />} />
            <Route
              path="organisation/branding"
              element={
                <RequireAccess>
                  <BrandingEditorView mode="org" />
                </RequireAccess>
              }
            />
            <Route path="assistant" element={<AssistantView />} />
            <Route path="search" element={<SearchView />} />
            {accountRoutes}
            {billingAccountRoutes}
            {privacyRoutes}
            {adminRoutes}
            {extraRoutes
              .filter((r) => r.protected)
              .map((r) => (
                <Route key={r.path} path={r.path} element={r.element} />
              ))}
          </Route>
        </Routes>
        <Assistant />
        <CookieBanner />
      </ToastProvider>
    </AssistantProvider>
  );
}
