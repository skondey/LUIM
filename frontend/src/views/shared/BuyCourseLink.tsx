import { Link } from 'react-router-dom';
import { PRIMARY_BUTTON_CLASS } from '../../pages/billing/CataloguePage';

/**
 * The purchase prompt of a Catalogue course the user has no Entitlement for (Req 16.2, 19.6). It opens
 * the pricing page with that Plan highlighted. The price shown on the card comes from the server.
 */
export default function BuyCourseLink({ planId }: { planId: string }) {
  return (
    <Link to={`/pricing?plan=${encodeURIComponent(planId)}`} className={PRIMARY_BUTTON_CLASS}>
      Buy this course
    </Link>
  );
}
