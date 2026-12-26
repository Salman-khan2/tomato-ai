"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { AlertTriangle, RefreshCw, Save, Wallet } from "lucide-react";
import {
  listTeamBudgets,
  listTeamKeys,
  updateTeamBudget,
  type ApiKeyMetadata,
  type TeamBudgetSummary,
} from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

function ProgressBar({ percent }: { percent: number | null }) {
  if (percent === null) {
    return <span className="text-xs text-muted-foreground">Unlimited</span>;
  }
  const clamped = Math.max(0, Math.min(100, percent));
  const color =
    clamped >= 90 ? "bg-red-500" : clamped >= 75 ? "bg-amber-500" : "bg-emerald-500";
  return (
    <div className="w-full space-y-1">
      <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
        <div className={`h-full transition-all ${color}`} style={{ width: `${clamped}%` }} />
      </div>
      <p className="text-[11px] text-muted-foreground">{clamped.toFixed(1)}% used</p>
    </div>
  );
}

export default function BudgetsPage() {
  const [budgets, setBudgets] = useState<TeamBudgetSummary[]>([]);
  const [selected, setSelected] = useState<TeamBudgetSummary | null>(null);
  const [keys, setKeys] = useState<ApiKeyMetadata[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [monthlyTokens, setMonthlyTokens] = useState("");
  const [monthlyInr, setMonthlyInr] = useState("");
  const [dailyInr, setDailyInr] = useState("");
  const [saving, setSaving] = useState(false);

  const loadBudgets = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await listTeamBudgets();
      setBudgets(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load team budgets.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadBudgets();
  }, [loadBudgets]);

  const handleSelect = async (item: TeamBudgetSummary) => {
    setSelected(item);
    setMonthlyTokens(item.monthly_token_budget ? String(item.monthly_token_budget) : "");
    setMonthlyInr(item.monthly_budget_inr);
    setDailyInr(item.daily_spend_limit_inr ?? "");
    try {
      setKeys(await listTeamKeys(item.team_id));
    } catch {
      setKeys([]);
    }
  };

  const handleSaveBudget = async (event: FormEvent) => {
    event.preventDefault();
    if (!selected) return;
    setSaving(true);
    setError(null);
    try {
      const updated = await updateTeamBudget(selected.team_id, {
        monthly_token_budget: monthlyTokens.trim() ? Number(monthlyTokens) : null,
        budget_inr: Number(monthlyInr) || 0,
        daily_spend_limit_inr: dailyInr.trim() ? Number(dailyInr) : null,
      });
      setSelected(updated);
      await loadBudgets();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update budget.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Budgets &amp; Usage</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Live per-team token budgets, INR spending caps, active reservations, and per-key RPM
            limits.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void loadBudgets()} disabled={loading}>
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
        <p className="py-8 text-center text-sm text-muted-foreground">Loading budgets…</p>
      ) : budgets.length === 0 ? (
        <EmptyState
          icon={Wallet}
          title="No team budgets yet"
          description="Create a team on the Teams & Keys page to configure monthly token budgets, INR spending limits, and per-key RPM limits."
        />
      ) : (
        <div className="grid gap-6 lg:grid-cols-3">
          <Card className="lg:col-span-2">
            <CardHeader>
              <CardTitle>Team Budget Overview</CardTitle>
              <CardDescription>
                Values come directly from PostgreSQL usage records and active reservations. Click a
                team to edit limits or inspect API-key RPM overrides.
              </CardDescription>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b text-xs uppercase text-muted-foreground">
                  <tr>
                    <th className="py-2 pr-4 font-medium">Team</th>
                    <th className="py-2 pr-4 font-medium">Tokens (Month)</th>
                    <th className="py-2 pr-4 font-medium">INR Spend (Month)</th>
                    <th className="py-2 pr-4 font-medium">Usage %</th>
                    <th className="py-2 font-medium">Default RPM</th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {budgets.map((item) => {
                    const isSelected = selected?.team_id === item.team_id;
                    return (
                      <tr
                        key={item.team_id}
                        onClick={() => void handleSelect(item)}
                        className={`cursor-pointer transition-colors hover:bg-muted/50 ${
                          isSelected ? "bg-primary/5" : ""
                        }`}
                      >
                        <td className="py-3 pr-4">
                          <p className="font-medium">{item.team_name}</p>
                          <p className="font-mono text-xs text-muted-foreground">{item.team_slug}</p>
                          {item.unpriced_requests > 0 ? (
                            <Badge variant="warning" className="mt-1 gap-1 text-[10px]">
                              <AlertTriangle className="h-3 w-3" />
                              {item.unpriced_requests} unpriced/unverified
                            </Badge>
                          ) : null}
                        </td>
                        <td className="py-3 pr-4 text-xs">
                          <p className="font-medium">
                            {item.tokens_consumed_month.toLocaleString()} /{" "}
                            {item.monthly_token_budget
                              ? item.monthly_token_budget.toLocaleString()
                              : "∞"}
                          </p>
                          <p className="text-muted-foreground">
                            Remaining:{" "}
                            {item.remaining_tokens_month !== null
                              ? item.remaining_tokens_month.toLocaleString()
                              : "Unlimited"}
                          </p>
                          <p className="text-[10px] text-muted-foreground">
                            Confirmed: {item.provider_usage_requests} · Est:{" "}
                            {item.estimated_usage_requests}
                          </p>
                        </td>
                        <td className="py-3 pr-4 text-xs">
                          <p className="font-medium">
                            ₹{Number(item.spend_inr_month).toFixed(2)} /{" "}
                            {Number(item.monthly_budget_inr) > 0
                              ? `₹${Number(item.monthly_budget_inr).toFixed(2)}`
                              : "∞"}
                          </p>
                          <p className="text-muted-foreground">
                            Remaining:{" "}
                            {item.remaining_inr_month !== null
                              ? `₹${Number(item.remaining_inr_month).toFixed(2)}`
                              : "Unlimited"}
                          </p>
                          {Number(item.spend_reserved_inr_month) > 0 ? (
                            <p className="text-[10px] text-amber-700">
                              Reserved: ₹{Number(item.spend_reserved_inr_month).toFixed(4)}
                            </p>
                          ) : null}
                        </td>
                        <td className="w-36 py-3 pr-4">
                          <ProgressBar
                            percent={item.spend_usage_percent ?? item.token_usage_percent}
                          />
                        </td>
                        <td className="py-3 text-xs">
                          <p className="font-medium">{item.default_rpm_limit} RPM</p>
                          <p className="text-muted-foreground">{item.active_key_count} active keys</p>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </CardContent>
          </Card>

          <div className="space-y-4">
            <Card>
              <CardHeader>
                <CardTitle>
                  {selected ? `Edit Budget — ${selected.team_name}` : "Edit Team Budget"}
                </CardTitle>
                <CardDescription>
                  Leave token or daily limits blank for unlimited. Set monthly INR to 0 for no INR
                  cap.
                </CardDescription>
              </CardHeader>
              <CardContent>
                {selected ? (
                  <form onSubmit={(e) => void handleSaveBudget(e)} className="space-y-4">
                    <div className="space-y-1.5">
                      <Label htmlFor="monthly-tokens">Monthly Token Budget</Label>
                      <Input
                        id="monthly-tokens"
                        type="number"
                        min={0}
                        placeholder="Unlimited"
                        value={monthlyTokens}
                        onChange={(e) => setMonthlyTokens(e.target.value)}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="monthly-inr">Monthly Budget (INR)</Label>
                      <Input
                        id="monthly-inr"
                        type="number"
                        min={0}
                        step="0.01"
                        value={monthlyInr}
                        onChange={(e) => setMonthlyInr(e.target.value)}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="daily-inr">Optional Daily Limit (INR)</Label>
                      <Input
                        id="daily-inr"
                        type="number"
                        min={0}
                        step="0.01"
                        placeholder="None"
                        value={dailyInr}
                        onChange={(e) => setDailyInr(e.target.value)}
                      />
                    </div>
                    <Button type="submit" className="w-full" disabled={saving}>
                      <Save className="mr-1.5 h-4 w-4" />
                      {saving ? "Saving…" : "Save Budget"}
                    </Button>
                  </form>
                ) : (
                  <p className="text-sm text-muted-foreground">
                    Select a team from the table to configure its limits.
                  </p>
                )}
              </CardContent>
            </Card>

            {selected ? (
              <Card>
                <CardHeader className="pb-3">
                  <CardTitle className="text-sm">API-Key RPM Configuration</CardTitle>
                </CardHeader>
                <CardContent className="space-y-2 text-xs">
                  {keys.length === 0 ? (
                    <p className="text-muted-foreground">No API keys found.</p>
                  ) : (
                    keys.map((k) => (
                      <div
                        key={k.id}
                        className="flex items-center justify-between rounded-md bg-muted/60 px-3 py-2"
                      >
                        <div>
                          <p className="font-medium">{k.name}</p>
                          <p className="font-mono text-[10px] text-muted-foreground">
                            {k.key_prefix}…
                          </p>
                        </div>
                        <Badge variant={k.is_active ? "secondary" : "destructive"}>
                          {k.is_active
                            ? `${k.rpm_limit ?? selected.default_rpm_limit} RPM${
                                k.rpm_limit ? " (override)" : ""
                              }`
                            : "Revoked"}
                        </Badge>
                      </div>
                    ))
                  )}
                </CardContent>
              </Card>
            ) : null}
          </div>
        </div>
      )}
    </div>
  );
}
