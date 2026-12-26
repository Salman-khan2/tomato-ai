"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Activity, RefreshCw, Search, X } from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  getGatewayRoutingStatus,
  getObservabilityProviders,
  getObservabilitySummary,
  getObservabilityTraffic,
  getQueueHealth,
  getTraceDetail,
  listTeams,
  listTraces,
  type ObservabilitySummary,
  type ProviderAnalyticsItem,
  type QueueHealthResponse,
  type RoutingStatusResponse,
  type Team,
  type TimeBucketPoint,
  type TraceDetail,
  type TraceListItem,
} from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const RANGE_OPTIONS = [
  { label: "Last 1h", hours: 1 },
  { label: "Last 24h", hours: 24 },
  { label: "Last 7d", hours: 168 },
  { label: "Last 30d", hours: 720 },
];

function statusVariant(
  status: string
): "success" | "secondary" | "outline" | "destructive" | "warning" {
  if (status === "success") return "success";
  if (status === "rate_limited" || status === "budget_exceeded" || status === "guardrail_blocked") {
    return "warning";
  }
  if (status === "provider_error" || status === "stream_interrupted") return "destructive";
  return "secondary";
}

function fmtPct(v: number | null | undefined): string {
  return v === null || v === undefined ? "—" : `${v.toFixed(2)}%`;
}

function fmtMs(v: number | null | undefined): string {
  return v === null || v === undefined ? "—" : `${v.toFixed(1)} ms`;
}

