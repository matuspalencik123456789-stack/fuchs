import { NextResponse, type NextRequest } from "next/server";
import { config } from "@/lib/server/config";
import { safeEqual } from "@/lib/server/crypto";
import { forwardRequestHeaders, forwardResponseHeaders, isAllowedApiPath, isSameOrigin } from "@/lib/server/http";
import { ensureFreshToken } from "@/lib/server/oidc";
import { getSession } from "@/lib/server/session";

/**
 * Backend-for-Frontend proxy: /api/v1/... → API_URL/v1/... with the session's
 * bearer token. State-changing requests must be same-origin AND carry the
 * session CSRF token (double protection on top of SameSite=Lax cookies).
 */
const MAX_BODY_BYTES = 2 * 1024 * 1024;

function problem(status: number, code: string, detail: string) {
  return NextResponse.json(
    { type: `https://docs.kampely.example/problems/${code}`, title: detail, status, detail, code },
    { status, headers: { "content-type": "application/problem+json" } },
  );
}

async function handle(request: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  if (!isAllowedApiPath(path)) return problem(404, "not_found", "Not found");
  const current = await getSession();
  if (!current) return problem(401, "unauthenticated", "Session expired");
  const { sid, session } = current;

  const mutating = !["GET", "HEAD", "OPTIONS"].includes(request.method);
  if (mutating) {
    const csrf = request.headers.get("x-adp-csrf") ?? "";
    if (!isSameOrigin(request, config().APP_URL) || !safeEqual(csrf, session.csrfToken)) {
      return problem(403, "csrf_failed", "Cross-site request rejected");
    }
  }
  if (!(await ensureFreshToken(sid, session))) return problem(401, "unauthenticated", "Session expired");

  let body: ArrayBuffer | undefined;
  if (mutating) {
    body = await request.arrayBuffer();
    if (body.byteLength > MAX_BODY_BYTES) return problem(413, "payload_too_large", "Request body too large");
  }
  const target = new URL(`/${path.map(encodeURIComponent).join("/")}`, config().API_URL);
  target.search = request.nextUrl.search;
  const upstream = await fetch(target, {
    method: request.method,
    headers: forwardRequestHeaders(request.headers, session.accessToken),
    body: body && body.byteLength > 0 ? body : undefined,
    redirect: "manual",
    cache: "no-store",
  });
  return new NextResponse(upstream.body, { status: upstream.status, headers: forwardResponseHeaders(upstream.headers) });
}

export const GET = handle;
export const POST = handle;
export const PUT = handle;
export const PATCH = handle;
export const DELETE = handle;
