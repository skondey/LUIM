/**
 * Text of the Assistant view (Req 18.1, 18.3, 18.9). The Assistant_Name comes from the Org-only branding
 * field, so a User_Branding_Override never changes it.
 */
import { firstWord } from '../home/goals';

/** The greeting for a user with no messages. It uses only the first word of the Display_Name. */
export function assistantGreeting(displayName: string): string {
  const name = firstWord(displayName);
  const opening = name === '' ? 'Hello.' : `Hi ${name}.`;
  return `${opening} Ask about a topic, or a question about lessons, demos and labs.`;
}

/** The accessible name of the message input (Req 18.3). */
export function assistantInputLabel(assistantName: string): string {
  return `Message ${assistantName}`;
}
