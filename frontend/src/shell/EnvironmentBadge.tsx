/** `app.environment` as plain text (Req 7.10). Shown only at 951 px and wider (Req 30.3, 30.4). */
export const PRODUCTION_ENVIRONMENT = 'production';

export default function EnvironmentBadge({ environment }: { environment: string | null }) {
  // The server sends null for production. The check here is the same exact, case-sensitive rule (Req 7.11).
  if (environment === null || environment === PRODUCTION_ENVIRONMENT) return null;
  return (
    <span className="hidden laptop:inline-flex items-center rounded-full border border-label px-2.5 py-0.5 text-xs font-semibold text-label">
      {environment}
    </span>
  );
}
