# Native mobile API contract

LUIM keeps the browser session contract and exposes a separate token contract for native iOS, Android, React Native, Flutter, and Capacitor clients.

## Native authentication

Use these HTTPS endpoints:

- `POST /api/auth/native/sign-in` with `{ "email", "password" }`.
- `POST /api/auth/native/mfa/challenge` with `{ "challenge_id", "code" }` when sign-in returns `mfa_required`.
- `POST /api/auth/native/refresh` with `{ "refresh_token" }`.
- `POST /api/auth/native/sign-out` with `Authorization: Bearer <access_token>`.

Native sign-in and refresh responses contain a short-lived `access_token`, its expiry metadata, and an opaque rotating `refresh_token`. These endpoints do not set browser cookies. Native clients must:

1. Keep the access token in memory where possible.
2. Store the refresh token only in iOS Keychain, Android Keystore-backed secure storage, or the equivalent platform secure store.
3. Replace the stored refresh token after every successful refresh.
4. Delete the stored refresh token after sign-out, refresh-token reuse, or any terminal authentication failure.
5. Never put tokens in URLs, query strings, logs, analytics, screenshots, or crash reports.

Protected HTTP requests use `Authorization: Bearer <access_token>`. Cookie CSRF protection applies to browser session cookies; bearer-only native requests do not carry the refresh cookie.

## Native run events

Connect to `wss://<api-host>/api/runs/{run_id}/events`. Do not put an access or refresh token in the URL. Send this JSON object as the first WebSocket message:

```json
{"token":"<short-lived-access-token>"}
```

Native clients may omit the browser `Origin` header. The server still authenticates the first message, enforces the run-view policy, and rejects query-string token parameters. Browser clients continue to require an exact configured Origin.

## Hosting requirements

A deployment may use Docker Compose, Kubernetes, a managed container platform, or equivalent services. The platform must provide equivalent capabilities:

- Long-running FastAPI API service with HTTP and WebSocket upgrades.
- Celery worker and exactly one active Celery beat.
- PostgreSQL with the required migrations and `pgvector`.
- Authenticated Redis for sessions, rate limits, and Celery.
- Private durable S3-compatible object storage when `STORAGE_BACKEND=s3`.
- HTTPS and WSS ingress.
- Secret injection for server-only settings.
- Liveness `/health` and dependency readiness `/ready` probes.

Static frontend hosting is separate from the API. It must support SPA history fallback to `index.html`, build-time `VITE_API_BASE_URL`, and matching `VITE_API_WS_URL` when the API is on another host. Static hosting alone cannot run the API, worker, beat, Redis, or durable storage.

## Storage

Set `STORAGE_BACKEND=s3`, `S3_BUCKET`, and optional `S3_ENDPOINT` and `S3` region configuration for AWS S3 or another S3-compatible provider. Credentials must remain server-side as `S3_ACCESS_KEY` and `S3_SECRET_KEY` or an equivalent workload identity. The bucket must be private and shared by API and worker services. `/ready` and the healthcheck utility perform a write/read/delete probe.

## Mobile app scope

The Vite/React browser frontend is not itself a native mobile application. A native app should use a platform networking and secure-storage implementation for this contract, then add native microphone capture and audio conversion for voice enrollment. The API contract is shared; browser storage, `document.cookie`, `MediaRecorder`, and browser WebSocket assumptions must not be copied into a native client.
