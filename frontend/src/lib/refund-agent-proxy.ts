/**
 * Server-only proxy logic for forwarding authenticated browser requests to the Refund Agent API.
 *
 * Security guarantees:
 * - Enforces demo session authentication (HttpOnly HMAC-signed cookie) on EVERY endpoint.
 * - Enforces per-client sliding-window rate limits (tighter limit on /chat to curb LLM spend).
 * - Strict method + path allowlist matching the exact 6 endpoints used by the dashboard.
 * - Strict request body size, content-type, schema, and identifier validation before forwarding.
 * - Reads REFUND_AGENT_URL, REFUND_AGENT_SERVICE_TOKEN, DEMO_ACCESS_CODE, and DEMO_SESSION_SECRET
 *   strictly on the server at runtime. Never imported by client components.
 * - Strips browser-supplied Authorization, X-Service-Token, and Cookie headers; attaches only
 *   the server-side X-Service-Token upstream. Never logs tokens, cookies, or request bodies.
 */

import {
  authenticateDemoRequest,
  getClientIp,
  sharedProxyRateLimiter,
  SlidingWindowRateLimiter,
} from "./demo-auth.ts";

const SAFE_SEGMENT_RE = /^[A-Za-z0-9_-]{1,64}$/;
const DEFAULT_PROXY_TIMEOUT_MS = 65_000;
const MAX_BODY_BYTES = 64 * 1024; // 64 KB
const RATE_LIMIT_WINDOW_MS = 60_000;
const DEFAULT_GENERAL_RPM = 30;
const DEFAULT_CHAT_RPM = 10;

const STRIPPED_RESPONSE_HEADERS = new Set([
  "connection",
  "content-encoding",
  "content-length",
  "keep-alive",
  "transfer-encoding",
]);

type BodyValidationResult =
  | { ok: true; serialized: string }
  | { ok: false; status: number; detail: string };

interface RouteRule {
  name: string;
  methods: readonly string[];
  isChat?: boolean;
  match: (segments: string[]) => boolean;
  validateBody?: (parsed: Record<string, unknown>) => BodyValidationResult;
}

function isNonEmptyString(value: unknown, min: number, max: number): value is string {
  return typeof value === "string" && value.trim().length >= min && value.trim().length <= max;
}

function isPositiveFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

