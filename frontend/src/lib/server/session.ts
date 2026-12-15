import "server-only";
import { cookies } from "next/headers";
import { config } from "./config";
import { open, randomToken, seal } from "./crypto";
import { redis } from "./redis";

/**
 * Server-side sessions (ADR-0004): the browser only holds an opaque id in an
 * HttpOnly cookie; OIDC tokens live encrypted in Redis and never reach the client.
 */
export type SessionData = {
  sub: string;
  name: string;
  email: string;
  accessToken: string;
  accessTokenExpiresAt: number; // epoch seconds
  refreshToken?: string;
  idToken?: string;
  csrfToken: string;
  createdAt: number;
  lastSeenAt: number;
};

const key = () => Buffer.from(config().SESSION_ENCRYPTION_KEY, "base64");
const redisKey = (sid: string) => `adp:sess:${sid}`;
const now = () => Math.floor(Date.now() / 1000);

export async function createSession(data: Omit<SessionData, "csrfToken" | "createdAt" | "lastSeenAt">): Promise<string> {
  const sid = randomToken(32);
  const session: SessionData = { ...data, csrfToken: randomToken(24), createdAt: now(), lastSeenAt: now() };
  await save(sid, session);
  const store = await cookies();
  store.set(config().sessionCookie, sid, {
    httpOnly: true,
    secure: config().secureCookies,
    sameSite: "lax",
    path: "/",
    maxAge: config().SESSION_ABSOLUTE_SECONDS,
  });
  return sid;
}

export async function save(sid: string, session: SessionData): Promise<void> {
  const ttl = Math.max(1, session.createdAt + config().SESSION_ABSOLUTE_SECONDS - now());
  await redis().set(redisKey(sid), seal(JSON.stringify(session), key(), sid), "EX", ttl);
}

/** Returns the session or null (missing, expired, idle-timed-out, or tampered). */
export async function getSession(): Promise<{ sid: string; session: SessionData } | null> {
  const sid = (await cookies()).get(config().sessionCookie)?.value;
  if (!sid || sid.length > 128) return null;
  const blob = await redis().get(redisKey(sid));
  if (!blob) return null;
  let session: SessionData;
  try {
    session = JSON.parse(open(blob, key(), sid)) as SessionData;
  } catch {
    await redis().del(redisKey(sid));
    return null;
  }
  const t = now();
  if (t - session.lastSeenAt > config().SESSION_IDLE_SECONDS || t - session.createdAt > config().SESSION_ABSOLUTE_SECONDS) {
    await redis().del(redisKey(sid));
    return null;
  }
  if (t - session.lastSeenAt > 60) {
    session.lastSeenAt = t;
    await save(sid, session);
  }
  return { sid, session };
}

export async function destroySession(): Promise<SessionData | null> {
  const current = await getSession();
  const store = await cookies();
  // Not store.delete(name): that emits a Set-Cookie without Secure, which
  // browsers reject for the __Host- prefix, so the cookie would survive logout.
  store.set(config().sessionCookie, "", {
    httpOnly: true,
    secure: config().secureCookies,
    sameSite: "lax",
    path: "/",
    maxAge: 0,
  });
  if (current) await redis().del(redisKey(current.sid));
  return current?.session ?? null;
}
