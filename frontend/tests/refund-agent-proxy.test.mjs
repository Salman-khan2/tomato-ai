import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  buildSessionCookie,
  createSessionToken,
  DEMO_SESSION_COOKIE_NAME,
  SlidingWindowRateLimiter,
  verifyAccessCode,
  verifySessionToken,
} from "../src/lib/demo-auth.ts";
import { handleRefundAgentProxy } from "../src/lib/refund-agent-proxy.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = path.resolve(__dirname, "..");

const TEST_SERVICE_TOKEN = "super-secret-refund-token-value-12345";
const TEST_PASSCODE = "demo-passcode-xyz-2026";
const TEST_SESSION_SECRET = "hmac-signing-secret-for-unit-tests-only-abcdef";

const TEST_ENV = {
  REFUND_AGENT_URL: "https://refund-agent.example.onrender.com",
  REFUND_AGENT_SERVICE_TOKEN: TEST_SERVICE_TOKEN,
  DEMO_ACCESS_CODE: TEST_PASSCODE,
  DEMO_SESSION_SECRET: TEST_SESSION_SECRET,
};

function makeAuthCookie(nowMs = Date.now(), ttlSeconds = 3600) {
  const token = createSessionToken(TEST_SESSION_SECRET, ttlSeconds, nowMs);
  return `${DEMO_SESSION_COOKIE_NAME}=${token}`;
}

function makeRequest(urlPath, { method = "GET", headers = {}, body, cookie = makeAuthCookie() } = {}) {
  const finalHeaders = { ...headers };
  if (cookie !== null) {
    finalHeaders.Cookie = cookie;
  }
  return new Request(`https://frontend.example.onrender.com${urlPath}`, {
    method,
    headers: finalHeaders,
    body,
  });
}

function freshLimiter() {
  return new SlidingWindowRateLimiter();
}

test("0a. demo auth rejects unauthenticated, tampered, and expired requests on ALL 6 endpoints", async () => {
  const endpoints = [
    ["GET", "/api/refund-agent/customers", ["customers"], undefined],
    ["GET", "/api/refund-agent/customers/CUST-1/orders", ["customers", "CUST-1", "orders"], undefined],
    [
      "POST",
      "/api/refund-agent/orders/ORD-1001/check-eligibility",
      ["orders", "ORD-1001", "check-eligibility"],
      JSON.stringify({ customer_id: "CUST-1" }),
    ],
    [
      "POST",
      "/api/refund-agent/orders/ORD-1001/refunds",
      ["orders", "ORD-1001", "refunds"],
      JSON.stringify({ customer_id: "CUST-1", amount: 50, reason: "damaged item", confirmed: true }),
    ],
    [
      "POST",
      "/api/refund-agent/refunds/REF-1/simulate-processing",
      ["refunds", "REF-1", "simulate-processing"],
      JSON.stringify({ target_status: "processed" }),
    ],
    [
      "POST",
      "/api/refund-agent/chat",
      ["chat"],
      JSON.stringify({ customer_id: "CUST-1", messages: [{ role: "user", content: "hi" }] }),
    ],
  ];

  let called = false;
  const mockFetch = async () => {
    called = true;
    throw new Error("should never call upstream when unauthenticated");
  };

  const expiredNow = Date.now() - 10_000_000;
  const expiredCookie = `${DEMO_SESSION_COOKIE_NAME}=${createSessionToken(TEST_SESSION_SECRET, 60, expiredNow)}`;
  const tamperedCookie = `${DEMO_SESSION_COOKIE_NAME}=${createSessionToken("wrong-secret-value-1234567890", 3600)}`;

  for (const [method, urlPath, segments, body] of endpoints) {
    for (const cookie of [null, "", expiredCookie, tamperedCookie]) {
      const resp = await handleRefundAgentProxy(
        makeRequest(urlPath, {
          method,
          headers: body ? { "Content-Type": "application/json" } : {},
          body,
          cookie,
        }),
        segments,
        { fetchImpl: mockFetch, env: TEST_ENV, rateLimiter: freshLimiter() }
      );
      assert.equal(resp.status, 401, `expected 401 for ${method} ${urlPath}`);
    }
  }
  assert.equal(called, false);
});

test("0b. fails closed with 503 when DEMO_ACCESS_CODE or DEMO_SESSION_SECRET is missing", async () => {
  const resp = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/customers"),
    ["customers"],
    {
      fetchImpl: async () => {
        throw new Error("should not call upstream");
      },
      env: { ...TEST_ENV, DEMO_ACCESS_CODE: "" },
      rateLimiter: freshLimiter(),
    }
  );
  assert.equal(resp.status, 503);
});

