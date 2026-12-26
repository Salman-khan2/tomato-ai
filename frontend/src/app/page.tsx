"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  Activity,
  BarChart3,
  CheckCircle2,
  Cpu,
  RefreshCw,
  Users,
  XCircle,
} from "lucide-react";
import {
  getGatewayHealth,
  getGatewayReadiness,
  listTeams,
  type HealthResponse,
  type ReadinessResponse,
  type Team,
} from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";

export default function OverviewPage() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [readiness, setReadiness] = useState<ReadinessResponse | null>(null);
  const [teams, setTeams] = useState<Team[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [errors, setErrors] = useState<string[]>([]);

  const loadStatus = useCallback(async () => {
    setLoading(true);
    const nextErrors: string[] = [];

    const [healthRes, readyRes, teamsRes] = await Promise.allSettled([
      getGatewayHealth(),
      getGatewayReadiness(),
      listTeams(),
    ]);

    if (healthRes.status === "fulfilled") {
      setHealth(healthRes.value);
    } else {
      setHealth(null);
      nextErrors.push("Gateway health endpoint is unreachable.");
    }

    if (readyRes.status === "fulfilled") {
      setReadiness(readyRes.value);
    } else {
      setReadiness(null);
    }

    if (teamsRes.status === "fulfilled") {
      setTeams(teamsRes.value);
    } else {
      setTeams(null);
      nextErrors.push("Control-plane teams API is unreachable.");
    }

    setErrors(nextErrors);
    setLoading(false);
  }, []);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  const configuredProviders = health?.providers
    ? Object.values(health.providers).filter((p) => p.configured).length
    : null;
  const totalProviders = health?.providers ? Object.keys(health.providers).length : null;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Overview</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Live infrastructure status and registered teams for Tomato AI Gateway.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void loadStatus()} disabled={loading}>
          <RefreshCw className={`mr-2 h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </Button>
      </div>

      {errors.length > 0 ? (
        <Card className="border-amber-200 bg-amber-50/70">
          <CardContent className="flex flex-col gap-1 py-4 text-sm text-amber-900">
            <p className="font-medium">Some backend services could not be reached</p>
            <ul className="list-inside list-disc text-xs text-amber-800">
              {errors.map((err) => (
                <li key={err}>{err}</li>
              ))}
            </ul>
          </CardContent>
        </Card>
      ) : null}

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription className="flex items-center justify-between">
              Gateway Status
              <Activity className="h-4 w-4 text-muted-foreground" />
            </CardDescription>
            <CardTitle className="text-xl">
              {health ? (
                <Badge variant="success" className="gap-1">
                  <CheckCircle2 className="h-3 w-3" /> Healthy
                </Badge>
              ) : (
                <Badge variant={loading ? "outline" : "destructive"} className="gap-1">
                  {loading ? "Checking…" : (
                    <>
                      <XCircle className="h-3 w-3" /> Unreachable
                    </>
                  )}
                </Badge>
              )}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-xs text-muted-foreground">
              {health ? `${health.service} v${health.version}` : "GET /health"}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Database &amp; Redis</CardDescription>
            <CardTitle className="text-xl">
              {readiness ? (
                <Badge variant={readiness.status === "ready" ? "success" : "destructive"}>
                  {readiness.status === "ready" ? "Ready" : "Degraded"}
                </Badge>
              ) : (
                <Badge variant="outline">{loading ? "Checking…" : "Unavailable"}</Badge>
              )}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-xs text-muted-foreground">
              {readiness
                ? `DB: ${readiness.checks.database.status} · Redis: ${readiness.checks.redis.status}`
                : "GET /health/ready"}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardDescription className="flex items-center justify-between">
              Registered Teams
              <Users className="h-4 w-4 text-muted-foreground" />
            </CardDescription>
            <CardTitle className="text-2xl">
              {teams !== null ? teams.length : "—"}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <Link href="/teams" className="text-xs font-medium text-primary hover:underline">
              Manage teams &amp; API keys
            </Link>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardDescription className="flex items-center justify-between">
              Configured Providers
              <Cpu className="h-4 w-4 text-muted-foreground" />
            </CardDescription>
            <CardTitle className="text-2xl">
              {configuredProviders !== null && totalProviders !== null
                ? `${configuredProviders} / ${totalProviders}`
                : "—"}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <Link href="/providers" className="text-xs font-medium text-primary hover:underline">
              View provider status
            </Link>
          </CardContent>
        </Card>
      </div>

      <div className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold tracking-tight">Usage &amp; Telemetry</h2>
          <Badge variant="outline">Coming in future milestones</Badge>
        </div>
        <EmptyState
          icon={BarChart3}
          title="No usage data recorded yet"
          description="Request logging, token accounting, latency percentiles, and cost dashboards are not part of Milestone 1. Real metrics will appear here once telemetry pipelines are implemented."
        />
      </div>
    </div>
  );
}
