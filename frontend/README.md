# Kampely web

Next.js 16 (App Router) UI and Backend-for-Frontend. See `docs/architecture/FRONTEND_ARCHITECTURE.md` and ADR-0014.

* `src/app/auth/*` — OIDC login (PKCE, state, nonce), callback, logout (POST + CSRF)
* `src/app/api/[...path]` — BFF proxy to the API: session bearer token, CSRF + Origin checks, header allow-lists
* `src/lib/server/session.ts` — Redis sessions; tokens AES-GCM encrypted at rest, never sent to the browser
* `src/lib/api/schema.d.ts` — generated from `backend/openapi.json` (`pnpm gen:api`)

```bash
pnpm dev | pnpm lint | pnpm typecheck | pnpm test | pnpm build | pnpm e2e:smoke
```
