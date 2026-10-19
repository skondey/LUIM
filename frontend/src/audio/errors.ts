export type MicErrorKind =
  | 'unsupported'
  | 'permission-denied'
  | 'no-device'
  | 'device-busy'
  | 'disconnected'
  | 'unknown';

export interface MicError {
  kind: MicErrorKind;
  message: string;
}

/** Translate getUserMedia failures into user-facing guidance. */
export function mapGetUserMediaError(err: unknown): MicError {
  const name = err && typeof err === 'object' && 'name' in err ? String((err as { name: unknown }).name) : '';
  switch (name) {
    case 'NotAllowedError':
    case 'PermissionDeniedError':
    case 'SecurityError':
      return {
        kind: 'permission-denied',
        message:
          'Microphone access was blocked. Open your browser site settings, allow the microphone for this page, then try again.',
      };
    case 'NotFoundError':
    case 'DevicesNotFoundError':
    case 'OverconstrainedError':
      return {
        kind: 'no-device',
        message: 'No microphone was found. Connect a microphone or pick a different device, then try again.',
      };
    case 'NotReadableError':
    case 'TrackStartError':
    case 'AbortError':
      return {
        kind: 'device-busy',
        message: 'The microphone is in use by another application or could not be started. Close other apps using it and retry.',
      };
    default:
      return {
        kind: 'unknown',
        message: 'Something went wrong while starting the microphone. Please try again.',
      };
  }
}

export const UNSUPPORTED_ERROR: MicError = {
  kind: 'unsupported',
  message:
    'This browser cannot access the microphone. Use a current version of Chrome, Edge, Firefox or Safari, and open the page over HTTPS or localhost.',
};

export const DISCONNECTED_ERROR: MicError = {
  kind: 'disconnected',
  message: 'The microphone was disconnected. Reconnect it or choose another device.',
};
