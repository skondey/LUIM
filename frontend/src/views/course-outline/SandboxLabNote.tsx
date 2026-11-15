/** The text the outline shows when the Current_Run has no sandbox labs (Req 8.3). */
export const SANDBOX_LAB_NOTE_TEXT = 'This course has no sandbox labs.';

/**
 * The Sandbox_Lab_Note (Req 8.3, 8.4). It is a plain paragraph in the outline, so screen readers
 * read it as ordinary page text. It is not a live region. It uses existing colour classes only (Req 10.1).
 */
export default function SandboxLabNote() {
  return <p className="text-sm text-muted">{SANDBOX_LAB_NOTE_TEXT}</p>;
}
