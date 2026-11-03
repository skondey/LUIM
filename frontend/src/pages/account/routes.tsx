import { Route } from 'react-router-dom';
import RequireAccess from '../../auth/RequireAccess';
import MfaDisablePage from './MfaDisablePage';
import MfaEnrolPage from './MfaEnrolPage';
import RecoveryCodesPage from './RecoveryCodesPage';
import SessionsPage from './SessionsPage';

/**
 * Signed-in account security pages; mount inside `<Routes>` (usually under the app layout).
 * `/mfa/enrol` is the server's redirect target for restricted Sessions (ddi_ai/api/routers/access.py).
 */
export const accountRoutes = (
  <>
    <Route path="/mfa/enrol" element={<RequireAccess><MfaEnrolPage /></RequireAccess>} />
    <Route path="/account/mfa/disable" element={<RequireAccess><MfaDisablePage /></RequireAccess>} />
    <Route path="/account/recovery-codes" element={<RequireAccess><RecoveryCodesPage /></RequireAccess>} />
    <Route path="/account/sessions" element={<RequireAccess><SessionsPage /></RequireAccess>} />
  </>
);
