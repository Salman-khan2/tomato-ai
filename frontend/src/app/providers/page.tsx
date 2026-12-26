"use client";

import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Cpu, RefreshCw, XCircle } from "lucide-react";
import {
  getGatewayHealth,
  getGatewayRoutingStatus,
  type CircuitBreakerStatus,
  type ProviderStatusItem,
} from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

const PROVIDER_META: Record<
  string,
  { displayName: string; description: string; notes: string[] }
> = {
  openai: {
    displayName: "OpenAI",
    description: "Official AsyncOpenAI SDK adapter for Chat Completions.",
    notes: [
      "Supports non-streaming completions, SSE streaming, and tool_calls payloads.",
      "Credentials are read exclusively from OPENAI_API_KEY on the gateway server.",
    ],
  },
  gemini: {
    displayName: "Google Gemini",
    description: "Google Gemini via its OpenAI-compatible API endpoint.",
    notes: [
      "Uses GEMINI_BASE_URL (default: generativelanguage.googleapis.com/v1beta/openai/).",
      "Normalizes missing tool_call index fields in streamed chunks to match OpenAI format.",
      "Streaming usage metadata may vary by Gemini model version.",
    ],
  },
};

export default function ProvidersPage() {
  const [providers, setProviders] = useState<Record<string, ProviderStatusItem> | null>(null);
  const [breakers, setBreakers] = useState<Record<string, CircuitBreakerStatus> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [healthRes, routingRes] = await Promise.allSettled([
        getGatewayHealth(),
        getGatewayRoutingStatus(),
      ]);
      if (healthRes.status === "fulfilled") {
        setProviders(healthRes.value.providers ?? null);
      } else {
        setProviders(null);
        setError("Could not reach gateway health endpoint.");
      }
      if (routingRes.status === "fulfilled") {
        const mapped: Record<string, CircuitBreakerStatus> = {};
        for (const [key, item] of Object.entries(routingRes.value.providers)) {
          mapped[key] = item.circuit_breaker;
        }
        setBreakers(mapped);
      } else {
        setBreakers(null);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Providers</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Server-side LLM adapter configuration status. Provider secrets are never sent to the
            browser.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading}>
          <RefreshCw className={`mr-2 h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </Button>
      </div>

      {error ? (
        <Card className="border-amber-200 bg-amber-50/70">
          <CardContent className="py-3 text-sm text-amber-900">{error}</CardContent>
        </Card>
      ) : null}

      <div className="grid gap-4 md:grid-cols-2">
        {Object.entries(PROVIDER_META).map(([key, meta]) => {
          const status = providers?.[key];
          return (
            <Card key={key}>
              <CardHeader>
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-2.5">
                    <div className="flex h-9 w-9 items-center justify-center rounded-md bg-muted">
                      <Cpu className="h-4 w-4 text-muted-foreground" />
                    </div>
                    <div>
                      <CardTitle>{meta.displayName}</CardTitle>
                      <CardDescription>{meta.description}</CardDescription>
                    </div>
                  </div>
                  {status ? (
                    <Badge variant={status.configured ? "success" : "warning"} className="gap-1">
                      {status.configured ? (
                        <>
                          <CheckCircle2 className="h-3 w-3" /> Configured
                        </>
                      ) : (
                        <>
                          <XCircle className="h-3 w-3" /> Missing key
                        </>
                      )}
                    </Badge>
                  ) : (
                    <Badge variant="outline">{loading ? "Checking…" : "Unknown"}</Badge>
                  )}
                </div>
              </CardHeader>
              <CardContent className="space-y-3 text-sm">
                <div className="flex items-center justify-between rounded-md bg-muted/60 px-3 py-2">
                  <span className="text-xs text-muted-foreground">Default Model</span>
                  <code className="font-mono text-xs font-medium">
                    {status?.default_model ?? "—"}
                  </code>
                </div>
                {breakers?.[key] ? (
                  <div className="flex items-center justify-between rounded-md bg-muted/60 px-3 py-2">
                    <span className="text-xs text-muted-foreground">Circuit Breaker</span>
                    <Badge
                      variant={
                        breakers[key].state === "closed"
                          ? "success"
                          : breakers[key].state === "half_open"
                          ? "warning"
                          : "destructive"
                      }
                    >
                      {breakers[key].state}
                    </Badge>
                  </div>
                ) : null}
                <ul className="list-inside list-disc space-y-1 text-xs text-muted-foreground">
                  {meta.notes.map((note) => (
                    <li key={note}>{note}</li>
                  ))}
                </ul>
              </CardContent>
            </Card>
          );
        })}
      </div>
    </div>
  );
}
