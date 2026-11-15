import { useId } from 'react';
import { useNavigate } from 'react-router-dom';
import { useBranding } from '../../branding/brandingContext';
import { textValue } from '../../shell/identity';
import { ASSISTANT_PATH } from '../shared/paths';

/** The Assistant card. Its name comes from the Org-only `assistant_name` field (Req 18.3, 9.9). */
export default function AssistantCard() {
  const navigate = useNavigate();
  const { values } = useBranding();
  const headingId = useId();
  const name = textValue(values, 'assistant_name');

  return (
    <section aria-labelledby={headingId} className="card space-y-3">
      <span aria-hidden="true" className="icon-tile">
        ✺
      </span>
      <h2 id={headingId} className="font-heading text-lg font-semibold text-fg">
        A little guidance goes a long way.
      </h2>
      <p className="text-sm text-muted">
        {name ? `Meet ${name}, your learning companion. ` : ''}Explore an idea or get help with your next step.
      </p>
      <button type="button" onClick={() => navigate(ASSISTANT_PATH)} className="btn-secondary">
        {name ? `Ask ${name}` : 'Open the assistant'} ✧
      </button>
    </section>
  );
}
