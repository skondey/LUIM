import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { onSignOut } from '../auth/AuthContext';
import { useAssistant } from './AssistantContext';
import Launcher from './Launcher';
import Panel, { type PanelView } from './Panel';

/**
 * The help assistant widget: launcher plus panel (Req 24.1–24.7).
 *
 * Render it inside <AssistantProvider> and the router, outside route layouts, so
 * it shows on every page and keeps its state across route changes.
 */
export default function Assistant() {
  const { open, minimised, openPanel, closePanel, setMinimised } = useAssistant();
  const launcherRef = useRef<HTMLButtonElement>(null);
  const panelId = `${useId()}-assistant-panel`;
  const [view, setView] = useState<PanelView>('chat');
  const expanded = open && !minimised;

  // Sign-out clears the conversation (AssistantContext); drop any half-filled support form too.
  useEffect(() => onSignOut(() => setView('chat')), []);

  const close = useCallback(() => {
    closePanel();
    launcherRef.current?.focus();
  }, [closePanel]);

  const minimise = useCallback(() => {
    setMinimised(true);
    launcherRef.current?.focus();
  }, [setMinimised]);

  const toggle = useCallback(() => {
    if (expanded) closePanel();
    else openPanel();
  }, [expanded, closePanel, openPanel]);

  return (
    <>
      <Panel id={panelId} visible={expanded} view={view} onViewChange={setView} onClose={close} onMinimise={minimise} />
      <Launcher ref={launcherRef} expanded={expanded} controls={panelId} onClick={toggle} />
    </>
  );
}
