/**
 * Server-only demo access authentication and in-memory sliding-window rate limiting.
 *
 * Security notes:
 * - Uses Node's built-in crypto module (HMAC-SHA256 + timingSafeEqual). Zero external deps.
 * - DEMO_ACCESS_CODE and DEMO_SESSION_SECRET are read strictly on the server at runtime.
 * - Session tokens are delivered in HttpOnly, SameSite=Lax cookies scoped to /api.
 * - In-memory rate limiting protects a single free-tier Next.js instance; multi-replica
 *   production deployments should back rate limiting with a shared store such as Redis.
 */

import { createHash, createHmac, randomBytes, timingSafeEqual } from "node:crypto";

export const DEMO_SESSION_COOKIE_NAME = "tomato_demo_session";
export const DEFAULT_SESSION_TTL_SECONDS = 8 * 60 * 60; // 8 hours

export interface DemoAuthEnv {
  DEMO_ACCESS_CODE?: string;
  DEMO_SESSION_SECRET?: string;
  NODE_ENV?: string;
}

export interface RateLimitResult {
  allowed: boolean;
  retryAfterSeconds: number;
  remaining: number;
}

function sha256(value: string): Buffer {
  return createHash("sha256").update(value, "utf8").digest();
}

export function verifyAccessCode(provided: string, expected: string): boolean {
  if (!provided || !expected) return false;
  return timingSafeEqual(sha256(provided), sha256(expected));
}

function signPayload(payload: string, secret: string): string {
  return createHmac("sha256", secret).update(payload, "utf8").digest("hex");
}

export function createSessionToken(
  secret: string,
  ttlSeconds: number = DEFAULT_SESSION_TTL_SECONDS,
  nowMs: number = Date.now()
): string {
  const expiresAt = Math.floor(nowMs / 1000) + Math.max(60, Math.floor(ttlSeconds));
  const nonce = randomBytes(16).toString("hex");
  const payload = `${expiresAt}.${nonce}`;
  const sig = signPayload(payload, secret);
  return `${payload}.${sig}`;
}

export function verifySessionToken(
  token: string | null | undefined,
  secret: string | undefined,
  nowMs: number = Date.now()
): { valid: boolean; nonce: string | null } {
  if (!token || !secret) return { valid: false, nonce: null };
  const parts = token.split(".");
  if (parts.length !== 3) return { valid: false, nonce: null };
  const [expiresRaw, nonce, sig] = parts;
  if (!/^\d{1,12}$/.test(expiresRaw) || !/^[a-f0-9]{32}$/.test(nonce) || !/^[a-f0-9]{64}$/.test(sig)) {
    return { valid: false, nonce: null };
  }
  const expiresAt = Number(expiresRaw);
  if (!Number.isFinite(expiresAt) || expiresAt <= Math.floor(nowMs / 1000)) {
    return { valid: false, nonce: null };
  }
  const expectedSig = signPayload(`${expiresRaw}.${nonce}`, secret);
  const actualBuf = Buffer.from(sig, "hex");
  const expectedBuf = Buffer.from(expectedSig, "hex");
  if (actualBuf.length !== expectedBuf.length || !timingSafeEqual(actualBuf, expectedBuf)) {
    return { valid: false, nonce: null };
  }
  return { valid: true, nonce };
}

export function readCookieValue(cookieHeader: string | null, name: string): string | null {
  if (!cookieHeader) return null;
  for (const part of cookieHeader.split(";")) {
    const eqIdx = part.indexOf("=");
    if (eqIdx === -1) continue;
    const key = part.slice(0, eqIdx).trim();
    if (key === name) {
      return part.slice(eqIdx + 1).trim();
    }
  }
  return null;
}

export function isSecureRequest(request: Request, nodeEnv?: string): boolean {
  const proto = request.headers.get("x-forwarded-proto")?.split(",")[0]?.trim().toLowerCase();
  if (proto === "https") return true;
  if (proto === "http") return nodeEnv === "production";
  try {
    return new URL(request.url).protocol === "https:" || nodeEnv === "production";
  } catch {
    return nodeEnv === "production";
  }
}

