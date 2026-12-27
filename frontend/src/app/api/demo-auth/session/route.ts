import { authenticateDemoRequest, checkDemoAuthConfig } from "@/lib/demo-auth";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

export async function GET(request: Request): Promise<Response> {
  const cfg = checkDemoAuthConfig(process.env);
  if (!cfg.configured) {
    return new Response(JSON.stringify({ authenticated: false, configured: false }), {
      status: 200,
      headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
    });
  }
  const auth = authenticateDemoRequest(request, process.env);
  return new Response(
    JSON.stringify({ authenticated: auth.status === "ok", configured: true }),
    {
      status: 200,
      headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
    }
  );
}
