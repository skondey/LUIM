import { useId, useState } from 'react';
import { useBranding } from '../../branding/brandingContext';
import Panel, { type PanelView } from '../../assistant/Panel';
import { textValue } from '../../shell/identity';
import { useShell } from '../../shell/shellContext';
import { assistantGreeting, assistantInputLabel } from './assistantCopy';

/** Name used when the branding holds no Assistant_Name. */
const FALLBACK_ASSISTANT_NAME = 'Assistant';

/**
 * The Assistant at `/assistant` (Req 18). It shows the same conversation as the Assistant panel, through
 * the shared AssistantContext, so limits, isolation and sign-out clearing are the same. Its chat log is the
 * Panel's live region, which announces each finished reply once.
 */
export default function AssistantView() {
  const baseId = useId();
  const panelId = `${baseId}-assistant`;
  const { values } = useBranding();
  const { displayName } = useShell();
  const [view, setView] = useState<PanelView>('chat');
  const assistantName = textValue(values, 'assistant_name') || FALLBACK_ASSISTANT_NAME;

  return (
    <section aria-labelledby={`${baseId}-heading`} className="space-y-6">
      <header className="space-y-2">
        <p className="eyebrow">Your learning companion</p>
        <h1 id={`${baseId}-heading`} className="font-heading text-3xl font-semibold text-fg">
          A question is a good beginning.
        </h1>
      </header>
      <Panel
        id={panelId}
        visible
        view={view}
        onViewChange={setView}
        onClose={() => undefined}
        onMinimise={() => undefined}
        page={{
          regionLabel: `Conversation with ${assistantName}`,
          inputLabel: assistantInputLabel(assistantName),
          placeholder: 'How do the labs work?',
          greeting: assistantGreeting(displayName),
        }}
      />
    </section>
  );
}
