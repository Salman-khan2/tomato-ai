import {
  buildSessionCookie,
  checkDemoAuthConfig,
  createSessionToken,
  getClientIp,
  isSecureRequest,
  sharedLoginRateLimiter,
  verifyAccessCode,
} from "@/lib/demo-auth";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const LOGIN_MAX_ATTEMPTS = 10;
const LOGIN_WINDOW_MS = 15 * 60 * 1000;

function json(status: number, body: Record<string, unknown>, headers?: Record<string, string>) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
      ...headers,
    },
  });
}

export async function POST(request: Request): Promise<Response> {
  const cfg = checkDemoAuthConfig(process.env);
  if (!cfg.configured || !cfg.accessCode || !cfg.sessionSecret) {
    return json(503, { detail: "Demo access authentication is not configured." });
  }

  const clientIp = getClientIp(request);
  const rl = sharedLoginRateLimiter.check(`login:${clientIp}`, LOGIN_MAX_ATTEMPTS, LOGIN_WINDOW_MS);
  if (!rl.allowed) {
    return json(
      429,
      { detail: "Too many sign-in attempts. Please try again later." },
      { "Retry-After": String(rl.retryAfterSeconds) }
    );
  }

  const ct = request.headers.get("content-type")?.toLowerCase() ?? "";
  if (!ct.includes("application/json")) {
    return json(415, { detail: "Content-Type must be application/json." });
  }

  let parsed: unknown;
  try {
    const raw = await request.text();
    if (raw.length > 4096) {
      return json(413, { detail: "Request body too large." });
    }
    parsed = JSON.parse(raw);
  } catch {
    return json(400, { detail: "Invalid JSON request body." });
  }

  if (
    !parsed ||
    typeof parsed !== "object" ||
    typeof (parsed as Record<string, unknown>).passcode !== "string"
  ) {
    return json(400, { detail: "passcode is required." });
  }

  const passcode = (parsed as { passcode: string }).passcode.trim();
  if (!passcode || passcode.length > 256 || !verifyAccessCode(passcode, cfg.accessCode)) {
    return json(401, { detail: "Invalid demo access code." });
  }

  const token = createSessionToken(cfg.sessionSecret);
  const cookie = buildSessionCookie(token, {
    secure: isSecureRequest(request, process.env.NODE_ENV),
  });
  return json(200, { authenticated: true }, { "Set-Cookie": cookie });
}
