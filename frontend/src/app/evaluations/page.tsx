"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import {
  CheckCircle2,
  FlaskConical,
  Play,
  Plus,
  RefreshCw,
  Rocket,
  StopCircle,
  Trash2,
} from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  cancelEvalRun,
  compareEvalRun,
  createDataset,
  createEvalRun,
  deleteDataset,
  getEvalRun,
  getPrompt,
  listDatasets,
  listEvalCases,
  listEvalRuns,
  listPrompts,
  listTeams,
  promotePromptVersion,
  type DatasetSummary,
  type EvalCaseResult,
  type EvalCompareResponse,
  type EvalRunDetail,
  type EvalRunSummary,
  type PromptDetail,
  type Team,
} from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const AVAILABLE_MODELS = [
  "gpt-5.4-mini",
  "gpt-5-nano",
  "gemini-3.5-flash-lite",
  "gemini-2.5-flash-lite",
  "auto",
];

function runStatusVariant(
  status: string
): "success" | "secondary" | "outline" | "destructive" | "warning" {
  if (status === "completed") return "success";
  if (status === "failed") return "destructive";
  if (status === "cancelled") return "outline";
  if (status === "running") return "warning";
  return "secondary";
}

const SAMPLE_DATASET_CASES = JSON.stringify(
  [
    {
      input_messages: [{ role: "user", content: "Summarize refund eligibility in one sentence." }],
      variables: { company_name: "Tomato" },
      expected_properties: { contains: ["refund"], min_chars: 10 },
      category: "refunds",
    },
  ],
  null,
  2
);

