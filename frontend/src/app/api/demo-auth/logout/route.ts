import { buildClearSessionCookie, isSecureRequest } from "@/lib/demo-auth";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

export async function POST(request: Request): Promise<Response> {
  const cookie = buildClearSessionCookie(isSecureRequest(request, process.env.NODE_ENV));
  return new Response(JSON.stringify({ authenticated: false }), {
    status: 200,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
      "Set-Cookie": cookie,
    },
  });
}