test("0c. demo auth helper verifies passcodes and builds HttpOnly session cookies", () => {
  assert.equal(verifyAccessCode(TEST_PASSCODE, TEST_PASSCODE), true);
  assert.equal(verifyAccessCode("wrong-code", TEST_PASSCODE), false);
  assert.equal(verifyAccessCode("", TEST_PASSCODE), false);

  const token = createSessionToken(TEST_SESSION_SECRET, 300, 1_000_000);
  assert.equal(verifySessionToken(token, TEST_SESSION_SECRET, 1_100_000).valid, true);
  assert.equal(verifySessionToken(token, TEST_SESSION_SECRET, 1_400_000).valid, false);

  const cookie = buildSessionCookie(token, { secure: true });
  assert.equal(cookie.includes("HttpOnly"), true);
  assert.equal(cookie.includes("SameSite=Lax"), true);
  assert.equal(cookie.includes("Secure"), true);
  assert.equal(cookie.includes("Path=/api"), true);
});

test("0d. enforces per-client sliding-window rate limits with Retry-After (stricter on /chat)", async () => {
  const limiter = freshLimiter();
  const cookie = makeAuthCookie();
  const env = { ...TEST_ENV, REFUND_AGENT_PROXY_RPM: "2", REFUND_AGENT_CHAT_RPM: "1" };
  const mockFetch = async () =>
    new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });

  // General endpoint allows 2 requests, rejects 3rd with 429.
  for (let i = 0; i < 2; i += 1) {
    const r = await handleRefundAgentProxy(
      makeRequest("/api/refund-agent/customers", { cookie, headers: { "X-Forwarded-For": "203.0.113.10" } }),
      ["customers"],
      { fetchImpl: mockFetch, env, rateLimiter: limiter, nowMs: 1_000_000 + i }
    );
    assert.equal(r.status, 200);
  }
  const blockedGeneral = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/customers", { cookie, headers: { "X-Forwarded-For": "203.0.113.10" } }),
    ["customers"],
    { fetchImpl: mockFetch, env, rateLimiter: limiter, nowMs: 1_005_000 }
  );
  assert.equal(blockedGeneral.status, 429);
  assert.equal(Number(blockedGeneral.headers.get("retry-after")) >= 1, true);

  // /chat allows 1 request, rejects 2nd with 429.
  const chatBody = JSON.stringify({
    customer_id: "CUST-1",
    messages: [{ role: "user", content: "Check order" }],
  });
  const okChat = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/chat", {
      method: "POST",
      cookie,
      headers: { "Content-Type": "application/json", "X-Forwarded-For": "203.0.113.10" },
      body: chatBody,
    }),
    ["chat"],
    { fetchImpl: mockFetch, env, rateLimiter: limiter, nowMs: 1_000_000 }
  );
  assert.equal(okChat.status, 200);

  const blockedChat = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/chat", {
      method: "POST",
      cookie,
      headers: { "Content-Type": "application/json", "X-Forwarded-For": "203.0.113.10" },
      body: chatBody,
    }),
    ["chat"],
    { fetchImpl: mockFetch, env, rateLimiter: limiter, nowMs: 1_001_000 }
  );
  assert.equal(blockedChat.status, 429);
  assert.equal(Number(blockedChat.headers.get("retry-after")) >= 1, true);
});

test("0e. validates request content-type, payload schemas, and identifiers before forwarding", async () => {
  const mockFetch = async () => {
    throw new Error("should not call upstream on invalid body");
  };

  // Non-JSON content type -> 415
  const nonJson = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/chat", {
      method: "POST",
      headers: { "Content-Type": "text/plain" },
      body: "hello",
    }),
    ["chat"],
    { fetchImpl: mockFetch, env: TEST_ENV, rateLimiter: freshLimiter() }
  );
  assert.equal(nonJson.status, 415);

  // Invalid refund body (negative amount) -> 400
  const badRefund = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/orders/ORD-1001/refunds", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        customer_id: "CUST-1",
        amount: -10,
        reason: "bad amount",
        confirmed: true,
      }),
    }),
    ["orders", "ORD-1001", "refunds"],
    { fetchImpl: mockFetch, env: TEST_ENV, rateLimiter: freshLimiter() }
  );
  assert.equal(badRefund.status, 400);

  // Invalid target_status -> 400
  const badSim = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/refunds/REF-1/simulate-processing", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_status: "hacked" }),
    }),
    ["refunds", "REF-1", "simulate-processing"],
    { fetchImpl: mockFetch, env: TEST_ENV, rateLimiter: freshLimiter() }
  );
  assert.equal(badSim.status, 400);

  // Oversized body -> 413
  const huge = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ padding: "a".repeat(70_000) }),
    }),
    ["chat"],
    { fetchImpl: mockFetch, env: TEST_ENV, rateLimiter: freshLimiter() }
  );
  assert.equal(huge.status, 413);
});