const ALLOWLIST: readonly RouteRule[] = [
  // GET /api/customers
  {
    name: "customers_list",
    methods: ["GET"],
    match: (s) => s.length === 1 && s[0] === "customers",
  },
  // GET /api/customers/{customer_id}/orders
  {
    name: "customer_orders",
    methods: ["GET"],
    match: (s) =>
      s.length === 3 && s[0] === "customers" && isSafeSegment(s[1]) && s[2] === "orders",
  },
  // POST /api/orders/{order_id}/check-eligibility
  {
    name: "check_eligibility",
    methods: ["POST"],
    match: (s) =>
      s.length === 3 && s[0] === "orders" && isSafeSegment(s[1]) && s[2] === "check-eligibility",
    validateBody: (obj) => {
      if (typeof obj.customer_id !== "string" || !isSafeSegment(obj.customer_id.trim())) {
        return { ok: false, status: 400, detail: "Invalid or missing customer_id." };
      }
      const clean: Record<string, unknown> = { customer_id: obj.customer_id.trim() };
      if (obj.requested_amount !== undefined && obj.requested_amount !== null) {
        if (!isPositiveFiniteNumber(obj.requested_amount)) {
          return { ok: false, status: 400, detail: "requested_amount must be a positive number." };
        }
        clean.requested_amount = obj.requested_amount;
      }
      return { ok: true, serialized: JSON.stringify(clean) };
    },
  },
  // POST /api/orders/{order_id}/refunds
  {
    name: "create_refund",
    methods: ["POST"],
    match: (s) =>
      s.length === 3 && s[0] === "orders" && isSafeSegment(s[1]) && s[2] === "refunds",
    validateBody: (obj) => {
      if (typeof obj.customer_id !== "string" || !isSafeSegment(obj.customer_id.trim())) {
        return { ok: false, status: 400, detail: "Invalid or missing customer_id." };
      }
      if (!isPositiveFiniteNumber(obj.amount)) {
        return { ok: false, status: 400, detail: "amount must be a positive number." };
      }
      if (!isNonEmptyString(obj.reason, 2, 300)) {
        return { ok: false, status: 400, detail: "reason must be between 2 and 300 characters." };
      }
      if (typeof obj.confirmed !== "boolean") {
        return { ok: false, status: 400, detail: "confirmed must be a boolean." };
      }
      const clean: Record<string, unknown> = {
        customer_id: obj.customer_id.trim(),
        amount: obj.amount,
        reason: obj.reason.trim(),
        confirmed: obj.confirmed,
      };
      if (obj.idempotency_key !== undefined && obj.idempotency_key !== null) {
        if (!isNonEmptyString(obj.idempotency_key, 1, 128)) {
          return { ok: false, status: 400, detail: "Invalid idempotency_key." };
        }
        clean.idempotency_key = obj.idempotency_key.trim();
      }
      return { ok: true, serialized: JSON.stringify(clean) };
    },
  },
  // POST /api/refunds/{refund_id}/simulate-processing
  {
    name: "simulate_processing",
    methods: ["POST"],
    match: (s) =>
      s.length === 3 &&
      s[0] === "refunds" &&
      isSafeSegment(s[1]) &&
      s[2] === "simulate-processing",
    validateBody: (obj) => {
      if (obj.target_status !== "processed" && obj.target_status !== "failed") {
        return {
          ok: false,
          status: 400,
          detail: "target_status must be 'processed' or 'failed'.",
        };
      }
      const clean: Record<string, unknown> = { target_status: obj.target_status };
      if (obj.note !== undefined && obj.note !== null) {
        if (typeof obj.note !== "string" || obj.note.length > 300) {
          return { ok: false, status: 400, detail: "note must be a string up to 300 characters." };
        }
        clean.note = obj.note;
      }
      return { ok: true, serialized: JSON.stringify(clean) };
    },
  },
  // POST /api/chat
  {
    name: "chat",
    methods: ["POST"],
    isChat: true,
    match: (s) => s.length === 1 && s[0] === "chat",
    validateBody: (obj) => {
      if (typeof obj.customer_id !== "string" || !isSafeSegment(obj.customer_id.trim())) {
        return { ok: false, status: 400, detail: "Invalid or missing customer_id." };
      }
      if (!Array.isArray(obj.messages) || obj.messages.length === 0 || obj.messages.length > 40) {
        return { ok: false, status: 400, detail: "messages must contain 1 to 40 items." };
      }
      const cleanMessages: Array<{ role: "user" | "assistant"; content: string }> = [];
      for (const item of obj.messages) {
        if (!item || typeof item !== "object") {
          return { ok: false, status: 400, detail: "Invalid message entry." };
        }
        const msg = item as Record<string, unknown>;
        if (msg.role !== "user" && msg.role !== "assistant") {
          return { ok: false, status: 400, detail: "Message role must be 'user' or 'assistant'." };
        }
        if (!isNonEmptyString(msg.content, 1, 4000)) {
          return {
            ok: false,
            status: 400,
            detail: "Message content must be 1 to 4000 characters.",
          };
        }
        cleanMessages.push({ role: msg.role, content: msg.content.trim() });
      }
      const clean: Record<string, unknown> = {
        customer_id: obj.customer_id.trim(),
        messages: cleanMessages,
      };
      if (obj.confirm_refund !== undefined) {
        if (typeof obj.confirm_refund !== "boolean") {
          return { ok: false, status: 400, detail: "confirm_refund must be a boolean." };
        }
        clean.confirm_refund = obj.confirm_refund;
      }
      if (obj.session_id !== undefined && obj.session_id !== null) {
        if (!isNonEmptyString(obj.session_id, 1, 64)) {
          return { ok: false, status: 400, detail: "Invalid session_id." };
        }
        clean.session_id = obj.session_id.trim();
      }
      return { ok: true, serialized: JSON.stringify(clean) };
    },
  },
];

