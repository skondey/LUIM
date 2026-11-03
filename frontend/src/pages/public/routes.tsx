import { Route, useSearchParams } from 'react-router-dom';
import ResetPage from './ResetPage';
import ResetRequestPage from './ResetRequestPage';
import SignInPage from './SignInPage';
import SignUpPage from './SignUpPage';
import VerifyPage from './VerifyPage';
import VerifyPendingPage from './VerifyPendingPage';

/**
 * `/reset` serves both steps: the emailed link is `/reset?token=` (ddi_ai/workers/auth_mail.py),
 * so a token selects the new-password form and no token selects the request form.
 */
function ResetEntry() {
  const [params] = useSearchParams();
  return params.get('token') ? <ResetPage /> : <ResetRequestPage />;
}

/** Public account pages; mount inside `<Routes>` (link paths match ddi_ai/workers/auth_mail.py). */
export const publicAuthRoutes = (
  <>
    <Route path="/sign-in" element={<SignInPage />} />
    <Route path="/sign-up" element={<SignUpPage />} />
    <Route path="/verify-pending" element={<VerifyPendingPage />} />
    <Route path="/verify" element={<VerifyPage />} />
    <Route path="/reset" element={<ResetEntry />} />
    <Route path="/reset/complete" element={<ResetPage />} />
  </>
);
