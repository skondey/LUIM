import type { ReactElement } from 'react';
import { Route } from 'react-router-dom';
import RequireAccess from '../../auth/RequireAccess';
import AlertsPage from './AlertsPage';
import AuditPage from './AuditPage';
import BillingReviewPage from './BillingReviewPage';
import CapsPage from './CapsPage';
import CostReportsPage from './CostReportsPage';
import EmergencyPage from './EmergencyPage';
import UsersPage from './UsersPage';

/**
 * Admin_Console pages. Each is wrapped in RequireAccess, so the SPA asks
 * `/api/access/check` first (admin only, MFA enrolled); every admin API call is
 * still enforced server-side. Add new pages to `ADMIN_PAGES`.
 */
const ADMIN_PAGES: ReadonlyArray<{ path: string; element: ReactElement }> = [
  { path: '/admin/users', element: <UsersPage /> },
  { path: '/admin/billing-review', element: <BillingReviewPage /> },
  { path: '/admin/alerts', element: <AlertsPage /> },
  { path: '/admin/emergency', element: <EmergencyPage /> },
  { path: '/admin/audit', element: <AuditPage /> },
  { path: '/admin/cost-reports', element: <CostReportsPage /> },
  { path: '/admin/caps', element: <CapsPage /> },
];

/** Mount inside `<Routes>` (usually under the app layout). */
export const adminRoutes = (
  <>
    {ADMIN_PAGES.map(({ path, element }) => (
      <Route key={path} path={path} element={<RequireAccess>{element}</RequireAccess>} />
    ))}
  </>
);