function isSafeSegment(segment: string): boolean {
  if (!segment || segment === "." || segment === "..") return false;
  if (segment.includes("%") || segment.includes("/") || segment.includes("\\")) return false;
  return SAFE_SEGMENT_RE.test(segment);
}

function jsonError(status: number, detail: string, extraHeaders?: Record<string, string>): Response {
  return new Response(JSON.stringify({ detail }), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
      ...extraHeaders,
    },
  });
}

function parseBaseUrl(raw: string | undefined): URL | null {
  const trimmed = raw?.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
    if (parsed.username || parsed.password) return null;
    return parsed;
  } catch {
    return null;
  }
}

function parsePositiveInt(raw: string | undefined, fallback: number): number {
  if (!raw) return fallback;
  const parsed = Number.parseInt(raw.trim(), 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

export interface RefundAgentProxyOptions {
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  rateLimiter?: SlidingWindowRateLimiter;
  nowMs?: number;
  env?: {
    REFUND_AGENT_URL?: string;
    REFUND_AGENT_SERVICE_TOKEN?: string;
    DEMO_ACCESS_CODE?: string;
    DEMO_SESSION_SECRET?: string;
    REFUND_AGENT_PROXY_RPM?: string;
    REFUND_AGENT_CHAT_RPM?: string;
    NODE_ENV?: string;
  };
}

function containsRawTraversal(pathname: string): boolean {
  const lower = pathname.toLowerCase();
  return (
    lower.includes("..") ||
    lower.includes("%2e") ||
    lower.includes("%2f") ||
    lower.includes("%5c") ||
    lower.includes("\\")
  );
}

export async function handleRefundAgentProxy(
  request: Request,
  pathSegments: string[],
  options: RefundAgentProxyOptions = {}
): Promise<Response> {
  const reqUrl = new URL(request.url);
  if (containsRawTraversal(reqUrl.pathname)) {
    return jsonError(404, "Endpoint not allowed.");
  }

  // Decode segments defensively and reject empty/traversal segments.
  const segments: string[] = [];
  for (const raw of pathSegments) {
    let decoded = raw;
    try {
      decoded = decodeURIComponent(raw);
    } catch {
      return jsonError(404, "Endpoint not allowed.");
    }
    if (!decoded || decoded === "." || decoded === ".." || decoded.includes("/") || decoded.includes("\\")) {
      return jsonError(404, "Endpoint not allowed.");
    }
    segments.push(decoded);
  }

  if (segments.length === 0) {
    return jsonError(404, "Endpoint not allowed.");
  }

  const rule = ALLOWLIST.find((candidate) => candidate.match(segments));
  if (!rule) {
    return jsonError(404, "Endpoint not allowed.");
  }

  const method = request.method.toUpperCase();
  if (!rule.methods.includes(method)) {
    return jsonError(405, "Method not allowed.", {
      Allow: rule.methods.join(", "),
    });
  }

  const env = options.env ?? process.env;
  const nowMs = options.nowMs ?? Date.now();

  // 1. Enforce demo user session authentication on ALL six proxy endpoints (fail closed).
  const authResult = authenticateDemoRequest(request, env, nowMs);
  if (authResult.status === "unconfigured") {
    return jsonError(503, "Demo access authentication is not configured.");
  }
  if (authResult.status === "unauthorized") {
    return jsonError(401, "Authentication required. Unlock the Refund Agent demo first.");
  }

  // 2. Enforce per-client sliding-window rate limits (stricter limit on /chat).
  const limiter = options.rateLimiter ?? sharedProxyRateLimiter;
  const clientIp = getClientIp(request);
  const bucketScope = rule.isChat ? "chat" : "general";
  const rpmLimit = rule.isChat
    ? parsePositiveInt(env.REFUND_AGENT_CHAT_RPM, DEFAULT_CHAT_RPM)
    : parsePositiveInt(env.REFUND_AGENT_PROXY_RPM, DEFAULT_GENERAL_RPM);
  const rateCheck = limiter.check(
    `${bucketScope}:${clientIp}:${authResult.nonce}`,
    rpmLimit,
    RATE_LIMIT_WINDOW_MS,
    nowMs
  );
  if (!rateCheck.allowed) {
    return jsonError(
      429,
      "Too many requests. Please wait before trying again.",
      { "Retry-After": String(rateCheck.retryAfterSeconds) }
    );
  }

  // 3. Validate upstream service configuration and server-to-server token.
  const baseUrl = parseBaseUrl(env.REFUND_AGENT_URL);
  if (!baseUrl) {
    return jsonError(503, "Refund Agent proxy URL is not configured.");
  }

  const serviceToken = env.REFUND_AGENT_SERVICE_TOKEN?.trim();
  if (!serviceToken) {
    return jsonError(503, "Refund Agent service authentication is not configured.");
  }

  // 4. Validate request bodies strictly on POST endpoints before forwarding upstream.
  let body: string | undefined;
  const headers = new Headers();
  headers.set("X-Service-Token", serviceToken);
  headers.set("Accept", request.headers.get("accept") ?? "application/json");

  const sessionId = request.headers.get("x-tomato-session-id");
  if (sessionId && isSafeSegment(sessionId.trim())) {
    headers.set("X-Tomato-Session-Id", sessionId.trim());
  }

  if (method !== "GET" && method !== "HEAD") {
    const contentType = request.headers.get("content-type")?.toLowerCase() ?? "";
    if (!contentType.includes("application/json")) {
      return jsonError(415, "Content-Type must be application/json.");
    }
    const rawBuf = await request.arrayBuffer();
    if (rawBuf.byteLength === 0) {
      return jsonError(400, "Request body is required.");
    }
    if (rawBuf.byteLength > MAX_BODY_BYTES) {
      return jsonError(413, "Request body exceeds maximum allowed size.");
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(new TextDecoder().decode(rawBuf));
    } catch {
      return jsonError(400, "Invalid JSON request body.");
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return jsonError(400, "Request body must be a JSON object.");
    }
    if (rule.validateBody) {
      const checked = rule.validateBody(parsed as Record<string, unknown>);
      if (!checked.ok) {
        return jsonError(checked.status, checked.detail);
      }
      body = checked.serialized;
    } else {
      body = JSON.stringify(parsed);
    }
    headers.set("Content-Type", "application/json");
  }

  // 5. Construct upstream URL strictly within the configured REFUND_AGENT_URL origin.
  const encodedPath = `/api/${segments.map((s) => encodeURIComponent(s)).join("/")}`;
  const upstreamUrl = new URL(encodedPath, baseUrl.origin);
  if (upstreamUrl.origin !== baseUrl.origin) {
    return jsonError(400, "Invalid target path.");
  }
  reqUrl.searchParams.forEach((value, key) => {
    upstreamUrl.searchParams.append(key, value);
  });

  const fetchImpl = options.fetchImpl ?? fetch;
  const timeoutMs = options.timeoutMs ?? DEFAULT_PROXY_TIMEOUT_MS;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  let upstreamResponse: Response;
  try {
    upstreamResponse = await fetchImpl(upstreamUrl.toString(), {
      method,
      headers,
      body,
      cache: "no-store",
      redirect: "manual",
      signal: controller.signal,
    });
  } catch (err) {
    if (err instanceof Error && err.name === "AbortError") {
      return jsonError(504, "Upstream Refund Agent request timed out.");
    }
    return jsonError(502, "Refund Agent service is currently unavailable.");
  } finally {
    clearTimeout(timer);
  }

  const responseHeaders = new Headers();
  upstreamResponse.headers.forEach((value, key) => {
    const lower = key.toLowerCase();
    if (!STRIPPED_RESPONSE_HEADERS.has(lower) && !lower.startsWith("x-service-token")) {
      responseHeaders.set(key, value);
    }
  });
  responseHeaders.set("Cache-Control", "no-store");

  const responseBody = await upstreamResponse.arrayBuffer();
  return new Response(responseBody, {
    status: upstreamResponse.status,
    headers: responseHeaders,
  });
}