test("1. forwards authenticated GET and strips browser auth/cookie headers", async () => {
  let seenUrl = "";
  let seenHeaders = null;
  const mockFetch = async (url, init) => {
    seenUrl = url;
    seenHeaders = new Headers(init.headers);
    return new Response(JSON.stringify([{ customer_id: "CUST-1" }]), {
      status: 200,
      headers: { "Content-Type": "application/json", "X-Service-Token": "should-not-leak" },
    });
  };

  const resp = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/customers", {
      headers: {
        Authorization: "Bearer browser-spoofed",
        "X-Service-Token": "browser-spoofed",
      },
    }),
    ["customers"],
    { fetchImpl: mockFetch, env: TEST_ENV, rateLimiter: freshLimiter() }
  );

  assert.equal(resp.status, 200);
  assert.equal(seenUrl, "https://refund-agent.example.onrender.com/api/customers");
  assert.equal(seenHeaders.get("x-service-token"), TEST_SERVICE_TOKEN);
  assert.equal(seenHeaders.get("authorization"), null);
  assert.equal(seenHeaders.get("cookie"), null);
  assert.equal(resp.headers.get("x-service-token"), null);
  assert.equal(resp.headers.get("cache-control"), "no-store");
  assert.deepEqual(await resp.json(), [{ customer_id: "CUST-1" }]);
});

test("2. forwards validated POST JSON body accurately", async () => {
  let captured = null;
  const mockFetch = async (url, init) => {
    captured = { url, method: init.method, body: init.body, ct: new Headers(init.headers).get("content-type") };
    return new Response(JSON.stringify({ eligible: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  const resp = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/orders/ORD-1001/check-eligibility", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ customer_id: "CUST-1", requested_amount: 100, extra_field: "dropped" }),
    }),
    ["orders", "ORD-1001", "check-eligibility"],
    { fetchImpl: mockFetch, env: TEST_ENV, rateLimiter: freshLimiter() }
  );

  assert.equal(resp.status, 200);
  assert.equal(
    captured.url,
    "https://refund-agent.example.onrender.com/api/orders/ORD-1001/check-eligibility"
  );
  assert.equal(captured.method, "POST");
  assert.equal(captured.ct, "application/json");
  assert.deepEqual(JSON.parse(captured.body), { customer_id: "CUST-1", requested_amount: 100 });
});

test("3. forwards query parameters faithfully", async () => {
  let seenUrl = "";
  const mockFetch = async (url) => {
    seenUrl = url;
    return new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } });
  };

  const resp = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/customers/CUST-1/orders?status=delivered&limit=10"),
    ["customers", "CUST-1", "orders"],
    { fetchImpl: mockFetch, env: TEST_ENV, rateLimiter: freshLimiter() }
  );

  assert.equal(resp.status, 200);
  assert.equal(
    seenUrl,
    "https://refund-agent.example.onrender.com/api/customers/CUST-1/orders?status=delivered&limit=10"
  );
});

test("4. returns 503 when REFUND_AGENT_SERVICE_TOKEN is missing", async () => {
  let called = false;
  const resp = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/customers"),
    ["customers"],
    {
      fetchImpl: async () => {
        called = true;
        throw new Error("should not call upstream");
      },
      env: { ...TEST_ENV, REFUND_AGENT_SERVICE_TOKEN: "" },
      rateLimiter: freshLimiter(),
    }
  );
  assert.equal(resp.status, 503);
  assert.equal(called, false);
});

test("5. rejects unknown and traversal paths with 404 without calling upstream", async () => {
  let called = false;
  const mockFetch = async () => {
    called = true;
    throw new Error("should not call upstream");
  };

  const cases = [
    ["/api/refund-agent/diagnostics", ["diagnostics"]],
    ["/api/refund-agent/admin/secrets", ["admin", "secrets"]],
    ["/api/refund-agent/customers/..%2fadmin/orders", ["customers", "../admin", "orders"]],
    ["/api/refund-agent/customers/../orders", ["customers", "..", "orders"]],
    ["/api/refund-agent/customers/bad$id/orders", ["customers", "bad$id", "orders"]],
    ["/api/refund-agent/", []],
  ];
  for (const [urlPath, segments] of cases) {
    const resp = await handleRefundAgentProxy(makeRequest(urlPath), segments, {
      fetchImpl: mockFetch,
      env: TEST_ENV,
      rateLimiter: freshLimiter(),
    });
    assert.equal(resp.status, 404, `expected 404 for ${urlPath}`);
  }
  assert.equal(called, false);
});

