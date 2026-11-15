import { apiFetch } from './client';
import type { ConsentPayload } from '../consent/validation';

export interface ConsentResponse {
  consent_id: string;
  expires_on?: string;
}

export interface VoiceProfileSummary {
  id: string;
  name: string;
  status?: string;
  created_at?: string;
  version?: number;
  language?: string;
  provider?: string;
  quality_score?: number | null;
}

export type ConsentStatus = 'verified' | 'pending_verification' | 'expired' | 'revoked' | 'not_yet_valid';

/** Live random-phrase verification result stored on the consent (Req 11.2). */
export interface LiveVerificationSummary {
  passed: boolean;
  similarity: number;
  verified_at: string;
}

/** Speaker's own "this is my voice" attestation stored on the consent. */
export interface SelfAttestationSummary {
  attested_at: string;
}

/** voice.verification.mode: how a self-enrolled voice is activated. */
export type VerificationMode = 'attestation' | 'live';

/** Exact statement the speaker ticks (backend: ddi_ai.models.voice.ATTESTATION_TEXT). */
export const ATTESTATION_TEXT = 'This is my own voice and I have the right to clone it.';

/** Consent summary as returned by GET /api/voices/{id}. */
export interface VoiceConsentSummary {
  consent_id?: string | null;
  status?: ConsentStatus;
  scope?: string | string[];
  expires_at?: string | null;
  revoked_at?: string | null;
  signed_at?: string | null;
  verification?: LiveVerificationSummary | null;
  attestation?: SelfAttestationSummary | null;
}

export interface VoiceProfileDetail extends VoiceProfileSummary {
  consent?: VoiceConsentSummary | null;
  /** True while the profile is pending_verification (not cloned until attested or verified live). */
  verification_required?: boolean;
  verification_mode?: VerificationMode;
  /** Optional history of consent records, newest first. */
  consent_history?: VoiceConsentSummary[];
}

export interface AttestResult {
  status: string;
  provider_voice_id: string;
  attested_at: string;
}

/**
 * POST /api/voice/profiles/{id}/attest {confirm: true}: the speaker attests the voice is their own;
 * the backend clones it and activates the profile (attestation mode, own voice only).
 */
export function attestOwnVoice(profileId: string): Promise<AttestResult> {
  return apiFetch<AttestResult>(`/api/voice/profiles/${encodeURIComponent(profileId)}/attest`, {
    method: 'POST',
    body: JSON.stringify({ confirm: true }),
  });
}

/** Same rule as the backend (voice_verification.PROVIDER_VOICE_ID_PATTERN). */
export const ELEVENLABS_VOICE_ID_PATTERN = /^[A-Za-z0-9]{10,64}$/;

export interface LinkProviderVoiceResult extends VoiceProfileSummary {
  provider_voice_id: string;
  /** ElevenLabs category of the linked voice: 'cloned' or 'professional'. */
  voice_category: string;
  attested_at: string;
}

/**
 * POST /api/voice/profiles/{id}/link-provider-voice: attach a voice the speaker cloned in their own
 * ElevenLabs account. The backend checks it at ElevenLabs, records the attestation and activates the profile.
 */
export function linkElevenLabsVoice(
  profileId: string,
  providerVoiceId: string,
  attestOwnVoice: boolean,
): Promise<LinkProviderVoiceResult> {
  return apiFetch<LinkProviderVoiceResult>(
    `/api/voice/profiles/${encodeURIComponent(profileId)}/link-provider-voice`,
    {
      method: 'POST',
      body: JSON.stringify({
        provider: 'elevenlabs',
        provider_voice_id: providerVoiceId,
        attest_own_voice: attestOwnVoice,
      }),
    },
  );
}

export interface VerificationChallenge {
  challenge_id: string;
  phrase: string;
  expires_at: string;
  max_attempts: number;
}

export interface VerificationResult {
  passed: boolean;
  status: string;
  similarity: number | null;
  wer: number | null;
  reasons: string[];
  attempts_remaining: number;
  provider_voice_id: string | null;
}

const profileVerificationPath = (profileId: string) =>
  `/api/voice/profiles/${encodeURIComponent(profileId)}/verification`;

/** POST /api/voice/profiles/{id}/verification/challenge -> a random phrase to read live. */
export function createVerificationChallenge(profileId: string): Promise<VerificationChallenge> {
  return apiFetch<VerificationChallenge>(`${profileVerificationPath(profileId)}/challenge`, { method: 'POST' });
}

/** File name the backend sniffs alongside the bytes; WebM/Opus, Ogg/Opus or WAV are accepted. */
export function verificationFileName(type: string): string {
  const t = type.toLowerCase();
  if (t.includes('wav')) return 'verification.wav';
  if (t.includes('ogg')) return 'verification.ogg';
  return 'verification.webm';
}

/**
 * POST /api/voice/profiles/{id}/verification (multipart: challenge_id, audio).
 * Content-Type is left to the browser (apiFetch skips it for FormData) so the boundary is set.
 */
export function submitVerification(profileId: string, challengeId: string, audio: Blob): Promise<VerificationResult> {
  const form = new FormData();
  form.append('challenge_id', challengeId);
  form.append('audio', audio, verificationFileName(audio.type));
  return apiFetch<VerificationResult>(profileVerificationPath(profileId), { method: 'POST', body: form });
}

/** Milliseconds until an ISO timestamp (0 when past or unparsable). Naive timestamps are read as UTC. */
export function remainingMs(expiresAt: string, now: number = Date.now()): number {
  let iso = expiresAt.trim().replace(/(\.\d{3})\d+/, '$1'); // Python isoformat has microseconds
  if (/T\d/.test(iso) && !/([zZ]|[+-]\d\d:?\d\d)$/.test(iso)) iso += 'Z';
  const t = Date.parse(iso);
  return Number.isFinite(t) ? Math.max(0, t - now) : 0;
}

