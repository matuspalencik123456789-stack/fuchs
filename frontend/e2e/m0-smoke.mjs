// M0 end-to-end smoke test against a running stack (Keycloak + api + worker + web).
// Locally the web app must be a production build (`make web-prod`): the dev server's CSP is relaxed.
//   node e2e/m0-smoke.mjs            (BASE_URL defaults to http://localhost:3000)
// Against staging: BASE_URL=https://app.<domain> plus the two test users of that realm
// (ALICE_USER/ALICE_PASSWORD, BOB_USER/BOB_PASSWORD, BOB_EMAIL). Defaults = local dev realm.
// Exercises: OIDC login via BFF, HttpOnly session, org creation, client creation,
// demo workflow (ADK agent via fake model) + human ack, invitation of a second user,
// client-scope isolation for that user, CSRF rejection, logout.
import { createRequire } from "node:module";
// Resolved via require so a globally installed Playwright (CI image) also works.
const { chromium } = createRequire(import.meta.url)("playwright");
import assert from "node:assert/strict";

const BASE = process.env.BASE_URL ?? "http://localhost:3000";
// Over HTTPS the BFF uses the __Host- prefix (Secure, Path=/, no Domain).
const SECURE = BASE.startsWith("https://");
const SID = SECURE ? "__Host-adp_sid" : "adp_sid";
const slug = `acme-${Date.now().toString(36)}`;
const ALICE = { user: process.env.ALICE_USER ?? "alice", password: process.env.ALICE_PASSWORD ?? "alice-dev-password" };
const BOB = {
  user: process.env.BOB_USER ?? "bob",
  password: process.env.BOB_PASSWORD ?? "bob-dev-password",
  email: process.env.BOB_EMAIL ?? "bob@example.com",
};

async function login(page, username, password) {
  await page.waitForURL(/\/realms\/adpilot\/protocol\/openid-connect\/auth/);
  await page.fill("#username", username);
  await page.fill("#password", password);
  await page.click("#kc-login");
}

const browser = await chromium.launch();
try {
  // ---------------------------------------------------------------- alice
  const alice = await browser.newContext();
  const page = await alice.newPage();
  const cspViolations = [];
  const watchCsp = (p) => p.on("console", (m) => { if (/Content Security Policy|Refused to (execute|load|apply)/i.test(m.text())) cspViolations.push(m.text()); });
  watchCsp(page);
  await page.goto(BASE);
  await login(page, ALICE.user, ALICE.password);
  await page.waitForURL(`${BASE}/select-organization`);
  console.log("✓ alice logged in via OIDC (PKCE) through the BFF");

  const cookies = await alice.cookies(BASE);
  const sid = cookies.find((c) => c.name === SID);
  assert.ok(sid, "session cookie set");
  assert.equal(sid.httpOnly, true);
  assert.equal(sid.secure, SECURE);
  assert.equal(sid.sameSite, "Lax");
  assert.ok(!(await page.evaluate(() => document.cookie)).includes(SID), "session id not readable by JS");
  assert.ok(!JSON.stringify(cookies).includes("eyJ"), "no JWT in any cookie");
  console.log("✓ session cookie is HttpOnly/SameSite=Lax and holds no tokens");
  const pageResponse = await page.request.get(`${BASE}/select-organization`);
  const csp = pageResponse.headers()["content-security-policy"] ?? "";
  assert.match(csp, /script-src 'self' 'nonce-[A-Za-z0-9+/=]+' 'strict-dynamic'/);
  assert.doesNotMatch(
    csp,
    /unsafe-inline|unsafe-eval/,
    "CSP allows unsafe-*: this looks like the dev server (`pnpm dev` / `make web`). " +
      "Run the smoke test against a production build: `make web-prod` (or `pnpm build && pnpm start`).",
  );

  await page.fill("#org-name", `Acme ${slug}`);
  await page.fill("#org-slug", slug);
  await page.click("text=Create organization");
  await page.waitForURL(`${BASE}/o/${slug}/overview`);
  console.log("✓ organization created");

  await page.click("nav >> text=Clients");
  await page.waitForURL(`${BASE}/o/${slug}/clients`);
  await page.fill("#name", "Trail Outfitters");
  await page.fill("#industry", "Outdoor gear");
  await page.fill("#markets", "DE, AT");
  await page.fill("#cap", "1500.50");
  await page.click("text=Create client");
  await page.waitForSelector("text=Trail Outfitters");
  await page.waitForSelector("text=1,500.50 EUR");
  console.log("✓ client created (money round-trips exactly as micros)");

  await page.click("text=Trail Outfitters");
  await page.fill("input[placeholder='Focus (optional)']", "spring sale");
  await page.click("button:has-text('Run')");
  await page.waitForSelector("text=Latest run: waiting", { timeout: 30000 });
  await page.waitForSelector("text=Markets: DE, AT");
  await page.click("text=Acknowledge brief");
  await page.waitForSelector("text=Latest run: succeeded", { timeout: 30000 });
  console.log("✓ demo workflow: worker → ADK agent → human ack → succeeded");

  // CSRF: a state-changing request without the session CSRF token is rejected by the BFF.
  const csrf = await page.evaluate(async () => {
    const r = await fetch("/api/v1/organizations", { method: "POST", headers: { "content-type": "application/json" }, body: "{}" });
    return r.status;
  });
  assert.equal(csrf, 403);
  console.log("✓ BFF rejects mutation without CSRF token");

  await page.click("nav >> text=Settings");
  await page.fill("#email", BOB.email);
  await page.click("text=Create invitation");
  const link = await page.locator("code").innerText();
  console.log("✓ invitation created");

  // ------------------------------------------------------------------ bob
  const bobCtx = await browser.newContext();
  const bob = await bobCtx.newPage();
  watchCsp(bob);
  await bob.goto(link);
  await login(bob, BOB.user, BOB.password);
  await bob.waitForURL(/\/invite\//);
  await bob.click("text=Accept invitation");
  await bob.waitForURL(`${BASE}/o/${slug}/overview`);
  const visible = await bob.locator("text=Clients you can access").locator("xpath=..").innerText();
  assert.match(visible, /\b0\b/);
  await bob.goto(`${BASE}/o/${slug}/clients`);
  await bob.waitForSelector("text=No clients you can access yet.");
  console.log("✓ bob joined as member and sees no clients without client access");

  // 404 and foreign orgs render a nonce-protected not-found page (no prerendered pages under CSP)
  const notFound = await bob.goto(`${BASE}/o/not-my-org-${slug}/overview`);
  assert.equal(notFound.status(), 404);
  await bob.waitForSelector("text=Not found");

  // planned sections are explicit placeholders
  await bob.goto(`${BASE}/o/${slug}/campaigns`);
  await bob.waitForSelector("text=planned for milestone");
  console.log("✓ unbuilt sections render explicit milestone placeholders");

  // ------------------------------------------------------------- logout
  await page.click("text=Sign out");
  await page.waitForURL((u) => !u.pathname.startsWith("/o/"));
  const after = await alice.cookies(BASE);
  assert.ok(!after.find((c) => c.name === SID), "session cookie cleared");
  const status = await page.request.get(`${BASE}/api/v1/me`).then((r) => r.status());
  assert.equal(status, 401);
  console.log("✓ logout destroys the server session");
  assert.deepEqual(cspViolations, [], `CSP violations: ${cspViolations.join(" | ")}`);
  console.log("✓ nonce-based CSP enforced with zero violations across the journey");
  console.log("\nM0 smoke test passed");
} finally {
  await browser.close();
}
