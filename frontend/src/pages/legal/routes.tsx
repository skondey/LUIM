import { Route } from 'react-router-dom';
import LegalAcceptPage from './LegalAcceptPage';
import LegalDocumentPage from './LegalDocumentPage';

/**
 * Legal pages; mount inside `<Routes>` outside the signed-in Layout (each page renders its
 * own shell with the legal footer). `/legal/accept` must stay reachable while acceptance is
 * pending, so do not wrap it in RequireAccess; the API enforces sign-in.
 */
export const legalRoutes = (
  <>
    <Route path="/legal/accept" element={<LegalAcceptPage />} />
    <Route path="/legal/:type" element={<LegalDocumentPage />} />
  </>
);
