import { useState } from 'react';
import { ApiError } from '../api/client';
import { deleteVoice, deleteVoiceConfirmText, type DeleteVoiceResult } from '../api/voice';

export interface DeleteVoiceButtonProps {
  id: string;
  name: string;
  onDeleted: (result: DeleteVoiceResult) => void;
  /** Visible label; screen readers also hear the profile name. */
  label?: string;
  className?: string;
}

/** Danger button: asks for confirmation, then DELETE /api/voices/{id}. Errors are announced inline. */
export default function DeleteVoiceButton({
  id,
  name,
  onDeleted,
  label = 'Delete voice profile',
  className = 'btn-danger',
}: DeleteVoiceButtonProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onClick() {
    if (!window.confirm(deleteVoiceConfirmText(name))) return;
    setBusy(true);
    setError(null);
    let result: DeleteVoiceResult;
    try {
      result = await deleteVoice(id);
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : 'The voice profile could not be deleted.');
      setBusy(false);
      return;
    }
    onDeleted(result); // the caller usually unmounts this button (navigation / row removal)
  }

  return (
    <span className="inline-flex flex-col gap-1">
      <button type="button" className={className} onClick={onClick} disabled={busy} aria-busy={busy}>
        {busy ? 'Deleting…' : label}
        <span className="sr-only"> ({name})</span>
      </button>
      {error && (
        <span role="alert" className="text-sm text-red-800">
          {error}
        </span>
      )}
    </span>
  );
}
