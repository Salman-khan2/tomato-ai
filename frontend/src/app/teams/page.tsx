"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { Check, Copy, KeyRound, Plus, ShieldAlert, Trash2, Users } from "lucide-react";
import {
  createTeam,
  createTeamKey,
  listTeamKeys,
  listTeams,
  revokeTeamKey,
  type ApiKeyMetadata,
  type Team,
} from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export default function TeamsPage() {
  const [teams, setTeams] = useState<Team[]>([]);
  const [selectedTeam, setSelectedTeam] = useState<Team | null>(null);
  const [keys, setKeys] = useState<ApiKeyMetadata[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Create team form
  const [name, setName] = useState("");
  const [defaultProvider, setDefaultProvider] = useState<"openai" | "gemini">("openai");
  const [rpmLimit, setRpmLimit] = useState("60");
  const [budgetInr, setBudgetInr] = useState("10000");
  const [initialKeyName, setInitialKeyName] = useState("default");
  const [submitting, setSubmitting] = useState(false);

  // Create extra key form
  const [newKeyName, setNewKeyName] = useState("");
  const [creatingKey, setCreatingKey] = useState(false);

  // One-time secret reveal
  const [revealedKey, setRevealedKey] = useState<{ label: string; rawKey: string } | null>(null);
  const [copied, setCopied] = useState(false);

  const loadTeams = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await listTeams();
      setTeams(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load teams.");
    } finally {
      setLoading(false);
    }
  }, []);

  const loadKeys = useCallback(async (teamId: string) => {
    try {
      const data = await listTeamKeys(teamId);
      setKeys(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load API keys.");
    }
  }, []);

  useEffect(() => {
    void loadTeams();
  }, [loadTeams]);

  const handleSelectTeam = (team: Team) => {
    setSelectedTeam(team);
    setKeys([]);
    void loadKeys(team.id);
  };

  const handleCreateTeam = async (event: FormEvent) => {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const created = await createTeam({
        name,
        default_provider: defaultProvider,
        rpm_limit: Number(rpmLimit) || 60,
        budget_inr: Number(budgetInr) || 0,
        initial_key_name: initialKeyName || "default",
      });
      setName("");
      setRevealedKey({
        label: `${created.name} / ${created.initial_api_key.name}`,
        rawKey: created.initial_api_key.api_key,
      });
      setCopied(false);
      await loadTeams();
      setSelectedTeam(created);
      await loadKeys(created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create team.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleCreateKey = async (event: FormEvent) => {
    event.preventDefault();
    if (!selectedTeam || !newKeyName.trim()) return;
    setCreatingKey(true);
    setError(null);
    try {
      const created = await createTeamKey(selectedTeam.id, newKeyName.trim());
      setNewKeyName("");
      setRevealedKey({
        label: `${selectedTeam.name} / ${created.name}`,
        rawKey: created.api_key,
      });
      setCopied(false);
      await loadKeys(selectedTeam.id);
      await loadTeams();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create API key.");
    } finally {
      setCreatingKey(false);
    }
  };

  const handleRevokeKey = async (keyId: string) => {
    if (!selectedTeam) return;
    setError(null);
    try {
      await revokeTeamKey(selectedTeam.id, keyId);
      await loadKeys(selectedTeam.id);
      await loadTeams();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to revoke API key.");
    }
  };

  const handleCopy = async () => {
    if (!revealedKey) return;
    await navigator.clipboard.writeText(revealedKey.rawKey);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Teams &amp; API Keys</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Provision product teams, configure default providers, and issue SHA-256 hashed API keys.
        </p>
      </div>

      {error ? (
        <Card className="border-red-200 bg-red-50">
          <CardContent className="py-3 text-sm text-red-800">{error}</CardContent>
        </Card>
      ) : null}

      {revealedKey ? (
        <Card className="border-emerald-300 bg-emerald-50/70">
          <CardHeader className="pb-3">
            <CardTitle className="flex items-center gap-2 text-emerald-900">
              <ShieldAlert className="h-4 w-4" />
              Save this API key now — it will only be shown once
            </CardTitle>
            <CardDescription className="text-emerald-800">
              {revealedKey.label}. Only its SHA-256 hash is stored in PostgreSQL.
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-wrap items-center gap-2">
            <code className="flex-1 break-all rounded-md border border-emerald-300 bg-white px-3 py-2 font-mono text-xs text-slate-900">
              {revealedKey.rawKey}
            </code>
            <Button variant="outline" size="sm" onClick={() => void handleCopy()}>
              {copied ? <Check className="mr-1.5 h-3.5 w-3.5" /> : <Copy className="mr-1.5 h-3.5 w-3.5" />}
              {copied ? "Copied" : "Copy"}
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setRevealedKey(null)}>
              Dismiss
            </Button>
          </CardContent>
        </Card>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-1">
          <CardHeader>
            <CardTitle>Create Team</CardTitle>
            <CardDescription>
              Creates the team, default policy, and an initial API key.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <form onSubmit={(e) => void handleCreateTeam(e)} className="space-y-4">
              <div className="space-y-1.5">
                <Label htmlFor="team-name">Team Name</Label>
                <Input
                  id="team-name"
                  required
                  placeholder="Checkout Experience"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="default-provider">Default Provider (for model=&quot;auto&quot;)</Label>
                <select
                  id="default-provider"
                  value={defaultProvider}
                  onChange={(e) => setDefaultProvider(e.target.value as "openai" | "gemini")}
                  className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <option value="openai">OpenAI</option>
                  <option value="gemini">Google Gemini</option>
                </select>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <Label htmlFor="rpm-limit">RPM Limit</Label>
                  <Input
                    id="rpm-limit"
                    type="number"
                    min={1}
                    value={rpmLimit}
                    onChange={(e) => setRpmLimit(e.target.value)}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="budget-inr">Budget (INR)</Label>
                  <Input
                    id="budget-inr"
                    type="number"
                    min={0}
                    step="0.01"
                    value={budgetInr}
                    onChange={(e) => setBudgetInr(e.target.value)}
                  />
                </div>
              </div>

              <div className="space-y-1.5">
                <Label htmlFor="initial-key-name">Initial Key Name</Label>
                <Input
                  id="initial-key-name"
                  required
                  value={initialKeyName}
                  onChange={(e) => setInitialKeyName(e.target.value)}
                />
              </div>

              <Button type="submit" className="w-full" disabled={submitting}>
                <Plus className="mr-1.5 h-4 w-4" />
                {submitting ? "Creating…" : "Create Team"}
              </Button>
            </form>
          </CardContent>
        </Card>

        <div className="space-y-6 lg:col-span-2">
          <Card>
            <CardHeader>
              <CardTitle>Registered Teams</CardTitle>
              <CardDescription>Select a team to inspect metadata or manage API keys.</CardDescription>
            </CardHeader>
            <CardContent>
              {loading ? (
                <p className="py-6 text-center text-sm text-muted-foreground">Loading teams…</p>
              ) : teams.length === 0 ? (
                <EmptyState
                  icon={Users}
                  title="No teams created yet"
                  description="Use the form on the left to register your first product team and generate its API key."
                />
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead className="border-b text-xs uppercase text-muted-foreground">
                      <tr>
                        <th className="py-2 pr-4 font-medium">Team</th>
                        <th className="py-2 pr-4 font-medium">Default Provider</th>
                        <th className="py-2 pr-4 font-medium">RPM</th>
                        <th className="py-2 pr-4 font-medium">Active Keys</th>
                        <th className="py-2 font-medium">Status</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y">
                      {teams.map((team) => {
                        const isSelected = selectedTeam?.id === team.id;
                        return (
                          <tr
                            key={team.id}
                            onClick={() => handleSelectTeam(team)}
                            className={`cursor-pointer transition-colors hover:bg-muted/50 ${
                              isSelected ? "bg-primary/5" : ""
                            }`}
                          >
                            <td className="py-3 pr-4">
                              <p className="font-medium">{team.name}</p>
                              <p className="font-mono text-xs text-muted-foreground">{team.slug}</p>
                            </td>
                            <td className="py-3 pr-4 capitalize">
                              {team.policy?.default_provider ?? "—"}
                            </td>
                            <td className="py-3 pr-4">{team.policy?.rpm_limit ?? "—"}</td>
                            <td className="py-3 pr-4">{team.active_key_count}</td>
                            <td className="py-3">
                              <Badge variant={team.status === "active" ? "success" : "outline"}>
                                {team.status}
                              </Badge>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </CardContent>
          </Card>

          {selectedTeam ? (
            <Card>
              <CardHeader>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <CardTitle className="flex items-center gap-2">
                      <KeyRound className="h-4 w-4" />
                      API Keys — {selectedTeam.name}
                    </CardTitle>
                    <CardDescription>
                      Metadata only. Key hashes and plaintext secrets are never returned.
                    </CardDescription>
                  </div>
                  <form
                    onSubmit={(e) => void handleCreateKey(e)}
                    className="flex items-center gap-2"
                  >
                    <Input
                      placeholder="New key label (e.g. prod)"
                      value={newKeyName}
                      onChange={(e) => setNewKeyName(e.target.value)}
                      className="h-8 w-44 text-xs"
                    />
                    <Button type="submit" size="sm" disabled={creatingKey || !newKeyName.trim()}>
                      <Plus className="mr-1 h-3.5 w-3.5" />
                      Generate
                    </Button>
                  </form>
                </div>
              </CardHeader>
              <CardContent>
                {keys.length === 0 ? (
                  <p className="py-4 text-sm text-muted-foreground">No API keys found.</p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-sm">
                      <thead className="border-b text-xs uppercase text-muted-foreground">
                        <tr>
                          <th className="py-2 pr-4 font-medium">Name</th>
                          <th className="py-2 pr-4 font-medium">Prefix</th>
                          <th className="py-2 pr-4 font-medium">Status</th>
                          <th className="py-2 pr-4 font-medium">Last Used</th>
                          <th className="py-2 text-right font-medium">Action</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y">
                        {keys.map((key) => (
                          <tr key={key.id}>
                            <td className="py-2.5 pr-4 font-medium">{key.name}</td>
                            <td className="py-2.5 pr-4 font-mono text-xs">{key.key_prefix}…</td>
                            <td className="py-2.5 pr-4">
                              <Badge variant={key.is_active ? "success" : "destructive"}>
                                {key.is_active ? "Active" : "Revoked"}
                              </Badge>
                            </td>
                            <td className="py-2.5 pr-4 text-xs text-muted-foreground">
                              {key.last_used_at
                                ? new Date(key.last_used_at).toLocaleString()
                                : "Never"}
                            </td>
                            <td className="py-2.5 text-right">
                              {key.is_active ? (
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  onClick={() => void handleRevokeKey(key.id)}
                                  className="text-destructive hover:text-destructive"
                                >
                                  <Trash2 className="mr-1 h-3.5 w-3.5" />
                                  Revoke
                                </Button>
                              ) : (
                                <span className="text-xs text-muted-foreground">Revoked</span>
                              )}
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
      </div>
    </div>
  );
}
