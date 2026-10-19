import { Navigate, Route, Routes } from 'react-router-dom';
import RequireAuth from './auth/RequireAuth';
import Layout from './components/Layout';
import ConsentPage from './pages/ConsentPage';
import EnrollMicrophonePage from './pages/EnrollMicrophonePage';
import EnrollUploadPage from './pages/EnrollUploadPage';
import LoginPage from './pages/LoginPage';
import NewCoursePage from './pages/NewCoursePage';
import NotFoundPage from './pages/NotFoundPage';
import ProfilesPage from './pages/ProfilesPage';
import RunPage from './pages/RunPage';
import { extraRoutes } from './routes/extra';

export default function App() {
  return (
    <Routes>
      <Route path="login" element={<LoginPage />} />
      <Route
        element={
          <RequireAuth>
            <Layout />
          </RequireAuth>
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
  );
}
