import { Route } from 'react-router-dom';
import RequireAccess from '../../auth/RequireAccess';
import CataloguePage from './CataloguePage';
import CheckoutReturnPage from './CheckoutReturnPage';
import ManageBillingPage from './ManageBillingPage';
import MyCoursesPage from './MyCoursesPage';
import PricingPage from './PricingPage';

/**
 * Public pricing and Catalogue pages; mount inside `<Routes>` without `RequireAccess`
 * (both are Public_Pages, Req 7.1). `/pricing?plan=<id>` is the 402 redirect target
 * (ddi_ai/api/routers/access.py) and highlights that Plan; `/pricing?cancelled=1`
 * shows the "no payment was taken" message.
 */
export const billingCatalogueRoutes = (
  <>
    <Route path="/pricing" element={<PricingPage />} />
    <Route path="/catalogue" element={<CataloguePage />} />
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