export function buildSessionCookie(
  token: string,
  { secure, maxAgeSeconds = DEFAULT_SESSION_TTL_SECONDS }: { secure: boolean; maxAgeSeconds?: number }
): string {
  const attrs = [
    `${DEMO_SESSION_COOKIE_NAME}=${token}`,
    "Path=/api",
    "HttpOnly",
    "SameSite=Lax",
    `Max-Age=${Math.max(0, Math.floor(maxAgeSeconds))}`,
  ];
  if (secure) attrs.push("Secure");
  return attrs.join("; ");
}

export function buildClearSessionCookie(secure: boolean): string {
  return buildSessionCookie("", { secure, maxAgeSeconds: 0 });
}

export function getClientIp(request: Request): string {
  const forwarded = request.headers.get("x-forwarded-for");
  if (forwarded) {
    const first = forwarded.split(",")[0]?.trim();
    if (first && first.length <= 64) return first;
  }
  const realIp = request.headers.get("x-real-ip")?.trim();
  if (realIp && realIp.length <= 64) return realIp;
  return "unknown";
}

export function checkDemoAuthConfig(env: DemoAuthEnv = process.env): {
  configured: boolean;
  accessCode: string | null;
  sessionSecret: string | null;
} {
  const accessCode = env.DEMO_ACCESS_CODE?.trim() || null;
  const sessionSecret = env.DEMO_SESSION_SECRET?.trim() || null;
  return {
    configured: Boolean(accessCode && sessionSecret),
    accessCode,
    sessionSecret,
  };
}

export function authenticateDemoRequest(
  request: Request,
  env: DemoAuthEnv = process.env,
  nowMs: number = Date.now()
): { status: "ok"; nonce: string } | { status: "unconfigured" } | { status: "unauthorized" } {
  const cfg = checkDemoAuthConfig(env);
  if (!cfg.configured || !cfg.sessionSecret) {
    return { status: "unconfigured" };
  }
  const cookieToken = readCookieValue(request.headers.get("cookie"), DEMO_SESSION_COOKIE_NAME);
  const verified = verifySessionToken(cookieToken, cfg.sessionSecret, nowMs);
  if (!verified.valid || !verified.nonce) {
    return { status: "unauthorized" };
  }
  return { status: "ok", nonce: verified.nonce };
}

export class SlidingWindowRateLimiter {
  private readonly buckets = new Map<string, number[]>();
  private ops = 0;

  check(key: string, limit: number, windowMs: number, nowMs: number = Date.now()): RateLimitResult {
    const safeLimit = Math.max(1, Math.floor(limit));
    const cutoff = nowMs - windowMs;
    const existing = this.buckets.get(key) ?? [];
    const active = existing.filter((ts) => ts > cutoff);

    if (active.length >= safeLimit) {
      const oldest = active[0];
      const retryAfterSeconds = Math.max(1, Math.ceil((oldest + windowMs - nowMs) / 1000));
      this.buckets.set(key, active);
      return { allowed: false, retryAfterSeconds, remaining: 0 };
    }

    active.push(nowMs);
    this.buckets.set(key, active);

    // Periodically prune stale buckets so memory stays bounded.
    this.ops += 1;
    if (this.ops >= 256) {
      this.ops = 0;
      for (const [bKey, timestamps] of this.buckets.entries()) {
        if (timestamps.length === 0 || timestamps[timestamps.length - 1] <= cutoff) {
          this.buckets.delete(bKey);
        }
      }
    }

    return {
      allowed: true,
      retryAfterSeconds: 0,
      remaining: Math.max(0, safeLimit - active.length),
    };
  }

  reset(): void {
    this.buckets.clear();
    this.ops = 0;
  }
}

export const sharedProxyRateLimiter = new SlidingWindowRateLimiter();
export const sharedLoginRateLimiter = new SlidingWindowRateLimiter();
