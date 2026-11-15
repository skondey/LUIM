import { useAuth } from '../../auth/AuthContext';
import CataloguePage from '../../pages/billing/CataloguePage';
import DashboardShell from '../../shell/DashboardShell';
import PublicLayout from '../../shell/PublicLayout';
import ExploreView from './ExploreView';

/**
 * `/catalogue`. A signed-in user gets the Explore view inside the Dashboard_Shell. A signed-out
 * visitor gets the public Catalogue page (Req 16, design Part F route map). The route waits for the
 * session check, so the page does not change once the check has finished.
 */
export default function CatalogueRoute() {
  const { user, initializing } = useAuth();
  if (initializing) {
    return (
      <PublicLayout>
        <p role="status" className="py-8 text-center text-muted">
          Loading…
        </p>
      </PublicLayout>
    );
  }
  if (user === null) {
    return (
      <PublicLayout>
        <CataloguePage />
      </PublicLayout>
    );
  }
  return (
    <DashboardShell>
      <ExploreView />
    </DashboardShell>
  );
}
