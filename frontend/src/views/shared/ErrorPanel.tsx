/** An error message with a retry control, shown in place of one panel's content. */
export default function ErrorPanel({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div role="alert" className="space-y-3 rounded-2xl border border-danger bg-panel p-4">
      <p className="text-sm font-medium text-fg">{message}</p>
      <button type="button" onClick={onRetry} className="btn-secondary">
        Try again
      </button>
    </div>
  );
}