export default function ObservabilityPage() {
  const [teams, setTeams] = useState<Team[]>([]);
  const [selectedTeamId, setSelectedTeamId] = useState("");
  const [rangeHours, setRangeHours] = useState(24);
  const [providerFilter, setProviderFilter] = useState("");
  const [modelFilter, setModelFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [requestSearch, setRequestSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const pageSize = 25;

  const [summary, setSummary] = useState<ObservabilitySummary | null>(null);
  const [series, setSeries] = useState<TimeBucketPoint[]>([]);
  const [providers, setProviders] = useState<ProviderAnalyticsItem[]>([]);
  const [traces, setTraces] = useState<TraceListItem[]>([]);
  const [traceTotal, setTraceTotal] = useState(0);
  const [selectedTrace, setSelectedTrace] = useState<TraceDetail | null>(null);
  const [routingStatus, setRoutingStatus] = useState<RoutingStatusResponse | null>(null);
  const [queueHealth, setQueueHealth] = useState<QueueHealthResponse | null>(null);

  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadTeams = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await listTeams();
      setTeams(data);
      if (data.length > 0) setSelectedTeamId((prev) => prev || data[0].id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load teams.");
    } finally {
      setLoading(false);
    }
  }, []);

  const loadData = useCallback(async () => {
    if (!selectedTeamId) return;
    setRefreshing(true);
    setError(null);
    const end = new Date();
    const start = new Date(end.getTime() - rangeHours * 3600 * 1000);
    const rangeParams = {
      start: start.toISOString(),
      end: end.toISOString(),
      provider: providerFilter || undefined,
      model: modelFilter.trim() || undefined,
    };

    try {
      const [sumRes, trafficRes, provRes, traceRes, queueRes] = await Promise.all([
        getObservabilitySummary(selectedTeamId, rangeParams),
        getObservabilityTraffic(selectedTeamId, rangeParams),
        getObservabilityProviders(selectedTeamId, {
          start: rangeParams.start,
          end: rangeParams.end,
        }),
        listTraces(selectedTeamId, {
          ...rangeParams,
          status: statusFilter || undefined,
          request_id: requestSearch.trim() || undefined,
          limit: pageSize,
          offset,
        }),
        getQueueHealth().catch(() => null),
      ]);
      setSummary(sumRes);
      setSeries(trafficRes);
      setProviders(provRes);
      setTraces(traceRes.items);
      setTraceTotal(traceRes.total);
      setQueueHealth(queueRes);
      const routing = await getGatewayRoutingStatus().catch(() => null);
      setRoutingStatus(routing);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load observability metrics.");
    } finally {
      setRefreshing(false);
    }
  }, [selectedTeamId, rangeHours, providerFilter, modelFilter, statusFilter, requestSearch, offset]);

  useEffect(() => {
    void loadTeams();
  }, [loadTeams]);

  useEffect(() => {
    if (selectedTeamId) {
      void loadData();
    }
  }, [selectedTeamId, loadData]);

  const handleOpenTrace = async (reqId: string) => {
    if (!selectedTeamId) return;
    try {
      setSelectedTrace(await getTraceDetail(selectedTeamId, reqId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load trace detail.");
    }
  };

  const chartSeries = useMemo(
    () =>
      series.map((pt) => ({
        label: pt.bucket.slice(11, 16),
        requests: pt.total_requests,
        errorRate: pt.error_rate_percent ?? 0,
        avgLatency: pt.avg_latency_ms ?? 0,
        p95Latency: pt.p95_latency_ms ?? 0,
        spend: pt.spend_inr !== null ? Number(pt.spend_inr) : 0,
        hits: pt.cache_hits,
        misses: pt.cache_misses,
      })),
    [series]
  );

  const teamNameById = useMemo(() => {
    const m = new Map<string, string>();
    for (const t of teams) m.set(t.id, t.name);
    return m;
  }, [teams]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Observability &amp; Tracing</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Asynchronous Redis Streams traces and aggregated analytics. Raw prompts, responses,
            PII, and secrets are never stored or displayed.
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => void loadData()}
          disabled={refreshing || !selectedTeamId}
        >
          <RefreshCw className={`mr-2 h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} />
          Refresh
        </Button>
      </div>

      {error ? (
        <Card className="border-red-200 bg-red-50">
          <CardContent className="py-3 text-sm text-red-800">{error}</CardContent>
        </Card>
      ) : null}

      {loading ? (
        <p className="py-8 text-center text-sm text-muted-foreground">Loading teams…</p>
      ) : teams.length === 0 ? (
        <EmptyState
          icon={Activity}
          title="No teams available"
          description="Create a team under Teams & Keys to view traces and observability analytics."
        />
      ) : (
        <>
          <div className="grid gap-3 md:grid-cols-5">
            <div className="space-y-1">
              <Label htmlFor="obs-team">Team</Label>
              <select
                id="obs-team"
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                value={selectedTeamId}
                onChange={(e) => {
                  setOffset(0);
                  setSelectedTrace(null);
                  setSelectedTeamId(e.target.value);
                }}
              >
                {teams.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="obs-range">Time Range</Label>
              <select
                id="obs-range"
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                value={rangeHours}
                onChange={(e) => {
                  setOffset(0);
                  setRangeHours(Number(e.target.value));
                }}
              >
                {RANGE_OPTIONS.map((opt) => (
                  <option key={opt.hours} value={opt.hours}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="obs-provider">Provider</Label>
              <select
                id="obs-provider"
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                value={providerFilter}
                onChange={(e) => {
                  setOffset(0);
                  setProviderFilter(e.target.value);
                }}
              >
                <option value="">All providers</option>
                <option value="openai">openai</option>
                <option value="gemini">gemini</option>
              </select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="obs-status">Status</Label>
              <select
                id="obs-status"
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                value={statusFilter}
                onChange={(e) => {
                  setOffset(0);
                  setStatusFilter(e.target.value);
                }}
              >
                <option value="">All statuses</option>
                <option value="success">success</option>
                <option value="provider_error">provider_error</option>
                <option value="rate_limited">rate_limited</option>
                <option value="budget_exceeded">budget_exceeded</option>
                <option value="guardrail_blocked">guardrail_blocked</option>
                <option value="stream_interrupted">stream_interrupted</option>
              </select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="obs-model">Model</Label>
              <Input
                id="obs-model"
                placeholder="Filter by model…"
                value={modelFilter}
                onChange={(e) => {
                  setOffset(0);
                  setModelFilter(e.target.value);
                }}
              />
            </div>
          </div>

          {summary ? (
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-7">
              <Card>
                <CardHeader className="pb-2">
                  <CardDescription>Total Requests</CardDescription>
                  <CardTitle className="text-xl">{summary.total_requests}</CardTitle>
                </CardHeader>
                <CardContent className="text-[11px] text-muted-foreground">
                  {summary.requests_per_minute} rpm avg
                </CardContent>
              </Card>
              <Card>
                <CardHeader className="pb-2">
                  <CardDescription>Success Rate</CardDescription>
                  <CardTitle className="text-xl text-emerald-700">
                    {fmtPct(summary.success_rate_percent)}
                  </CardTitle>
                </CardHeader>
                <CardContent className="text-[11px] text-muted-foreground">
                  {summary.successful_requests} ok
                </CardContent>
              </Card>
              <Card>
                <CardHeader className="pb-2">
                  <CardDescription>Error Rate</CardDescription>
                  <CardTitle className="text-xl text-red-700">
                    {fmtPct(summary.error_rate_percent)}
                  </CardTitle>
                </CardHeader>
                <CardContent className="text-[11px] text-muted-foreground">
                  {summary.http_4xx_count} 4xx · {summary.http_5xx_count} 5xx
                </CardContent>
              </Card>
              <Card>
                <CardHeader className="pb-2">
                  <CardDescription>p95 Latency</CardDescription>
                  <CardTitle className="text-xl">{fmtMs(summary.p95_latency_ms)}</CardTitle>
                </CardHeader>
                <CardContent className="text-[11px] text-muted-foreground">
                  p50 {fmtMs(summary.p50_latency_ms)} · avg {fmtMs(summary.avg_latency_ms)}
                </CardContent>
              </Card>
              <Card>
                <CardHeader className="pb-2">
                  <CardDescription>Total Tokens</CardDescription>
                  <CardTitle className="text-xl">{summary.total_tokens}</CardTitle>
                </CardHeader>
                <CardContent className="text-[11px] text-muted-foreground">
                  prov {summary.provider_usage_requests} · est {summary.estimated_usage_requests}
                </CardContent>
              </Card>
              <Card>
                <CardHeader className="pb-2">
                  <CardDescription>Spend (INR)</CardDescription>
                  <CardTitle className="text-xl">
                    {summary.total_spend_inr !== null ? `₹${summary.total_spend_inr}` : "unconfigured"}
                  </CardTitle>
                </CardHeader>
                <CardContent className="text-[11px] text-muted-foreground">
                  {summary.unconfigured_pricing_requests} unpriced req
                </CardContent>
              </Card>
              <Card>
                <CardHeader className="pb-2">
                  <CardDescription>Cache Hit Rate</CardDescription>
                  <CardTitle className="text-xl">
                    {fmtPct(summary.cache_hit_rate_percent)}
                  </CardTitle>
                </CardHeader>
                <CardContent className="text-[11px] text-muted-foreground">
                  est saved ₹{summary.cache_savings_estimate_inr}
                </CardContent>
              </Card>
            </div>
          ) : null}

          {chartSeries.length > 0 ? (
            <div className="grid gap-6 lg:grid-cols-2">
              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Request Volume &amp; Error Rate</CardTitle>
                </CardHeader>
                <CardContent className="h-56">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={chartSeries}>
                      <CartesianGrid strokeDasharray="3 3" />
                      <XAxis dataKey="label" tick={{ fontSize: 11 }} />
                      <YAxis tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Line type="monotone" dataKey="requests" name="Requests" stroke="#2563eb" />
                      <Line type="monotone" dataKey="errorRate" name="Error %" stroke="#e11d48" />
                    </LineChart>
                  </ResponsiveContainer>
                </CardContent>
              </Card>
              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Latency Over Time (ms)</CardTitle>
                </CardHeader>
                <CardContent className="h-56">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={chartSeries}>
                      <CartesianGrid strokeDasharray="3 3" />
                      <XAxis dataKey="label" tick={{ fontSize: 11 }} />
                      <YAxis tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Line type="monotone" dataKey="avgLatency" name="Avg ms" stroke="#0d9488" />
                      <Line type="monotone" dataKey="p95Latency" name="p95 ms" stroke="#f59e0b" />
                    </LineChart>
                  </ResponsiveContainer>
                </CardContent>
              </Card>
              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Spend Over Time (INR)</CardTitle>
                </CardHeader>
                <CardContent className="h-56">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={chartSeries}>
                      <CartesianGrid strokeDasharray="3 3" />
                      <XAxis dataKey="label" tick={{ fontSize: 11 }} />
                      <YAxis tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Bar dataKey="spend" name="Spend (INR)" fill="#4f46e5" />
                    </BarChart>
                  </ResponsiveContainer>
                </CardContent>
              </Card>
              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Cache Hits vs Misses</CardTitle>
                </CardHeader>
                <CardContent className="h-56">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={chartSeries}>
                      <CartesianGrid strokeDasharray="3 3" />
                      <XAxis dataKey="label" tick={{ fontSize: 11 }} />
                      <YAxis tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Bar dataKey="hits" name="Hits" fill="#16a34a" />
                      <Bar dataKey="misses" name="Misses" fill="#94a3b8" />
                    </BarChart>
                  </ResponsiveContainer>
                </CardContent>
              </Card>
            </div>
          ) : (
            <Card>
              <CardContent className="py-8 text-center text-sm text-muted-foreground">
                No trace data in the selected time range yet. Send requests through the Gateway to
                populate real metrics.
              </CardContent>
            </Card>
          )}

          <div className="grid gap-6 lg:grid-cols-12">
            <Card className="lg:col-span-8">
              <CardHeader>
                <CardTitle className="text-base">Provider &amp; Model Usage</CardTitle>
              </CardHeader>
              <CardContent className="overflow-x-auto">
                {providers.length === 0 ? (
                  <p className="text-sm text-muted-foreground">No provider traces yet.</p>
                ) : (
                  <table className="w-full text-left text-xs">
                    <thead>
                      <tr className="border-b text-muted-foreground">
                        <th className="py-2 pr-3">Provider</th>
                        <th className="py-2 pr-3">Model</th>
                        <th className="py-2 pr-3">Requests</th>
                        <th className="py-2 pr-3">Failure %</th>
                        <th className="py-2 pr-3">Avg ms</th>
                        <th className="py-2 pr-3">Fallbacks</th>
                        <th className="py-2 pr-3">Circuit Breaker</th>
                        <th className="py-2">Spend (INR)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {providers.map((p) => {
                        const cbState =
                          routingStatus?.providers?.[p.provider]?.circuit_breaker?.state ?? "—";
                        return (
                          <tr key={`${p.provider}-${p.model}`} className="border-b">
                            <td className="py-2 pr-3 font-mono">{p.provider}</td>
                            <td className="py-2 pr-3 font-mono">{p.model}</td>
                            <td className="py-2 pr-3">{p.total_requests}</td>
                            <td className="py-2 pr-3">{fmtPct(p.failure_rate_percent)}</td>
                            <td className="py-2 pr-3">{fmtMs(p.avg_latency_ms)}</td>
                            <td className="py-2 pr-3">{p.fallback_count}</td>
                            <td className="py-2 pr-3">
                              <Badge
                                variant={
                                  cbState === "closed"
                                    ? "success"
                                    : cbState === "open"
                                      ? "destructive"
                                      : "outline"
                                }
                              >
                                {cbState}
                              </Badge>
                            </td>
                            <td className="py-2">
                              {p.spend_inr !== null ? `₹${p.spend_inr}` : "unconfigured"}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </CardContent>
            </Card>

            <Card className="lg:col-span-4">
              <CardHeader>
                <CardTitle className="text-base">Trace Queue Health</CardTitle>
              </CardHeader>
              <CardContent className="space-y-2 text-xs">
                {!queueHealth ? (
                  <p className="text-muted-foreground">Queue status unavailable.</p>
                ) : (
                  <>
                    <div className="flex justify-between">
                      <span className="text-muted-foreground">Redis</span>
                      <Badge variant={queueHealth.redis_available ? "success" : "destructive"}>
                        {queueHealth.redis_available ? "reachable" : "unavailable"}
                      </Badge>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-muted-foreground">Stream length</span>
                      <span className="font-mono">{queueHealth.stream_length ?? "—"}</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-muted-foreground">Pending</span>
                      <span className="font-mono">{queueHealth.pending_count ?? "—"}</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-muted-foreground">DLQ length</span>
                      <span className="font-mono">{queueHealth.dlq_length ?? "—"}</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-muted-foreground">Guardrail blocks</span>
                      <span className="font-mono">{summary?.guardrail_blocked_count ?? 0}</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-muted-foreground">PII redactions</span>
                      <span className="font-mono">{summary?.pii_redacted_count ?? 0}</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-muted-foreground">Schema repairs</span>
                      <span className="font-mono">{summary?.json_schema_repair_count ?? 0}</span>
                    </div>
                  </>
                )}
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <CardTitle className="text-base">Trace Explorer ({traceTotal})</CardTitle>
                  <CardDescription>Click any row to inspect lifecycle metadata.</CardDescription>
                </div>
                <div className="relative w-64">
                  <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
                  <Input
                    className="pl-8"
                    placeholder="Search request_id…"
                    value={requestSearch}
                    onChange={(e) => {
                      setOffset(0);
                      setRequestSearch(e.target.value);
                    }}
                  />
                </div>
              </div>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              {traces.length === 0 ? (
                <p className="py-6 text-center text-sm text-muted-foreground">
                  No traces match the current filters.
                </p>
              ) : (
                <table className="w-full text-left text-xs">
                  <thead>
                    <tr className="border-b text-muted-foreground">
                      <th className="py-2 pr-3">Request ID</th>
                      <th className="py-2 pr-3">Team</th>
                      <th className="py-2 pr-3">Timestamp</th>
                      <th className="py-2 pr-3">Provider / Model</th>
                      <th className="py-2 pr-3">Status</th>
                      <th className="py-2 pr-3">Latency</th>
                      <th className="py-2 pr-3">Tokens</th>
                      <th className="py-2 pr-3">Cost (INR)</th>
                      <th className="py-2">Cache</th>
                    </tr>
                  </thead>
                  <tbody>
                    {traces.map((t) => (
                      <tr
                        key={t.id}
                        className="cursor-pointer border-b hover:bg-accent/50"
                        onClick={() => void handleOpenTrace(t.request_id)}
                      >
                        <td className="py-2 pr-3 font-mono text-[11px]">{t.request_id}</td>
                        <td className="py-2 pr-3">{t.team_id ? teamNameById.get(t.team_id) ?? "—" : "—"}</td>
                        <td className="py-2 pr-3 text-muted-foreground">
                          {new Date(t.timestamp).toLocaleString()}
                        </td>
                        <td className="py-2 pr-3 font-mono">
                          {t.selected_provider ?? "—"} / {t.selected_model ?? t.requested_model}
                        </td>
                        <td className="py-2 pr-3">
                          <Badge variant={statusVariant(t.status)}>
                            {t.status} ({t.http_status})
                          </Badge>
                        </td>
                        <td className="py-2 pr-3">{fmtMs(t.duration_ms)}</td>
                        <td className="py-2 pr-3">
                          {t.total_tokens} ({t.usage_source})
                        </td>
                        <td className="py-2 pr-3">
                          {t.cost_inr !== null ? `₹${t.cost_inr}` : "unconfigured"}
                        </td>
                        <td className="py-2">
                          <Badge variant="outline">{t.cache_outcome}</Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              {traceTotal > pageSize ? (
                <div className="mt-4 flex items-center justify-between text-xs">
                  <span className="text-muted-foreground">
                    Showing {offset + 1}–{Math.min(offset + pageSize, traceTotal)} of {traceTotal}
                  </span>
                  <div className="flex gap-2">
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={offset === 0}
                      onClick={() => setOffset((p) => Math.max(0, p - pageSize))}
                    >
                      Previous
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={offset + pageSize >= traceTotal}
                      onClick={() => setOffset((p) => p + pageSize)}
                    >
                      Next
                    </Button>
                  </div>
                </div>
              ) : null}
            </CardContent>
          </Card>

          {selectedTrace ? (
            <Card className="border-primary/40">
              <CardHeader>
                <div className="flex items-center justify-between">
                  <div>
                    <CardTitle className="font-mono text-base">{selectedTrace.request_id}</CardTitle>
                    <CardDescription>
                      Safe lifecycle metadata only — no prompts, responses, PII values, or keys.
                    </CardDescription>
                  </div>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setSelectedTrace(null)}
                    aria-label="Close trace detail"
                  >
                    <X className="h-4 w-4" />
                  </Button>
                </div>
              </CardHeader>
              <CardContent className="grid gap-4 text-xs md:grid-cols-3">
                <div className="space-y-1">
                  <p className="font-semibold">Request &amp; Timing</p>
                  <p>Endpoint: <code>{selectedTrace.endpoint}</code></p>
                  <p>Type: {selectedTrace.request_type} · stream={String(selectedTrace.is_streaming)}</p>
                  <p>Total: {fmtMs(selectedTrace.duration_ms)}</p>
                  <p>Provider: {fmtMs(selectedTrace.provider_duration_ms)}</p>
                  <p>Gateway overhead: {fmtMs(selectedTrace.gateway_overhead_ms)}</p>
                  <p>Enqueue / Worker: {fmtMs(selectedTrace.queue_enqueue_ms)} / {fmtMs(selectedTrace.worker_processing_ms)}</p>
                </div>
                <div className="space-y-1">
                  <p className="font-semibold">Routing &amp; Cost</p>
                  <p>Policy: {selectedTrace.routing_policy ?? "—"}</p>
                  <p>Attempts / Retries: {selectedTrace.attempt_count} / {selectedTrace.retry_count}</p>
                  <p>Fallback: {selectedTrace.fallback_used ? `${selectedTrace.fallback_provider}/${selectedTrace.fallback_model}` : "no"}</p>
                  <p>Circuit breaker: {selectedTrace.circuit_breaker_outcome ?? "—"}</p>
                  <p>Tokens: {selectedTrace.input_tokens} in / {selectedTrace.output_tokens} out ({selectedTrace.usage_source})</p>
                  <p>Cost: {selectedTrace.cost_inr !== null ? `₹${selectedTrace.cost_inr} (${selectedTrace.pricing_status})` : "unconfigured"}</p>
                  {selectedTrace.provider_failure_reason ? (
                    <p className="text-red-700">Reason: {selectedTrace.provider_failure_reason}</p>
                  ) : null}
                </div>
                <div className="space-y-1">
                  <p className="font-semibold">Cache, Guardrails &amp; Eval</p>
                  <p>Cache: {selectedTrace.cache_outcome} {selectedTrace.cache_similarity !== null ? `(sim ${selectedTrace.cache_similarity})` : ""}</p>
                  <p>PII detected: {selectedTrace.pii_detected ? selectedTrace.pii_categories.join(", ") || "yes" : "no"}</p>
                  <p>Blocked topic: {selectedTrace.blocked_topic_outcome ?? "—"}</p>
                  <p>Injection: {selectedTrace.prompt_injection_outcome ?? "—"}</p>
                  <p>JSON Schema: {selectedTrace.json_schema_outcome ?? "—"} {selectedTrace.repair_retry_outcome ? `(repair: ${selectedTrace.repair_retry_outcome})` : ""}</p>
                  <p>Prompt: {selectedTrace.prompt_id ? `${selectedTrace.prompt_id} v${selectedTrace.prompt_version}` : "—"}</p>
                  <p>Eval run: {selectedTrace.eval_run_id ?? "—"}</p>
                </div>
              </CardContent>
            </Card>
          ) : null}
        </>
      )}
    </div>
  );
}
