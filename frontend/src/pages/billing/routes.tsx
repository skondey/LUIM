import { Route } from 'react-router-dom';
import RequireAccess from '../../auth/RequireAccess';
import CheckoutReturnPage from './CheckoutReturnPage';
import ManageBillingPage from './ManageBillingPage';
import MyCoursesPage from './MyCoursesPage';
import PricingPage from './PricingPage';

/**
 * The public pricing page; mount inside `<Routes>` without `RequireAccess` (a Public_Page, Req 7.1).
 * `/pricing?plan=<id>` is the 402 redirect target (ddi_ai/api/routers/access.py) and highlights that
 * Plan; `/pricing?cancelled=1` shows the "no payment was taken" message. `/catalogue` is routed in
 * `App.tsx` because its signed-in and signed-out pages differ.
 */
export const billingCatalogueRoutes = (
  <>
    <Route path="/pricing" element={<PricingPage />} />
  </>
);

/**
 * Signed-in billing pages, each behind `RequireAccess`: the hosted checkout return page
 * (`/billing/return?purchase=<id>[&cancelled=1]`, ddi_ai/billing/checkout.py), manage
 * billing and my courses. Mount inside `<Routes>`.
 */
export const billingAccountRoutes = (
  <>
    <Route
      path="/billing/return"
      element={
        <RequireAccess>
          <CheckoutReturnPage />
        </RequireAccess>
      }
    />
    <Route
      path="/billing"
      element={
        <RequireAccess>
          <ManageBillingPage />
        </RequireAccess>
      }
    />
    <Route
      path="/my-courses"
      element={
        <RequireAccess>
          <MyCoursesPage />
        </RequireAccess>
      }
    />
  </>
);