test("6. rejects unsupported HTTP methods with 405 and Allow header", async () => {
  const cases = [
    ["DELETE", "/api/refund-agent/customers", ["customers"], "GET"],
    ["POST", "/api/refund-agent/customers", ["customers"], "GET"],
    ["GET", "/api/refund-agent/chat", ["chat"], "POST"],
    ["PUT", "/api/refund-agent/orders/ORD-1001/refunds", ["orders", "ORD-1001", "refunds"], "POST"],
    ["PATCH", "/api/refund-agent/orders/ORD-1001/refunds", ["orders", "ORD-1001", "refunds"], "POST"],
  ];
  for (const [method, urlPath, segments, allow] of cases) {
    const resp = await handleRefundAgentProxy(makeRequest(urlPath, { method }), segments, {
      fetchImpl: async () => {
        throw new Error("should not call upstream");
      },
      env: TEST_ENV,
      rateLimiter: freshLimiter(),
    });
    assert.equal(resp.status, 405, `expected 405 for ${method} ${urlPath}`);
    assert.equal(resp.headers.get("allow"), allow);
  }
});

test("7-9. preserves upstream 401, 403, and 500 responses without leaking secrets", async () => {
  for (const code of [401, 403, 500]) {
    const resp = await handleRefundAgentProxy(
      makeRequest("/api/refund-agent/customers"),
      ["customers"],
      {
        fetchImpl: async () =>
          new Response(JSON.stringify({ detail: `upstream error ${code}` }), {
            status: code,
            headers: { "Content-Type": "application/json" },
          }),
        env: TEST_ENV,
        rateLimiter: freshLimiter(),
      }
    );
    assert.equal(resp.status, code);
    const text = await resp.text();
    assert.equal(text.includes(TEST_SERVICE_TOKEN), false);
    assert.equal(text.includes(TEST_PASSCODE), false);
    assert.deepEqual(JSON.parse(text), { detail: `upstream error ${code}` });
  }
});

test("10. returns 504 on upstream timeout", async () => {
  const mockFetch = async (_url, init) =>
    new Promise((_resolve, reject) => {
      init.signal.addEventListener("abort", () => {
        const err = new Error("Aborted");
        err.name = "AbortError";
        reject(err);
      });
    });

  const resp = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ customer_id: "CUST-1", messages: [{ role: "user", content: "hi" }] }),
    }),
    ["chat"],
    { fetchImpl: mockFetch, env: TEST_ENV, timeoutMs: 20, rateLimiter: freshLimiter() }
  );
  assert.equal(resp.status, 504);
});

test("11. returns 502 when Refund Agent is unreachable", async () => {
  const resp = await handleRefundAgentProxy(
    makeRequest("/api/refund-agent/customers"),
    ["customers"],
    {
      fetchImpl: async () => {
        throw new TypeError("fetch failed");
      },
      env: TEST_ENV,
      rateLimiter: freshLimiter(),
    }
  );
  assert.equal(resp.status, 502);
  const body = await resp.json();
  assert.equal(JSON.stringify(body).includes(TEST_SERVICE_TOKEN), false);
});

test("12. client-side files never reference server-only auth secrets or direct Refund Agent URL", () => {
  const apiSrc = fs.readFileSync(path.join(FRONTEND_ROOT, "src/lib/api.ts"), "utf8");
  const pageSrc = fs.readFileSync(path.join(FRONTEND_ROOT, "src/app/refund-agent/page.tsx"), "utf8");
  for (const src of [apiSrc, pageSrc]) {
    assert.equal(src.includes("REFUND_AGENT_SERVICE_TOKEN"), false);
    assert.equal(src.includes("DEMO_ACCESS_CODE"), false);
    assert.equal(src.includes("DEMO_SESSION_SECRET"), false);
    assert.equal(src.includes("NEXT_PUBLIC_REFUND_AGENT_URL"), false);
    assert.equal(src.includes("localhost:8002"), false);
    assert.equal(src.includes("X-Service-Token"), false);
  }
  assert.equal(apiSrc.includes('"/api/refund-agent"'), true);
});
