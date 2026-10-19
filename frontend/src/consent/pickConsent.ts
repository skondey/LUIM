/** Choosing the consent an enrollment uses (URL > signed this session > newest unused). */
import type { ConsentListItem } from '../api/voice';
import { isConsentActive, type StoredConsent } from './validation';

/** In force and not yet linked to a voice profile: the only consents enrollment accepts. */
export function isUsableConsent(c: ConsentListItem): boolean {
  return c.status === 'in_force' && !c.linked_profile_id;
}

function signedAtMs(c: ConsentListItem): number {
  const t = Date.parse(c.signed_at);
  return Number.isFinite(t) ? t : 0;
}

/** Usable consents, newest signature first. */
export function usableConsents(consents: readonly ConsentListItem[]): ConsentListItem[] {
  return consents.filter(isUsableConsent).sort((a, b) => signedAtMs(b) - signedAtMs(a));
}

export interface DefaultConsentInput {
  /** `?consent_id=` from the URL. */
  urlConsentId?: string | null;
  /** Consent saved in ConsentContext after signing. */
  context?: StoredConsent | null;
  /** GET /api/voice/consents result (empty while loading or when the request failed). */
  consents?: readonly ConsentListItem[];
  today?: Date;
}

/**
 * The consent id to preselect:
 * 1. the URL parameter;
 * 2. the session's consent, if active and (when the list knows it) still usable;
 * 3. the newest usable consent from the list;
 * otherwise ''.
 */
export function pickDefaultConsent({ urlConsentId, context, consents = [], today }: DefaultConsentInput): string {
  const fromUrl = urlConsentId?.trim();
  if (fromUrl) return fromUrl;

  if (context && isConsentActive(context, today)) {
    const listed = consents.find((c) => c.consent_id === context.consentId);
    if (!listed || isUsableConsent(listed)) return context.consentId;
  }

  return usableConsents(consents)[0]?.consent_id ?? '';
}

/** Expiry for display: the date part of an ISO timestamp, or "no expiry". */
export function formatConsentExpiry(expiresAt: string | null | undefined): string {
  if (!expiresAt) return 'no expiry';
  return expiresAt.slice(0, 10);
}
