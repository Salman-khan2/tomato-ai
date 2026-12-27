import { handleRefundAgentProxy } from "@/lib/refund-agent-proxy";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

type RouteContext = {
  params: Promise<{ path?: string[] }>;
};

async function dispatch(request: Request, context: RouteContext): Promise<Response> {
  const resolved = await context.params;
  return handleRefundAgentProxy(request, resolved.path ?? []);
}

export async function GET(request: Request, context: RouteContext): Promise<Response> {
  return dispatch(request, context);
}

export async function POST(request: Request, context: RouteContext): Promise<Response> {
  return dispatch(request, context);
}

export async function PUT(request: Request, context: RouteContext): Promise<Response> {
  return dispatch(request, context);
}

export async function PATCH(request: Request, context: RouteContext): Promise<Response> {
  return dispatch(request, context);
}

export async function DELETE(request: Request, context: RouteContext): Promise<Response> {
  return dispatch(request, context);
}
