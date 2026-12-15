import { describe, expect, it, vi } from "vitest";
import { ResponseCookies } from "next/dist/compiled/@edge-runtime/cookies";

const headers = new Headers();
const store = new ResponseCookies(headers);

vi.mock("server-only", () => ({}));
vi.mock("next/headers", () => ({ cookies: async () => store }));
vi.mock("../server/redis", () => ({ redis: () => ({ get: async () => null, del: async () => 0 }) }));
vi.mock("../server/config", () => ({
  config: () => ({ secureCookies: true, sessionCookie: "__Host-adp_sid", SESSION_ENCRYPTION_KEY: "" }),
}));
const { destroySession } = await import("../server/session");

describe("destroySession", () => {
  it("expires the __Host- cookie with the attributes browsers require", async () => {
    await destroySession();
    const setCookie = headers.get("set-cookie") ?? "";
    // Browsers ignore a __Host- Set-Cookie without Secure + Path=/, so the
    // cookie would survive logout (found on staging, 2026-12-15).
    expect(setCookie).toMatch(/^__Host-adp_sid=;/);
    expect(setCookie).toMatch(/; Secure/);
    expect(setCookie).toMatch(/; Path=\//);
    expect(setCookie).toMatch(/; Max-Age=0/);
    expect(setCookie).not.toMatch(/; Domain=/i);
  });
});
