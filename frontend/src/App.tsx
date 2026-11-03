import { Navigate, Route, Routes } from 'react-router-dom';
import Assistant from './assistant/Assistant';
import { AssistantProvider } from './assistant/AssistantContext';
import RequireAccess from './auth/RequireAccess';
import CookieBanner from './components/CookieBanner';
import Layout from './components/Layout';
import ConsentPage from './pages/ConsentPage';
import EnrollMicrophonePage from './pages/EnrollMicrophonePage';
import EnrollUploadPage from './pages/EnrollUploadPage';
import NewCoursePage from './pages/NewCoursePage';
import NotFoundPage from './pages/NotFoundPage';
import ProfilesPage from './pages/ProfilesPage';
import RunPage from './pages/RunPage';
import { accountRoutes } from './pages/account/routes';
import { adminRoutes } from './pages/admin/routes';
import { billingAccountRoutes, billingCatalogueRoutes } from './pages/billing/routes';
import { legalRoutes } from './pages/legal/routes';
import { privacyRoutes } from './pages/privacy/routes';
import { publicAuthRoutes } from './pages/public/routes';
import { extraRoutes } from './routes/extra';

export default function App() {
  return (
    <AssistantProvider>
      <Routes>
        {/* Old sign-in path; access-check redirects use /sign-in (ddi_ai/api/routers/access.py). */}
        <Route path="login" element={<Navigate to="/sign-in" replace />} />
        <Route path="reset-password" element={<Navigate to="/reset" replace />} />
        {/* Public_Pages: no RequireAccess, outside the signed-in Layout. */}
        {publicAuthRoutes}
        {legalRoutes}
        {billingCatalogueRoutes}
        <Route
          element={
            <RequireAccess>
              <Layout />
            </RequireAccess>
          }
        >
          <Route index element={<Navigate to="/courses/new" replace />} />
          <Route path="courses/new" element={<NewCoursePage />} />
          <Route path="runs/:id" element={<RunPage />} />
          <Route path="consent" element={<ConsentPage />} />
          {/* Upload is the default enrollment path (works in noisy rooms, accepts MP4). */}
          <Route path="enroll" element={<Navigate to="/enroll/upload" replace />} />
          <Route path="enroll/upload" element={<EnrollUploadPage />} />
          <Route path="enroll/microphone" element={<EnrollMicrophonePage />} />
          <Route path="profiles" element={<ProfilesPage />} />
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
        {/* Public extra routes still get the shared Layout chrome. */}
        <Route element={<Layout />}>
          {extraRoutes
            .filter((r) => !r.protected)
            .map((r) => (
              <Route key={r.path} path={r.path} element={r.element} />
            ))}
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
      <Assistant />
      <CookieBanner />
    </AssistantProvider>
  );
}