export default function EvaluationsPage() {
  const [teams, setTeams] = useState<Team[]>([]);
  const [selectedTeamId, setSelectedTeamId] = useState("");
  const [datasets, setDatasets] = useState<DatasetSummary[]>([]);
  const [prompts, setPrompts] = useState<PromptDetail[]>([]);
  const [runs, setRuns] = useState<EvalRunSummary[]>([]);
  const [selectedRun, setSelectedRun] = useState<EvalRunDetail | null>(null);
  const [compareData, setCompareData] = useState<EvalCompareResponse | null>(null);
  const [cases, setCases] = useState<EvalCaseResult[]>([]);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  // Create dataset form
  const [showCreateDataset, setShowCreateDataset] = useState(false);
  const [dsName, setDsName] = useState("");
  const [dsDesc, setDsDesc] = useState("");
  const [dsCasesJson, setDsCasesJson] = useState(SAMPLE_DATASET_CASES);
  const [creatingDataset, setCreatingDataset] = useState(false);

  // Start eval form
  const [evalDatasetId, setEvalDatasetId] = useState("");
  const [selectedVersionIds, setSelectedVersionIds] = useState<string[]>([]);
  const [selectedModels, setSelectedModels] = useState<string[]>([
    "gpt-5.4-mini",
    "gemini-3.5-flash-lite",
  ]);
  const [customModel, setCustomModel] = useState("");
  const [evalApiKey, setEvalApiKey] = useState(""); // Ephemeral in-memory only.
  const [startingRun, setStartingRun] = useState(false);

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

  const loadTeamResources = useCallback(async (teamId: string) => {
    if (!teamId) return;
    setError(null);
    try {
      const [dsList, pList, rList] = await Promise.all([
        listDatasets(teamId),
        listPrompts(teamId),
        listEvalRuns(teamId),
      ]);
      setDatasets(dsList);
      setRuns(rList);
      if (dsList.length > 0) {
        setEvalDatasetId((prev) => (dsList.some((d) => d.id === prev) ? prev : dsList[0].id));
      } else {
        setEvalDatasetId("");
      }
      const promptDetails = await Promise.all(pList.map((p) => getPrompt(teamId, p.id)));
      setPrompts(promptDetails);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load evaluation resources.");
    }
  }, []);

  const loadRunDetail = useCallback(async (teamId: string, runId: string) => {
    try {
      const [detail, cmp, caseRows] = await Promise.all([
        getEvalRun(teamId, runId),
        compareEvalRun(teamId, runId),
        listEvalCases(teamId, runId),
      ]);
      setSelectedRun(detail);
      setCompareData(cmp);
      setCases(caseRows);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load evaluation run details.");
    }
  }, []);

  useEffect(() => {
    void loadTeams();
  }, [loadTeams]);

  useEffect(() => {
    if (selectedTeamId) {
      setSelectedRun(null);
      setCompareData(null);
      setCases([]);
      setSelectedVersionIds([]);
      void loadTeamResources(selectedTeamId);
    }
  }, [selectedTeamId, loadTeamResources]);

  // Poll active runs automatically.
  useEffect(() => {
    const hasActive =
      runs.some((r) => r.status === "queued" || r.status === "running") ||
      selectedRun?.status === "queued" ||
      selectedRun?.status === "running";
    if (!hasActive || !selectedTeamId) return;
    const id = setInterval(() => {
      void listEvalRuns(selectedTeamId).then(setRuns).catch(() => {});
      if (selectedRun && (selectedRun.status === "queued" || selectedRun.status === "running")) {
        void loadRunDetail(selectedTeamId, selectedRun.id);
      }
    }, 2500);
    return () => clearInterval(id);
  }, [runs, selectedRun, selectedTeamId, loadRunDetail]);

  const versionLookup = useMemo(() => {
    const map = new Map<string, { promptId: string; promptName: string; versionNumber: number }>();
    for (const p of prompts) {
      for (const v of p.versions) {
        map.set(v.id, { promptId: p.id, promptName: p.name, versionNumber: v.version_number });
      }
    }
    return map;
  }, [prompts]);

  const toggleModel = (model: string) => {
    setSelectedModels((prev) =>
      prev.includes(model) ? prev.filter((m) => m !== model) : [...prev, model]
    );
  };

  const addCustomModel = () => {
    const cleaned = customModel.trim();
    if (!cleaned) return;
    if (!selectedModels.includes(cleaned)) {
      setSelectedModels((prev) => [...prev, cleaned]);
    }
    setCustomModel("");
  };

  const toggleVersion = (versionId: string) => {
    setSelectedVersionIds((prev) =>
      prev.includes(versionId) ? prev.filter((v) => v !== versionId) : [...prev, versionId]
    );
  };

  const handleCreateDataset = async (event: FormEvent) => {
    event.preventDefault();
    if (!selectedTeamId) return;
    setCreatingDataset(true);
    setError(null);
    setSuccess(null);
    try {
      const parsed = JSON.parse(dsCasesJson);
      if (!Array.isArray(parsed) || parsed.length === 0) {
        throw new Error("Dataset cases must be a non-empty JSON array.");
      }
      const created = await createDataset(selectedTeamId, {
        name: dsName.trim(),
        description: dsDesc.trim(),
        cases: parsed,
      });
      setShowCreateDataset(false);
      setDsName("");
      setDsDesc("");
      setSuccess(`Created dataset '${created.name}' with ${created.case_count} case(s).`);
      await loadTeamResources(selectedTeamId);
      setEvalDatasetId(created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create dataset.");
    } finally {
      setCreatingDataset(false);
    }
  };

  const handleDeleteDataset = async (datasetId: string) => {
    if (!selectedTeamId) return;
    setError(null);
    try {
      await deleteDataset(selectedTeamId, datasetId);
      setSuccess("Dataset deleted. Historical evaluation snapshots are preserved.");
      await loadTeamResources(selectedTeamId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete dataset.");
    }
  };

  const handleStartEval = async (event: FormEvent) => {
    event.preventDefault();
    if (!selectedTeamId || !evalDatasetId) return;
    if (selectedModels.length < 2) {
      setError("Select at least two distinct models to compare.");
      return;
    }
    if (!evalApiKey.trim()) {
      setError("Provide a team API key for Gateway execution (kept in memory only).");
      return;
    }
    setStartingRun(true);
    setError(null);
    setSuccess(null);
    try {
      const run = await createEvalRun(
        selectedTeamId,
        {
          dataset_id: evalDatasetId,
          prompt_version_ids: selectedVersionIds,
          models: selectedModels,
        },
        evalApiKey
      );
      setSuccess(`Evaluation run queued (${run.total_tasks} tasks via Gateway).`);
      setEvalApiKey(""); // Clear immediately from state after dispatch.
      await loadTeamResources(selectedTeamId);
      await loadRunDetail(selectedTeamId, run.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start evaluation.");
    } finally {
      setStartingRun(false);
    }
  };

  const handleCancelRun = async (runId: string) => {
    if (!selectedTeamId) return;
    try {
      await cancelEvalRun(selectedTeamId, runId);
      await loadTeamResources(selectedTeamId);
      await loadRunDetail(selectedTeamId, runId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to cancel evaluation.");
    }
  };

  const handlePromoteFromEval = async (promptVersionId: string) => {
    const info = versionLookup.get(promptVersionId);
    if (!selectedTeamId || !info) return;
    setError(null);
    setSuccess(null);
    try {
      await promotePromptVersion(selectedTeamId, info.promptId, info.versionNumber);
      setSuccess(
        `Promoted ${info.promptName}:v${info.versionNumber} directly from evaluation results.`
      );
      await loadTeamResources(selectedTeamId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to promote prompt version.");
    }
  };

  const chartData = useMemo(() => {
    if (!compareData) return [];
    return compareData.combinations.map((c) => ({
      label: `${c.prompt_label} / ${c.model}`,
      accuracyPct: c.accuracy_score !== null ? Math.round(c.accuracy_score * 100) : 0,
      avgLatencyMs: c.avg_latency_ms !== null ? Math.round(c.avg_latency_ms) : 0,
    }));
  }, [compareData]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Evaluations</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Compare prompt versions and models on team-isolated datasets. Every evaluation executes
            through the real Gateway with M3 budgets and M5 guardrails enforced.
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => void loadTeamResources(selectedTeamId)}
            disabled={!selectedTeamId}
          >
            <RefreshCw className="mr-2 h-3.5 w-3.5" />
            Refresh
          </Button>
          <Button
            size="sm"
            onClick={() => setShowCreateDataset((v) => !v)}
            disabled={!selectedTeamId}
          >
            <Plus className="mr-2 h-3.5 w-3.5" />
            New Dataset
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
          icon={FlaskConical}
          title="No teams available"
          description="Create a team under Teams & Keys before creating datasets or running evaluations."
        />
      ) : (
        <>
          <div className="w-72 space-y-1.5">
            <Label htmlFor="eval-team">Team</Label>
            <select
              id="eval-team"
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

          {showCreateDataset ? (
            <Card>
              <CardHeader>
                <CardTitle className="text-base">Create Evaluation Dataset</CardTitle>
                <CardDescription>
                  Supply test cases as JSON. Supports deterministic checks (<code>expected_answer</code>,{" "}
                  <code>expected_properties</code>) and heuristic <code>rubric</code> notes.
                </CardDescription>
              </CardHeader>
              <CardContent>
                <form onSubmit={(e) => void handleCreateDataset(e)} className="space-y-4">
                  <div className="grid gap-4 md:grid-cols-2">
                    <div className="space-y-1.5">
                      <Label htmlFor="ds-name">Dataset Name</Label>
                      <Input
                        id="ds-name"
                        required
                        placeholder="refund-smoke-v1"
                        value={dsName}
                        onChange={(e) => setDsName(e.target.value)}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="ds-desc">Description</Label>
                      <Input
                        id="ds-desc"
                        placeholder="Core refund policy evaluation cases"
                        value={dsDesc}
                        onChange={(e) => setDsDesc(e.target.value)}
                      />
                    </div>
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="ds-cases">Cases (JSON array)</Label>
                    <textarea
                      id="ds-cases"
                      required
                      rows={8}
                      className="flex w-full rounded-md border border-input bg-background px-3 py-2 font-mono text-xs"
                      value={dsCasesJson}
                      onChange={(e) => setDsCasesJson(e.target.value)}
                    />
                  </div>
                  <div className="flex justify-end gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      onClick={() => setShowCreateDataset(false)}
                    >
                      Cancel
                    </Button>
                    <Button type="submit" disabled={creatingDataset}>
                      {creatingDataset ? "Creating…" : "Create Dataset"}
                    </Button>
                  </div>
                </form>
              </CardContent>
            </Card>
          ) : null}

          <div className="grid gap-6 lg:grid-cols-12">
            <Card className="lg:col-span-5">
              <CardHeader>
                <CardTitle className="text-base">Start Evaluation Run</CardTitle>
                <CardDescription>
                  Select a dataset, optional prompt versions, and at least two models.
                </CardDescription>
              </CardHeader>
              <CardContent>
                <form onSubmit={(e) => void handleStartEval(e)} className="space-y-4">
                  <div className="space-y-1.5">
                    <Label htmlFor="eval-dataset">Dataset</Label>
                    <select
                      id="eval-dataset"
                      className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                      value={evalDatasetId}
                      onChange={(e) => setEvalDatasetId(e.target.value)}
                    >
                      {datasets.length === 0 ? (
                        <option value="">No datasets yet</option>
                      ) : (
                        datasets.map((d) => (
                          <option key={d.id} value={d.id}>
                            {d.name} (v{d.version}, {d.case_count} cases)
                          </option>
                        ))
                      )}
                    </select>
                  </div>

                  <div className="space-y-1.5">
                    <Label>Prompt Versions (optional)</Label>
                    <div className="max-h-36 space-y-1 overflow-auto rounded-md border p-2 text-xs">
                      {prompts.length === 0 ? (
                        <p className="text-muted-foreground">
                          No registered prompts. Run will evaluate raw dataset messages.
                        </p>
                      ) : (
                        prompts.flatMap((p) =>
                          p.versions.map((v) => (
                            <label key={v.id} className="flex items-center gap-2">
                              <input
                                type="checkbox"
                                checked={selectedVersionIds.includes(v.id)}
                                onChange={() => toggleVersion(v.id)}
                              />
                              <span className="font-mono">
                                {p.name}:v{v.version_number}
                              </span>
                              <Badge variant="outline" className="text-[10px]">
                                {v.status}
                              </Badge>
                            </label>
                          ))
                        )
                      )}
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <Label>Models (select at least 2)</Label>
                    <div className="flex flex-wrap gap-2">
                      {Array.from(new Set([...AVAILABLE_MODELS, ...selectedModels])).map((m) => (
                        <label
                          key={m}
                          className="flex cursor-pointer items-center gap-1.5 rounded border px-2 py-1 text-xs"
                        >
                          <input
                            type="checkbox"
                            checked={selectedModels.includes(m)}
                            onChange={() => toggleModel(m)}
                          />
                          <span className="font-mono">{m}</span>
                        </label>
                      ))}
                    </div>
                    <div className="flex gap-2 pt-1">
                      <Input
                        placeholder="Add custom model…"
                        value={customModel}
                        onChange={(e) => setCustomModel(e.target.value)}
                      />
                      <Button type="button" variant="outline" size="sm" onClick={addCustomModel}>
                        Add
                      </Button>
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <Label htmlFor="eval-api-key">Team API Key (ephemeral, never stored)</Label>
                    <Input
                      id="eval-api-key"
                      type="password"
                      autoComplete="off"
                      placeholder="tm_live_…"
                      value={evalApiKey}
                      onChange={(e) => setEvalApiKey(e.target.value)}
                    />
                  </div>

                  <Button
                    type="submit"
                    className="w-full"
                    disabled={startingRun || !evalDatasetId || selectedModels.length < 2}
                  >
                    <Play className="mr-2 h-3.5 w-3.5" />
                    {startingRun ? "Queuing…" : "Start Evaluation"}
                  </Button>
                </form>
              </CardContent>
            </Card>

            <div className="space-y-6 lg:col-span-7">
              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Datasets ({datasets.length})</CardTitle>
                </CardHeader>
                <CardContent className="space-y-2">
                  {datasets.length === 0 ? (
                    <p className="text-sm text-muted-foreground">No datasets created yet.</p>
                  ) : (
                    datasets.map((d) => (
                      <div
                        key={d.id}
                        className="flex items-center justify-between gap-2 rounded-md border p-2.5 text-xs"
                      >
                        <div>
                          <p className="font-medium">{d.name}</p>
                          <p className="text-muted-foreground">
                            v{d.version} · {d.case_count} cases · {d.category}
                          </p>
                        </div>
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => void handleDeleteDataset(d.id)}
                          aria-label={`Delete dataset ${d.name}`}
                        >
                          <Trash2 className="h-3.5 w-3.5 text-red-600" />
                        </Button>
                      </div>
                    ))
                  )}
                </CardContent>
              </Card>

              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Evaluation Runs ({runs.length})</CardTitle>
                </CardHeader>
                <CardContent className="space-y-2">
                  {runs.length === 0 ? (
                    <p className="text-sm text-muted-foreground">
                      No evaluation runs yet. Start one on the left to generate real metrics.
                    </p>
                  ) : (
                    runs.map((r) => (
                      <div
                        key={r.id}
                        className={`flex flex-wrap items-center justify-between gap-2 rounded-md border p-3 text-xs ${
                          selectedRun?.id === r.id ? "border-primary bg-primary/5" : ""
                        }`}
                      >
                        <button
                          type="button"
                          onClick={() => void loadRunDetail(selectedTeamId, r.id)}
                          className="flex-1 text-left"
                        >
                          <div className="flex items-center gap-2">
                            <span className="font-medium">
                              {r.dataset_name} (v{r.dataset_version})
                            </span>
                            <Badge variant={runStatusVariant(r.status)}>{r.status}</Badge>
                          </div>
                          <p className="mt-1 text-muted-foreground">
                            {r.completed_tasks}/{r.total_tasks} tasks · {r.failed_tasks} errors ·{" "}
                            {r.models.join(", ")}
                          </p>
                        </button>
                        {r.status === "queued" || r.status === "running" ? (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => void handleCancelRun(r.id)}
                          >
                            <StopCircle className="mr-1.5 h-3.5 w-3.5" />
                            Cancel
                          </Button>
                        ) : null}
                      </div>
                    ))
                  )}
                </CardContent>
              </Card>
            </div>
          </div>

          {selectedRun && compareData ? (
            <div className="space-y-6">
              <Card>
                <CardHeader>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <CardTitle className="text-base">
                        Comparison: {compareData.dataset_name} (v{compareData.dataset_version})
                      </CardTitle>
                      <CardDescription>
                        Scoring methods are labeled explicitly. Unconfigured model pricing is shown
                        as <code>unconfigured</code>, never as confirmed zero cost.
                      </CardDescription>
                    </div>
                    <Badge variant={runStatusVariant(selectedRun.status)}>
                      {selectedRun.status}
                    </Badge>
                  </div>
                </CardHeader>
                <CardContent className="space-y-5">
                  {compareData.tradeoff_summary.length > 0 ? (
                    <div className="rounded-md bg-muted/60 p-3 text-xs">
                      <p className="font-medium">Trade-off Summary (manual promotion only)</p>
                      <ul className="mt-1 list-disc space-y-0.5 pl-4 text-muted-foreground">
                        {compareData.tradeoff_summary.map((line, i) => (
                          <li key={i}>{line}</li>
                        ))}
                      </ul>
                    </div>
                  ) : null}

                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead>
                        <tr className="border-b text-muted-foreground">
                          <th className="py-2 pr-3">Prompt</th>
                          <th className="py-2 pr-3">Model</th>
                          <th className="py-2 pr-3">Method</th>
                          <th className="py-2 pr-3">Accuracy</th>
                          <th className="py-2 pr-3">Pass / Fail / Err</th>
                          <th className="py-2 pr-3">Avg / p50 / p95 ms</th>
                          <th className="py-2 pr-3">Tokens</th>
                          <th className="py-2 pr-3">Cost (INR)</th>
                          <th className="py-2">Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {compareData.combinations.map((c) => (
                          <tr key={c.id} className="border-b">
                            <td className="py-2 pr-3 font-mono">{c.prompt_label}</td>
                            <td className="py-2 pr-3 font-mono">{c.model}</td>
                            <td className="py-2 pr-3">
                              <Badge variant="outline" className="text-[10px]">
                                {c.scoring_method}
                              </Badge>
                            </td>
                            <td className="py-2 pr-3 font-medium">
                              {c.accuracy_score !== null
                                ? `${(c.accuracy_score * 100).toFixed(1)}%`
                                : "n/a"}
                            </td>
                            <td className="py-2 pr-3">
                              {c.passed_cases} / {c.failed_cases} / {c.error_cases}
                            </td>
                            <td className="py-2 pr-3">
                              {c.avg_latency_ms ?? "—"} / {c.p50_latency_ms ?? "—"} /{" "}
                              {c.p95_latency_ms ?? "—"}
                            </td>
                            <td className="py-2 pr-3">
                              {c.total_tokens}{" "}
                              <span className="text-[10px] text-muted-foreground">
                                ({c.usage_source})
                              </span>
                            </td>
                            <td className="py-2 pr-3">
                              {c.estimated_cost_inr !== null ? (
                                <span>
                                  ₹{c.estimated_cost_inr}{" "}
                                  <span className="text-[10px] text-muted-foreground">
                                    ({c.pricing_status})
                                  </span>
                                </span>
                              ) : (
                                <Badge variant="outline" className="text-[10px]">
                                  unconfigured
                                </Badge>
                              )}
                            </td>
                            <td className="py-2">
                              {c.prompt_version_id ? (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() => void handlePromoteFromEval(c.prompt_version_id!)}
                                >
                                  <Rocket className="mr-1 h-3 w-3" />
                                  Promote
                                </Button>
                              ) : (
                                <span className="text-muted-foreground">—</span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>

                  {chartData.length > 0 ? (
                    <div className="h-60 w-full">
                      <ResponsiveContainer width="100%" height="100%">
                        <BarChart data={chartData}>
                          <CartesianGrid strokeDasharray="3 3" />
                          <XAxis dataKey="label" tick={{ fontSize: 11 }} />
                          <YAxis domain={[0, 100]} unit="%" tick={{ fontSize: 11 }} />
                          <Tooltip />
                          <Bar dataKey="accuracyPct" name="Accuracy (%)" fill="#e11d48" />
                        </BarChart>
                      </ResponsiveContainer>
                    </div>
                  ) : null}
                </CardContent>
              </Card>

              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Per-Case Results ({cases.length})</CardTitle>
                </CardHeader>
                <CardContent className="overflow-x-auto">
                  {cases.length === 0 ? (
                    <p className="text-sm text-muted-foreground">No completed cases yet.</p>
                  ) : (
                    <table className="w-full text-left text-xs">
                      <thead>
                        <tr className="border-b text-muted-foreground">
                          <th className="py-2 pr-3">Case</th>
                          <th className="py-2 pr-3">Status</th>
                          <th className="py-2 pr-3">Score</th>
                          <th className="py-2 pr-3">Latency</th>
                          <th className="py-2 pr-3">Tokens</th>
                          <th className="py-2">Preview / Error</th>
                        </tr>
                      </thead>
                      <tbody>
                        {cases.map((row) => (
                          <tr key={row.id} className="border-b align-top">
                            <td className="py-2 pr-3 font-mono">#{row.case_index}</td>
                            <td className="py-2 pr-3">
                              <Badge
                                variant={
                                  row.status === "passed"
                                    ? "success"
                                    : row.status === "error"
                                      ? "destructive"
                                      : "warning"
                                }
                              >
                                {row.status}
                              </Badge>
                            </td>
                            <td className="py-2 pr-3">
                              {row.score !== null ? row.score.toFixed(2) : "—"} (
                              {row.scoring_method})
                            </td>
                            <td className="py-2 pr-3">
                              {row.latency_ms !== null ? `${row.latency_ms} ms` : "—"}
                            </td>
                            <td className="py-2 pr-3">
                              {row.total_tokens} ({row.usage_source})
                            </td>
                            <td className="max-w-md py-2 break-words text-muted-foreground">
                              {row.error_message ? (
                                <span className="text-red-700">{row.error_message}</span>
                              ) : (
                                row.response_preview || "—"
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </CardContent>
              </Card>
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}
