"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import {
  CheckCircle2,
  FileCode2,
  History,
  Plus,
  RefreshCw,
  Rocket,
  RotateCcw,
  Search,
} from "lucide-react";
import {
  createPrompt,
  createPromptVersion,
  getPrompt,
  listPrompts,
  listTeams,
  promotePromptVersion,
  type PromptDetail,
  type PromptSummary,
  type PromptVersion,
  type Team,
} from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const VAR_REGEX = /\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}/g;

function extractVars(template: string): string[] {
  const found = new Set<string>();
  for (const match of template.matchAll(VAR_REGEX)) {
    if (match[1]) found.add(match[1]);
  }
  return Array.from(found);
}

function statusBadgeVariant(status: string): "success" | "secondary" | "outline" {
  if (status === "promoted") return "success";
  if (status === "archived") return "outline";
  return "secondary";
}

export default function PromptsPage() {
  const [teams, setTeams] = useState<Team[]>([]);
  const [selectedTeamId, setSelectedTeamId] = useState<string>("");
  const [prompts, setPrompts] = useState<PromptSummary[]>([]);
  const [selectedPrompt, setSelectedPrompt] = useState<PromptDetail | null>(null);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [loadingPrompts, setLoadingPrompts] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  // Create prompt state
  const [showCreate, setShowCreate] = useState(false);
  const [newName, setNewName] = useState("");
  const [newDescription, setNewDescription] = useState("");
  const [newTags, setNewTags] = useState("");
  const [newTemplate, setNewTemplate] = useState("");
  const [newCommit, setNewCommit] = useState("Initial version");
  const [creating, setCreating] = useState(false);

  // New version editor state
  const [editTemplate, setEditTemplate] = useState("");
  const [editCommit, setEditCommit] = useState("");
  const [savingVersion, setSavingVersion] = useState(false);

  // Promotion confirmation state
  const [actor, setActor] = useState("");
  const [confirmPromote, setConfirmPromote] = useState<PromptVersion | null>(null);
  const [promoting, setPromoting] = useState(false);

  const loadTeams = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await listTeams();
      setTeams(data);
      if (data.length > 0) {
        setSelectedTeamId((prev) => prev || data[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load teams.");
    } finally {
      setLoading(false);
    }
  }, []);

  const loadPrompts = useCallback(async (teamId: string, q?: string) => {
    if (!teamId) return;
    setLoadingPrompts(true);
    setError(null);
    try {
      const data = await listPrompts(teamId, q?.trim() ? { search: q.trim() } : undefined);
      setPrompts(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load prompts.");
    } finally {
      setLoadingPrompts(false);
    }
  }, []);

  useEffect(() => {
    void loadTeams();
  }, [loadTeams]);

  useEffect(() => {
    if (selectedTeamId) {
      setSelectedPrompt(null);
      setConfirmPromote(null);
      void loadPrompts(selectedTeamId, search);
    }
  }, [selectedTeamId, search, loadPrompts]);

  const handleSelectPrompt = async (promptId: string) => {
    if (!selectedTeamId) return;
    setError(null);
    setSuccess(null);
    setConfirmPromote(null);
    try {
      const detail = await getPrompt(selectedTeamId, promptId);
      setSelectedPrompt(detail);
      const latest = detail.versions[0];
      setEditTemplate(latest ? latest.template : "");
      setEditCommit("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load prompt detail.");
    }
  };

  const detectedCreateVars = useMemo(() => extractVars(newTemplate), [newTemplate]);
  const detectedEditVars = useMemo(() => extractVars(editTemplate), [editTemplate]);

  const handleCreatePrompt = async (event: FormEvent) => {
    event.preventDefault();
    if (!selectedTeamId) return;
    setCreating(true);
    setError(null);
    setSuccess(null);
    try {
      const detail = await createPrompt(selectedTeamId, {
        name: newName.trim(),
        description: newDescription.trim(),
        tags: newTags
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean),
        template: newTemplate,
        required_variables: detectedCreateVars,
        commit_message: newCommit.trim() || "Initial version",
      });
      setShowCreate(false);
      setNewName("");
      setNewDescription("");
      setNewTags("");
      setNewTemplate("");
      setNewCommit("Initial version");
      setSelectedPrompt(detail);
      setEditTemplate(detail.versions[0]?.template ?? "");
      setSuccess(`Created prompt '${detail.name}' (v1 draft).`);
      await loadPrompts(selectedTeamId, search);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create prompt.");
    } finally {
      setCreating(false);
    }
  };

  const handleCreateVersion = async (event: FormEvent) => {
    event.preventDefault();
    if (!selectedTeamId || !selectedPrompt) return;
    setSavingVersion(true);
    setError(null);
    setSuccess(null);
    try {
      const ver = await createPromptVersion(selectedTeamId, selectedPrompt.id, {
        template: editTemplate,
        required_variables: detectedEditVars,
        commit_message: editCommit.trim() || "Updated template",
      });
      setEditCommit("");
      setSuccess(`Created immutable version v${ver.version_number} (draft).`);
      const refreshed = await getPrompt(selectedTeamId, selectedPrompt.id);
      setSelectedPrompt(refreshed);
      await loadPrompts(selectedTeamId, search);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create prompt version.");
    } finally {
      setSavingVersion(false);
    }
  };

  const handleConfirmPromote = async () => {
    if (!selectedTeamId || !selectedPrompt || !confirmPromote) return;
    setPromoting(true);
    setError(null);
    setSuccess(null);
    try {
      const updated = await promotePromptVersion(
        selectedTeamId,
        selectedPrompt.id,
        confirmPromote.version_number,
        actor || undefined
      );
      setSelectedPrompt(updated);
      setConfirmPromote(null);
      setSuccess(
        `Version v${confirmPromote.version_number} is now promoted for '${updated.name}' without restarting services.`
      );
      await loadPrompts(selectedTeamId, search);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to promote prompt version.");
    } finally {
      setPromoting(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Prompt Registry</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Team-isolated versioned prompt templates with immutable history, variable validation,
            and zero-restart promotion or rollback.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => void loadPrompts(selectedTeamId, search)}
            disabled={loadingPrompts || !selectedTeamId}
          >
            <RefreshCw className={`mr-2 h-3.5 w-3.5 ${loadingPrompts ? "animate-spin" : ""}`} />
            Refresh
          </Button>
          <Button
            size="sm"
            onClick={() => setShowCreate((prev) => !prev)}
            disabled={!selectedTeamId}
          >
            <Plus className="mr-2 h-3.5 w-3.5" />
            New Prompt
          </Button>
        </div>
      </div>

      {error ? (
        <Card className="border-red-200 bg-red-50">
          <CardContent className="py-3 text-sm text-red-800">{error}</CardContent>
        </Card>
      ) : null}

      {success ? (
        <Card className="border-emerald-200 bg-emerald-50">
          <CardContent className="flex items-center gap-2 py-3 text-sm text-emerald-900">
            <CheckCircle2 className="h-4 w-4 shrink-0" />
            {success}
          </CardContent>
        </Card>
      ) : null}

      {loading ? (
        <p className="py-8 text-center text-sm text-muted-foreground">Loading teams…</p>
      ) : teams.length === 0 ? (
        <EmptyState
          icon={FileCode2}
          title="No teams available"
          description="Create a team under Teams & Keys before registering versioned prompts."
        />
      ) : (
        <>
          <div className="flex flex-wrap items-end gap-3">
            <div className="w-64 space-y-1.5">
              <Label htmlFor="prompt-team">Team</Label>
              <select
                id="prompt-team"
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                value={selectedTeamId}
                onChange={(e) => setSelectedTeamId(e.target.value)}
              >
                {teams.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name} ({t.slug})
                  </option>
                ))}
              </select>
            </div>
            <div className="relative w-72 space-y-1.5">
              <Label htmlFor="prompt-search">Search</Label>
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
                <Input
                  id="prompt-search"
                  className="pl-8"
                  placeholder="Search by name or description…"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </div>
            </div>
            <div className="w-56 space-y-1.5">
              <Label htmlFor="prompt-actor">Actor (for promotion log)</Label>
              <Input
                id="prompt-actor"
                placeholder="e.g. lead@team.internal"
                value={actor}
                onChange={(e) => setActor(e.target.value)}
              />
            </div>
          </div>

          {showCreate ? (
            <Card>
              <CardHeader>
                <CardTitle className="text-base">Create Prompt (v1)</CardTitle>
                <CardDescription>
                  Use <code>{"{{variable_name}}"}</code> placeholders. Published versions are
                  immutable.
                </CardDescription>
              </CardHeader>
              <CardContent>
                <form onSubmit={(e) => void handleCreatePrompt(e)} className="space-y-4">
                  <div className="grid gap-4 md:grid-cols-3">
                    <div className="space-y-1.5">
                      <Label htmlFor="new-prompt-name">Name</Label>
                      <Input
                        id="new-prompt-name"
                        required
                        placeholder="support-reply"
                        value={newName}
                        onChange={(e) => setNewName(e.target.value)}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="new-prompt-desc">Description</Label>
                      <Input
                        id="new-prompt-desc"
                        placeholder="Customer support assistant system prompt"
                        value={newDescription}
                        onChange={(e) => setNewDescription(e.target.value)}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="new-prompt-tags">Tags (comma-separated)</Label>
                      <Input
                        id="new-prompt-tags"
                        placeholder="support, prod"
                        value={newTags}
                        onChange={(e) => setNewTags(e.target.value)}
                      />
                    </div>
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="new-prompt-template">Template</Label>
                    <textarea
                      id="new-prompt-template"
                      required
                      rows={5}
                      className="flex w-full rounded-md border border-input bg-background px-3 py-2 font-mono text-xs"
                      placeholder="You are a concise assistant for {{company_name}}. Respond in {{tone}} tone."
                      value={newTemplate}
                      onChange={(e) => setNewTemplate(e.target.value)}
                    />
                    <p className="text-xs text-muted-foreground">
                      Detected required variables:{" "}
                      {detectedCreateVars.length > 0 ? (
                        detectedCreateVars.map((v) => (
                          <Badge key={v} variant="outline" className="mr-1 font-mono text-[10px]">
                            {v}
                          </Badge>
                        ))
                      ) : (
                        <span>none</span>
                      )}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-end justify-between gap-3">
                    <div className="w-72 space-y-1.5">
                      <Label htmlFor="new-prompt-commit">Commit message</Label>
                      <Input
                        id="new-prompt-commit"
                        value={newCommit}
                        onChange={(e) => setNewCommit(e.target.value)}
                      />
                    </div>
                    <div className="flex gap-2">
                      <Button type="button" variant="outline" onClick={() => setShowCreate(false)}>
                        Cancel
                      </Button>
                      <Button type="submit" disabled={creating}>
                        {creating ? "Creating…" : "Create Prompt"}
                      </Button>
                    </div>
                  </div>
                </form>
              </CardContent>
            </Card>
          ) : null}

          <div className="grid gap-6 lg:grid-cols-12">
            <Card className="lg:col-span-4">
              <CardHeader>
                <CardTitle className="text-base">Prompts ({prompts.length})</CardTitle>
                <CardDescription>Select a prompt to inspect or create a new version.</CardDescription>
              </CardHeader>
              <CardContent className="space-y-2">
                {loadingPrompts ? (
                  <p className="py-4 text-sm text-muted-foreground">Loading prompts…</p>
                ) : prompts.length === 0 ? (
                  <p className="py-4 text-sm text-muted-foreground">
                    No prompts registered for this team yet.
                  </p>
                ) : (
                  prompts.map((p) => {
                    const active = selectedPrompt?.id === p.id;
                    return (
                      <button
                        key={p.id}
                        type="button"
                        onClick={() => void handleSelectPrompt(p.id)}
                        className={`w-full rounded-md border p-3 text-left transition-colors ${
                          active ? "border-primary bg-primary/5" : "hover:bg-accent/60"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate font-mono text-sm font-medium">{p.name}</span>
                          {p.promoted_version_number ? (
                            <Badge variant="success" className="text-[10px]">
                              prod v{p.promoted_version_number}
                            </Badge>
                          ) : (
                            <Badge variant="secondary" className="text-[10px]">
                              draft
                            </Badge>
                          )}
                        </div>
                        {p.description ? (
                          <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">
                            {p.description}
                          </p>
                        ) : null}
                        <p className="mt-1.5 text-[11px] text-muted-foreground">
                          {p.version_count} version{p.version_count === 1 ? "" : "s"} · latest v
                          {p.latest_version_number}
                        </p>
                      </button>
                    );
                  })
                )}
              </CardContent>
            </Card>

            <div className="space-y-6 lg:col-span-8">
              {!selectedPrompt ? (
                <Card>
                  <CardContent className="py-12 text-center text-sm text-muted-foreground">
                    Select a prompt on the left or create a new prompt to manage immutable versions.
                  </CardContent>
                </Card>
              ) : (
                <>
                  <Card>
                    <CardHeader>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <CardTitle className="font-mono text-lg">{selectedPrompt.name}</CardTitle>
                          <CardDescription>
                            {selectedPrompt.description || "No description provided."}
                          </CardDescription>
                        </div>
                        {selectedPrompt.promoted_version_number ? (
                          <Badge variant="success">
                            Promoted: v{selectedPrompt.promoted_version_number}
                          </Badge>
                        ) : (
                          <Badge variant="secondary">No promoted version</Badge>
                        )}
                      </div>
                    </CardHeader>
                    <CardContent>
                      <form onSubmit={(e) => void handleCreateVersion(e)} className="space-y-3">
                        <Label htmlFor="edit-template">
                          New Immutable Version (creates v{selectedPrompt.latest_version_number + 1}
                          )
                        </Label>
                        <textarea
                          id="edit-template"
                          required
                          rows={6}
                          className="flex w-full rounded-md border border-input bg-background px-3 py-2 font-mono text-xs"
                          value={editTemplate}
                          onChange={(e) => setEditTemplate(e.target.value)}
                        />
                        <p className="text-xs text-muted-foreground">
                          Required variables:{" "}
                          {detectedEditVars.length > 0 ? (
                            detectedEditVars.map((v) => (
                              <Badge
                                key={v}
                                variant="outline"
                                className="mr-1 font-mono text-[10px]"
                              >
                                {v}
                              </Badge>
                            ))
                          ) : (
                            <span>none</span>
                          )}
                        </p>
                        <div className="flex flex-wrap items-center justify-between gap-3">
                          <Input
                            className="max-w-sm"
                            placeholder="Commit message for new version…"
                            value={editCommit}
                            onChange={(e) => setEditCommit(e.target.value)}
                          />
                          <Button type="submit" disabled={savingVersion}>
                            {savingVersion
                              ? "Saving…"
                              : `Save as v${selectedPrompt.latest_version_number + 1}`}
                          </Button>
                        </div>
                      </form>
                    </CardContent>
                  </Card>

                  {confirmPromote ? (
                    <Card className="border-amber-300 bg-amber-50">
                      <CardContent className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm text-amber-950">
                        <span>
                          Confirm promoting{" "}
                          <strong className="font-mono">
                            {selectedPrompt.name}:v{confirmPromote.version_number}
                          </strong>{" "}
                          to production? Existing in-flight requests are unaffected.
                        </span>
                        <div className="flex gap-2">
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => setConfirmPromote(null)}
                            disabled={promoting}
                          >
                            Cancel
                          </Button>
                          <Button
                            size="sm"
                            onClick={() => void handleConfirmPromote()}
                            disabled={promoting}
                          >
                            {promoting ? "Promoting…" : "Confirm Promote"}
                          </Button>
                        </div>
                      </CardContent>
                    </Card>
                  ) : null}

                  <Card>
                    <CardHeader>
                      <CardTitle className="flex items-center gap-2 text-base">
                        <History className="h-4 w-4" />
                        Version History (Immutable)
                      </CardTitle>
                    </CardHeader>
                    <CardContent className="space-y-3">
                      {selectedPrompt.versions.map((ver) => {
                        const isPromoted = ver.status === "promoted";
                        const isRollback =
                          !isPromoted &&
                          selectedPrompt.promoted_version_number !== null &&
                          ver.version_number < selectedPrompt.promoted_version_number;
                        return (
                          <div key={ver.id} className="rounded-md border p-3 text-xs">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex items-center gap-2">
                                <span className="font-mono text-sm font-semibold">
                                  v{ver.version_number}
                                </span>
                                <Badge variant={statusBadgeVariant(ver.status)}>{ver.status}</Badge>
                                <span className="text-muted-foreground">{ver.commit_message}</span>
                              </div>
                              <div className="flex items-center gap-2">
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  onClick={() => setEditTemplate(ver.template)}
                                >
                                  Load in Editor
                                </Button>
                                {!isPromoted ? (
                                  <Button
                                    size="sm"
                                    variant={isRollback ? "outline" : "default"}
                                    onClick={() => setConfirmPromote(ver)}
                                  >
                                    {isRollback ? (
                                      <>
                                        <RotateCcw className="mr-1.5 h-3.5 w-3.5" />
                                        Roll Back
                                      </>
                                    ) : (
                                      <>
                                        <Rocket className="mr-1.5 h-3.5 w-3.5" />
                                        Promote
                                      </>
                                    )}
                                  </Button>
                                ) : null}
                              </div>
                            </div>
                            <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap rounded bg-muted p-2 font-mono text-[11px]">
                              {ver.template}
                            </pre>
                            <div className="mt-2 flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
                              <span>
                                Vars:{" "}
                                {ver.required_variables.length > 0
                                  ? ver.required_variables.join(", ")
                                  : "none"}
                              </span>
                              {ver.promoted_at ? (
                                <span>
                                  Promoted {new Date(ver.promoted_at).toLocaleString()}
                                  {ver.promoted_by ? ` by ${ver.promoted_by}` : ""}
                                </span>
                              ) : null}
                            </div>
                          </div>
                        );
                      })}
                    </CardContent>
                  </Card>
                </>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
