import { Route } from 'react-router-dom';
import RequireAccess from '../../auth/RequireAccess';
import PrivacySettings from './PrivacySettings';

/** Signed-in privacy settings; mount inside `<Routes>` (usually under the app layout). */
export const privacyRoutes = (
  <Route path="/settings/privacy" element={<RequireAccess><PrivacySettings /></RequireAccess>} />
);
