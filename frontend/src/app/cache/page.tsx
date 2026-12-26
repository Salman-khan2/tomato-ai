"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { Database, RefreshCw, Save, Trash2 } from "lucide-react";
import {
  invalidateCacheEntry,
  invalidateTeamCache,
  listCacheSummaries,
  listTeamCacheEntries,
  updateTeamCacheConfig,
  type CacheEntryMetadata,
  type TeamCacheSummary,
} from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export default function CachePage() {
  const [summaries, setSummaries] = useState<TeamCacheSummary[]>([]);
  const [selected, setSelected] = useState<TeamCacheSummary | null>(null);
  const [entries, setEntries] = useState<CacheEntryMetadata[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [enabled, setEnabled] = useState(true);
  const [threshold, setThreshold] = useState("0.92");
  const [ttl, setTtl] = useState("");
  const [saving, setSaving] = useState(false);

  const loadSummaries = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setSummaries(await listCacheSummaries());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load cache summaries.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSummaries();
  }, [loadSummaries]);

  const loadEntries = useCallback(async (teamId: string) => {
    try {
      setEntries(await listTeamCacheEntries(teamId));
    } catch {
      setEntries([]);
    }
  }, []);

  const handleSelect = (item: TeamCacheSummary) => {
    setSelected(item);
    setEnabled(item.cache_enabled);
    setThreshold(String(item.cache_similarity_threshold));
    setTtl(item.cache_ttl_seconds ? String(item.cache_ttl_seconds) : "");
    void loadEntries(item.team_id);
  };

  const handleSaveConfig = async (event: FormEvent) => {
    event.preventDefault();
    if (!selected) return;
    setSaving(true);
    setError(null);
    try {
      const updated = await updateTeamCacheConfig(selected.team_id, {
        cache_enabled: enabled,
        cache_similarity_threshold: Number(threshold),
        cache_ttl_seconds: ttl.trim() ? Number(ttl) : null,
      });
      setSelected(updated);
      await loadSummaries();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save cache configuration.");
    } finally {
      setSaving(false);
    }
  };

  const handleInvalidateTeam = async () => {
    if (!selected) return;
    setError(null);
    try {
      await invalidateTeamCache(selected.team_id);
      await loadEntries(selected.team_id);
      await loadSummaries();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to invalidate team cache.");
    }
  };

  const handleInvalidateEntry = async (entryId: string) => {
    if (!selected) return;
    setError(null);
    try {
      await invalidateCacheEntry(selected.team_id, entryId);
      await loadEntries(selected.team_id);
      await loadSummaries();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to invalidate cache entry.");
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Semantic Cache</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Per-team PostgreSQL + pgvector semantic caching controls, metrics, and invalidation.
            Estimated savings are strictly separated from confirmed provider billing.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void loadSummaries()} disabled={loading}>
          <RefreshCw className={`mr-2 h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </Button>
      </div>

      {error ? (
        <Card className="border-red-200 bg-red-50">
          <CardContent className="py-3 text-sm text-red-800">{error}</CardContent>
        </Card>
      ) : null}

      {loading ? (
        <p className="py-8 text-center text-sm text-muted-foreground">Loading cache metrics…</p>
      ) : summaries.length === 0 ? (
        <EmptyState
          icon={Database}
          title="No teams configured yet"
          description="Create a team on Teams & Keys to configure semantic caching thresholds, TTLs, and invalidation rules."
        />
      ) : (
        <div className="grid gap-6 lg:grid-cols-3">
          <div className="space-y-6 lg:col-span-2">
            <Card>
              <CardHeader>
                <CardTitle>Team Cache Metrics</CardTitle>
                <CardDescription>
                  Click a team to edit configuration or invalidate entries.
                </CardDescription>
              </CardHeader>
              <CardContent className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="border-b text-xs uppercase text-muted-foreground">
                    <tr>
                      <th className="py-2 pr-4 font-medium">Team</th>
                      <th className="py-2 pr-4 font-medium">Status</th>
                      <th className="py-2 pr-4 font-medium">Lookups (H/M)</th>
                      <th className="py-2 pr-4 font-medium">Hit Rate</th>
                      <th className="py-2 font-medium">Est. Savings*</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {summaries.map((item) => {
                      const isSelected = selected?.team_id === item.team_id;
                      return (
                        <tr
                          key={item.team_id}
                          onClick={() => handleSelect(item)}
                          className={`cursor-pointer transition-colors hover:bg-muted/50 ${
                            isSelected ? "bg-primary/5" : ""
                          }`}
                        >
                          <td className="py-3 pr-4">
                            <p className="font-medium">{item.team_name}</p>
                            <p className="text-[11px] text-muted-foreground">
                              Threshold {item.cache_similarity_threshold} · TTL{" "}
                              {item.cache_ttl_seconds ? `${item.cache_ttl_seconds}s` : "default"}
                            </p>
                          </td>
                          <td className="py-3 pr-4">
                            <Badge variant={item.cache_enabled ? "success" : "outline"}>
                              {item.cache_enabled ? "Enabled" : "Disabled"}
                            </Badge>
                          </td>
                          <td className="py-3 pr-4 text-xs">
                            <p className="font-medium">{item.total_lookups}</p>
                            <p className="text-muted-foreground">
                              {item.total_hits}H / {item.total_misses}M
                            </p>
                          </td>
                          <td className="py-3 pr-4 text-xs font-medium">
                            {item.hit_rate_percent.toFixed(1)}%
                          </td>
                          <td className="py-3 text-xs">
                            <p className="font-medium">
                              ₹{Number(item.estimated_savings_inr).toFixed(4)}
                            </p>
                            <p className="text-[10px] text-muted-foreground">
                              {item.estimated_calls_avoided} calls avoided
                            </p>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
                <p className="mt-3 text-[11px] text-muted-foreground">
                  * Estimated savings reflect avoided cached calls based on configured pricing and
                  are NOT provider billing totals.
                </p>
              </CardContent>
            </Card>

            {selected ? (
              <Card>
                <CardHeader>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <CardTitle>Cached Entries — {selected.team_name}</CardTitle>
                      <CardDescription>
                        Metadata only ({selected.active_entries} active). Raw prompts and vectors
                        are never exposed.
                      </CardDescription>
                    </div>
                    <Button
                      variant="destructive"
                      size="sm"
                      onClick={() => void handleInvalidateTeam()}
                    >
                      <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                      Clear Team Cache
                    </Button>
                  </div>
                </CardHeader>
                <CardContent className="overflow-x-auto">
                  {entries.length === 0 ? (
                    <p className="py-4 text-sm text-muted-foreground">No cached entries stored.</p>
                  ) : (
                    <table className="w-full text-left text-xs">
                      <thead className="border-b uppercase text-muted-foreground">
                        <tr>
                          <th className="py-2 pr-3 font-medium">Model</th>
                          <th className="py-2 pr-3 font-medium">Embedding</th>
                          <th className="py-2 pr-3 font-medium">Hits</th>
                          <th className="py-2 pr-3 font-medium">Expires</th>
                          <th className="py-2 text-right font-medium">Action</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y">
                        {entries.map((entry) => (
                          <tr key={entry.id}>
                            <td className="py-2 pr-3 font-mono">{entry.model}</td>
                            <td className="py-2 pr-3 text-muted-foreground">
                              {entry.embedding_model} ({entry.embedding_dim}d)
                            </td>
                            <td className="py-2 pr-3">{entry.hit_count}</td>
                            <td className="py-2 pr-3 text-muted-foreground">
                              {new Date(entry.expires_at).toLocaleString()}
                            </td>
                            <td className="py-2 text-right">
                              <Button
                                variant="ghost"
                                size="sm"
                                className="h-7 text-destructive hover:text-destructive"
                                onClick={() => void handleInvalidateEntry(entry.id)}
                              >
                                Invalidate
                              </Button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </CardContent>
              </Card>
            ) : null}
          </div>

          <Card className="h-fit">
            <CardHeader>
              <CardTitle>
                {selected ? `Configure — ${selected.team_name}` : "Cache Configuration"}
              </CardTitle>
              <CardDescription>
                Control per-team semantic caching behaviour and conservative similarity threshold.
              </CardDescription>
            </CardHeader>
            <CardContent>
              {selected ? (
                <form onSubmit={(e) => void handleSaveConfig(e)} className="space-y-4">
                  <div className="flex items-center justify-between rounded-md bg-muted/60 px-3 py-2.5">
                    <Label htmlFor="cache-enabled">Enable Cache</Label>
                    <input
                      id="cache-enabled"
                      type="checkbox"
                      checked={enabled}
                      onChange={(e) => setEnabled(e.target.checked)}
                      className="h-4 w-4 accent-primary"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="cache-threshold">Similarity Threshold (0.5 – 1.0)</Label>
                    <Input
                      id="cache-threshold"
                      type="number"
                      min={0.5}
                      max={1.0}
                      step="0.01"
                      value={threshold}
                      onChange={(e) => setThreshold(e.target.value)}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="cache-ttl">TTL Override (seconds)</Label>
                    <Input
                      id="cache-ttl"
                      type="number"
                      min={1}
                      placeholder="Use global default"
                      value={ttl}
                      onChange={(e) => setTtl(e.target.value)}
                    />
                  </div>
                  <Button type="submit" className="w-full" disabled={saving}>
                    <Save className="mr-1.5 h-4 w-4" />
                    {saving ? "Saving…" : "Save Config"}
                  </Button>
                </form>
              ) : (
                <p className="text-sm text-muted-foreground">
                  Select a team from the table to edit cache settings.
                </p>
              )}
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  );
}