/** Countdown text "m:ss" (or "h:mm:ss"); partial seconds round up so 0:00 means expired. */
export function formatCountdown(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return '0:00';
  const total = Math.ceil(ms / 1000);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = String(total % 60).padStart(2, '0');
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`;
}

/** Quality score as "NN / 100"; accepts 0–1 or 0–100 scales. */
export function formatQuality(q?: number | null): string {
  if (q === null || q === undefined || !Number.isFinite(q)) return 'not scored';
  return `${Math.round(q <= 1 ? q * 100 : q)} / 100`;
}

/** GET /api/voices/{id} */
export function getVoice(id: string, signal?: AbortSignal): Promise<VoiceProfileDetail> {
  return apiFetch<VoiceProfileDetail>(`/api/voices/${encodeURIComponent(id)}`, { signal });
}

export interface DeleteVoiceResult {
  deleted: boolean;
  /** False when there was no cloned voice or the provider delete failed (see warnings). */
  provider_voice_deleted: boolean;
  warnings: string[];
}

/**
 * DELETE /api/voices/{id}: deletes the cloned voice at the provider (best effort), the recordings,
 * revokes the linked consent and removes the profile. Owner or admin only.
 */
export function deleteVoice(id: string): Promise<DeleteVoiceResult> {
  return apiFetch<DeleteVoiceResult>(`/api/voices/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** Confirmation text shown before deleting a voice profile. */
export function deleteVoiceConfirmText(name: string): string {
  return `Delete '${name}'? This removes your recordings and the cloned voice at ElevenLabs. This can't be undone.`;
}

export interface MicrophoneEnrollmentItem {
  promptId: string;
  wav: Blob;
  durationSec: number;
}

export interface MicrophoneEnrollmentRequest {
  profileName: string;
  consentId: string;
  items: MicrophoneEnrollmentItem[];
  /** The speaker ticked ATTESTATION_TEXT: clone and activate right away (attestation mode). */
  attestOwnVoice?: boolean;
}

export interface EnrollmentResponse {
  profile_id?: string;
  status?: string;
  /** Overall quality of the cleaned enrolment audio, 0–1 (null when not scored). */
  quality_score?: number | null;
  /** Quality of each cleaned file in request order, 0–1 (null when not scored). */
  clip_scores?: (number | null)[];
  [key: string]: unknown;
}

/** POST /api/voice/consent — stores the signed consent record (backend: task 11.x). */
export function createConsent(payload: ConsentPayload): Promise<ConsentResponse> {
  return apiFetch<ConsentResponse>('/api/voice/consent', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

/** Consent state as listed by GET /api/voice/consents. */
export type ConsentRecordStatus = 'in_force' | 'expired' | 'revoked';

export interface ConsentListItem {
  consent_id: string;
  speaker_name: string;
  signed_at: string;
  expires_at: string | null;
  status: ConsentRecordStatus;
  /** Set once the consent was used for a voice profile (a consent serves one profile). */
  linked_profile_id: string | null;
}

/**
 * GET /api/voice/consents — the caller's signed consents, newest first.
 * Admins may pass `speakerId` to list one speaker's. Accepts a bare array or {items: [...]}.
 */
export async function listConsents(signal?: AbortSignal, speakerId?: string): Promise<ConsentListItem[]> {
  const query = speakerId ? `?speaker_id=${encodeURIComponent(speakerId)}` : '';
  const body = await apiFetch<ConsentListItem[] | { items: ConsentListItem[] }>(`/api/voice/consents${query}`, {
    signal,
  });
  if (Array.isArray(body)) return body;
  return body?.items ?? [];
}

/** One ElevenLabs voice from GET /api/voice/provider-voices (the library the server key can use). */
export interface ProviderVoice {
  id: string;
  name: string;
  category: string | null;
  preview_url: string | null;
}

/**
 * GET /api/voice/provider-voices (Studio role). Answers 503 with a message that names
 * ELEVENLABS_API_KEY when the key is not set; the caller shows that message.
 */
export function listProviderVoices(signal?: AbortSignal): Promise<ProviderVoice[]> {
  return apiFetch<ProviderVoice[]>('/api/voice/provider-voices', { signal });
}

/** GET /api/voices — lists the lecturer's voice profiles. Accepts a bare array or {items: [...]} */
export async function listVoices(signal?: AbortSignal): Promise<VoiceProfileSummary[]> {
  const body = await apiFetch<VoiceProfileSummary[] | { items: VoiceProfileSummary[] }>('/api/voices', {
    signal,
  });
  if (Array.isArray(body)) return body;
  return body?.items ?? [];
}

/**
 * POST /api/voice/enroll/microphone (backend: task 11.4)
 * Multipart fields: profile_name, consent_id, and for every prompt (same order)
 * one `files` part (16-bit PCM WAV), one `prompt_ids` part and one `durations` part.
 */
export function uploadMicrophoneEnrollment(req: MicrophoneEnrollmentRequest): Promise<EnrollmentResponse> {
  const form = new FormData();
  form.append('profile_name', req.profileName);
  form.append('consent_id', req.consentId);
  for (const item of req.items) {
    form.append('files', item.wav, `${item.promptId}.wav`);
    form.append('prompt_ids', item.promptId);
    form.append('durations', item.durationSec.toFixed(2));
  }
  if (req.attestOwnVoice) form.append('attest_own_voice', 'true');
  return apiFetch<EnrollmentResponse>('/api/voice/enroll/microphone', {
    method: 'POST',
    body: form,
  });
}
