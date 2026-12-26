"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { RefreshCw, Save, ShieldCheck } from "lucide-react";
import {
  getTeamGuardrails,
  listGuardrailSummaries,
  updateTeamGuardrails,
  type TeamGuardrailSummary,
} from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export default function GuardrailsPage() {
  const [summaries, setSummaries] = useState<TeamGuardrailSummary[]>([]);
  const [selected, setSelected] = useState<TeamGuardrailSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [piiEnabled, setPiiEnabled] = useState(true);
  const [piiRestore, setPiiRestore] = useState(false);
  const [topicsInput, setTopicsInput] = useState("");
  const [injectionEnabled, setInjectionEnabled] = useState(true);
  const [injectionAction, setInjectionAction] = useState<"block" | "flag">("block");
  const [schemaEnabled, setSchemaEnabled] = useState(true);
  const [repairEnabled, setRepairEnabled] = useState(true);
  const [saving, setSaving] = useState(false);

  const loadSummaries = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setSummaries(await listGuardrailSummaries());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load guardrail summaries.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSummaries();
  }, [loadSummaries]);

  const handleSelect = async (item: TeamGuardrailSummary) => {
    setError(null);
    try {
      const detail = await getTeamGuardrails(item.team_id);
      setSelected(detail);
      setPiiEnabled(detail.pii_redaction_enabled);
      setPiiRestore(detail.pii_restore_placeholders);
      setTopicsInput(detail.blocked_topics.join(", "));
      setInjectionEnabled(detail.prompt_injection_protection_enabled);
      setInjectionAction(detail.prompt_injection_action);
      setSchemaEnabled(detail.json_schema_validation_enabled);
      setRepairEnabled(detail.json_schema_repair_enabled);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load team guardrails.");
    }
  };

  const handleSave = async (event: FormEvent) => {
    event.preventDefault();
    if (!selected) return;
    setSaving(true);
    setError(null);
    try {
      const updated = await updateTeamGuardrails(selected.team_id, {
        pii_redaction_enabled: piiEnabled,
        pii_restore_placeholders: piiRestore,
        blocked_topics: topicsInput
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean),
        prompt_injection_protection_enabled: injectionEnabled,
        prompt_injection_action: injectionAction,
        json_schema_validation_enabled: schemaEnabled,
        json_schema_repair_enabled: repairEnabled,
      });
      setSelected(updated);
      await loadSummaries();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update guardrails.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Guardrails</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Per-team PII redaction, blocked topics, prompt-injection protection, and JSON Schema
            validation. Raw prompts and sensitive values are never stored or displayed.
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
        <p className="py-8 text-center text-sm text-muted-foreground">Loading guardrails…</p>
      ) : summaries.length === 0 ? (
        <EmptyState
          icon={ShieldCheck}
          title="No teams configured yet"
          description="Create a team on Teams & Keys to configure PII redaction, blocked topics, prompt-injection rules, and JSON Schema enforcement."
        />
      ) : (
        <div className="grid gap-6 lg:grid-cols-3">
          <div className="space-y-6 lg:col-span-2">
            <Card>
              <CardHeader>
                <CardTitle>Team Guardrail Status</CardTitle>
                <CardDescription>Click a team to edit rules or inspect events.</CardDescription>
              </CardHeader>
              <CardContent className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="border-b text-xs uppercase text-muted-foreground">
                    <tr>
                      <th className="py-2 pr-4 font-medium">Team</th>
                      <th className="py-2 pr-4 font-medium">PII</th>
                      <th className="py-2 pr-4 font-medium">Injection</th>
                      <th className="py-2 pr-4 font-medium">Topics</th>
                      <th className="py-2 font-medium">Events (B/R/F/J)</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {summaries.map((item) => (
                      <tr
                        key={item.team_id}
                        onClick={() => void handleSelect(item)}
                        className={`cursor-pointer transition-colors hover:bg-muted/50 ${
                          selected?.team_id === item.team_id ? "bg-primary/5" : ""
                        }`}
                      >
                        <td className="py-3 pr-4">
                          <p className="font-medium">{item.team_name}</p>
                          <p className="font-mono text-xs text-muted-foreground">{item.team_slug}</p>
                        </td>
                        <td className="py-3 pr-4">
                          <Badge variant={item.pii_redaction_enabled ? "success" : "outline"}>
                            {item.pii_redaction_enabled ? "On" : "Off"}
                          </Badge>
                        </td>
                        <td className="py-3 pr-4">
                          <Badge
                            variant={item.prompt_injection_protection_enabled ? "success" : "outline"}
                          >
                            {item.prompt_injection_protection_enabled
                              ? item.prompt_injection_action
                              : "Off"}
                          </Badge>
                        </td>
                        <td className="py-3 pr-4 text-xs">
                          {item.blocked_topics.length > 0 ? item.blocked_topics.join(", ") : "None"}
                        </td>
                        <td className="py-3 text-xs font-mono">
                          {item.blocked_count}/{item.redacted_count}/{item.flagged_count}/
                          {item.repaired_count}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="mt-2 text-[11px] text-muted-foreground">
                  Events: Blocked / Redacted / Flagged / JSON Repaired
                </p>
              </CardContent>
            </Card>

            {selected ? (
              <Card>
                <CardHeader>
                  <CardTitle>Recent Guardrail Events — {selected.team_name}</CardTitle>
                  <CardDescription>
                    Safe operational summaries only (no raw prompts, secrets, or PII).
                  </CardDescription>
                </CardHeader>
                <CardContent>
                  {selected.recent_events.length === 0 ? (
                    <p className="py-4 text-sm text-muted-foreground">No guardrail events logged.</p>
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-xs">
                        <thead className="border-b uppercase text-muted-foreground">
                          <tr>
                            <th className="py-2 pr-3 font-medium">Stage</th>
                            <th className="py-2 pr-3 font-medium">Rule</th>
                            <th className="py-2 pr-3 font-medium">Action</th>
                            <th className="py-2 pr-3 font-medium">Detail</th>
                            <th className="py-2 font-medium">Time</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y">
                          {selected.recent_events.map((ev) => (
                            <tr key={ev.id}>
                              <td className="py-2 pr-3 capitalize">{ev.stage}</td>
                              <td className="py-2 pr-3 font-mono">{ev.rule_type}</td>
                              <td className="py-2 pr-3">
                                <Badge
                                  variant={
                                    ev.action === "blocked"
                                      ? "destructive"
                                      : ev.action === "redacted"
                                      ? "warning"
                                      : "secondary"
                                  }
                                >
                                  {ev.action}
                                </Badge>
                              </td>
                              <td className="py-2 pr-3 text-muted-foreground">{ev.detail}</td>
                              <td className="py-2 text-muted-foreground">
                                {new Date(ev.created_at).toLocaleString()}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </CardContent>
              </Card>
            ) : null}
          </div>

          <Card className="h-fit">
            <CardHeader>
              <CardTitle>
                {selected ? `Configure — ${selected.team_name}` : "Guardrail Configuration"}
              </CardTitle>
              <CardDescription>Changes apply immediately to subsequent requests.</CardDescription>
            </CardHeader>
            <CardContent>
              {selected ? (
                <form onSubmit={(e) => void handleSave(e)} className="space-y-4">
                  <div className="flex items-center justify-between rounded-md bg-muted/60 px-3 py-2">
                    <Label htmlFor="pii-enabled">PII Redaction</Label>
                    <input
                      id="pii-enabled"
                      type="checkbox"
                      checked={piiEnabled}
                      onChange={(e) => setPiiEnabled(e.target.checked)}
                      className="h-4 w-4 accent-primary"
                    />
                  </div>
                  <div className="flex items-center justify-between rounded-md bg-muted/60 px-3 py-2">
                    <Label htmlFor="pii-restore">Restore Contact Placeholders</Label>
                    <input
                      id="pii-restore"
                      type="checkbox"
                      checked={piiRestore}
                      onChange={(e) => setPiiRestore(e.target.checked)}
                      className="h-4 w-4 accent-primary"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="blocked-topics">Blocked Topics (comma-separated)</Label>
                    <Input
                      id="blocked-topics"
                      placeholder="medical, legal, financial_advice"
                      value={topicsInput}
                      onChange={(e) => setTopicsInput(e.target.value)}
                    />
                  </div>
                  <div className="flex items-center justify-between rounded-md bg-muted/60 px-3 py-2">
                    <Label htmlFor="inj-enabled">Prompt-Injection Protection</Label>
                    <input
                      id="inj-enabled"
                      type="checkbox"
                      checked={injectionEnabled}
                      onChange={(e) => setInjectionEnabled(e.target.checked)}
                      className="h-4 w-4 accent-primary"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="inj-action">Injection Action</Label>
                    <select
                      id="inj-action"
                      value={injectionAction}
                      onChange={(e) => setInjectionAction(e.target.value as "block" | "flag")}
                      className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm"
                    >
                      <option value="block">Block (HTTP 400)</option>
                      <option value="flag">Flag &amp; Allow</option>
                    </select>
                  </div>
                  <div className="flex items-center justify-between rounded-md bg-muted/60 px-3 py-2">
                    <Label htmlFor="schema-enabled">JSON Schema Validation</Label>
                    <input
                      id="schema-enabled"
                      type="checkbox"
                      checked={schemaEnabled}
                      onChange={(e) => setSchemaEnabled(e.target.checked)}
                      className="h-4 w-4 accent-primary"
                    />
                  </div>
                  <div className="flex items-center justify-between rounded-md bg-muted/60 px-3 py-2">
                    <Label htmlFor="repair-enabled">Single Repair Retry</Label>
                    <input
                      id="repair-enabled"
                      type="checkbox"
                      checked={repairEnabled}
                      onChange={(e) => setRepairEnabled(e.target.checked)}
                      className="h-4 w-4 accent-primary"
                    />
                  </div>
                  <Button type="submit" className="w-full" disabled={saving}>
                    <Save className="mr-1.5 h-4 w-4" />
                    {saving ? "Saving…" : "Save Guardrails"}
                  </Button>
                </form>
              ) : (
                <p className="text-sm text-muted-foreground">
                  Select a team from the table to manage guardrail settings.
                </p>
              )}
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  );
}
