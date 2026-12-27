"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  Lock,
  MessageSquareHeart,
  RefreshCw,
  Search,
  Send,
  ShieldAlert,
  Wrench,
} from "lucide-react";
import {
  ApiError,
  checkRefundEligibility,
  createSimulatedRefund,
  getDemoAuthSession,
  listCustomerOrders,
  listDemoCustomers,
  loginDemoAccess,
  logoutDemoAccess,
  sendRefundAgentChat,
  simulateRefundProcessing,
  type DemoCustomer,
  type DemoOrder,
  type EligibilityDecision,
} from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

interface ChatEntry {
  role: "user" | "assistant";
  content: string;
  tools?: Array<{ tool_name: string; status: string }>;
  requestIds?: string[];
  promptVersion?: string | null;
}

export default function RefundAgentPage() {
  const [customers, setCustomers] = useState<DemoCustomer[]>([]);
  const [selectedCustomerId, setSelectedCustomerId] = useState("");
  const [orders, setOrders] = useState<DemoOrder[]>([]);
  const [selectedOrder, setSelectedOrder] = useState<DemoOrder | null>(null);
  const [orderSearch, setOrderSearch] = useState("");
  const [eligibility, setEligibility] = useState<EligibilityDecision | null>(null);

  const [messages, setMessages] = useState<ChatEntry[]>([]);
  const [inputText, setInputText] = useState("");
  const [sending, setSending] = useState(false);
  const [sessionId] = useState(() => `sess_${Math.random().toString(36).slice(2, 10)}`);

  // Explicit confirmation workflow state
  const [pendingRefund, setPendingRefund] = useState<{
    order_id: string;
    amount: string;
    reason: string;
  } | null>(null);
  const [submittingRefund, setSubmittingRefund] = useState(false);
  const [simulatingId, setSimulatingId] = useState<string | null>(null);

  const [authChecked, setAuthChecked] = useState(false);
  const [authConfigured, setAuthConfigured] = useState(true);
  const [authenticated, setAuthenticated] = useState(false);
  const [passcode, setPasscode] = useState("");
  const [unlocking, setUnlocking] = useState(false);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const handlePossibleAuthError = useCallback((err: unknown): boolean => {
    if (err instanceof ApiError && err.status === 401) {
      setAuthenticated(false);
      setCustomers([]);
      setOrders([]);
      setSelectedOrder(null);
      setError("Demo session expired or missing. Enter the demo access code to continue.");
      return true;
    }
    return false;
  }, []);

  const loadCustomers = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await listDemoCustomers();
      setCustomers(data);
      if (data.length > 0) setSelectedCustomerId((prev) => prev || data[0].customer_id);
    } catch (err) {
      if (!handlePossibleAuthError(err)) {
        setError(err instanceof Error ? err.message : "Could not reach Refund Agent service.");
      }
    } finally {
      setLoading(false);
    }
  }, [handlePossibleAuthError]);

  const loadOrders = useCallback(async (customerId: string) => {
    if (!customerId) return;
    setError(null);
    try {
      const data = await listCustomerOrders(customerId);
      setOrders(data);
      setSelectedOrder((prev) =>
        prev ? data.find((o) => o.order_id === prev.order_id) ?? data[0] ?? null : data[0] ?? null
      );
    } catch (err) {
      if (!handlePossibleAuthError(err)) {
        setError(err instanceof Error ? err.message : "Could not load customer orders.");
      }
    }
  }, [handlePossibleAuthError]);

  useEffect(() => {
    let active = true;
    void getDemoAuthSession()
      .then((res) => {
        if (!active) return;
        setAuthConfigured(res.configured);
        setAuthenticated(res.authenticated);
      })
      .catch(() => {
        if (!active) return;
        setAuthenticated(false);
      })
      .finally(() => {
        if (active) setAuthChecked(true);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (authChecked && authenticated) {
      void loadCustomers();
    } else if (authChecked) {
      setLoading(false);
    }
  }, [authChecked, authenticated, loadCustomers]);

  useEffect(() => {
    if (authenticated && selectedCustomerId) {
      setEligibility(null);
      setPendingRefund(null);
      setMessages([]);
      setNotice(null);
      void loadOrders(selectedCustomerId);
    }
  }, [authenticated, selectedCustomerId, loadOrders]);

  const handleUnlock = async (event: FormEvent) => {
    event.preventDefault();
    if (!passcode.trim() || unlocking) return;
    setUnlocking(true);
    setError(null);
    try {
      await loginDemoAccess(passcode.trim());
      setPasscode("");
      setAuthenticated(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Invalid demo access code.");
    } finally {
      setUnlocking(false);
    }
  };

  const handleLock = async () => {
    try {
      await logoutDemoAccess();
    } finally {
      setAuthenticated(false);
      setCustomers([]);
      setSelectedCustomerId("");
      setOrders([]);
      setSelectedOrder(null);
      setMessages([]);
      setPendingRefund(null);
      setEligibility(null);
      setNotice(null);
    }
  };

  const filteredOrders = useMemo(() => {
    const q = orderSearch.trim().toLowerCase();
    if (!q) return orders;
    return orders.filter((o) => o.order_id.toLowerCase().includes(q));
  }, [orders, orderSearch]);

  const handleCheckEligibility = async (order: DemoOrder) => {
    setError(null);
    setNotice(null);
    try {
      const res = await checkRefundEligibility(order.order_id, selectedCustomerId);
      setEligibility(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Eligibility check failed.");
    }
  };

  const handleSendChat = async (event: FormEvent) => {
    event.preventDefault();
    if (!selectedCustomerId || !inputText.trim() || sending) return;
    const text = inputText.trim();
    const nextMessages: ChatEntry[] = [...messages, { role: "user", content: text }];
    setMessages(nextMessages);
    setInputText("");
    setSending(true);
    setError(null);
    try {
      const resp = await sendRefundAgentChat({
        customer_id: selectedCustomerId,
        messages: nextMessages.map((m) => ({ role: m.role, content: m.content })),
        confirm_refund: false,
        session_id: sessionId,
      });
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: resp.reply,
          tools: resp.tool_executions.map((t) => ({ tool_name: t.tool_name, status: t.status })),
          requestIds: resp.gateway_request_ids,
          promptVersion: resp.prompt_version,
        },
      ]);
      if (resp.pending_confirmation) {
        setPendingRefund({
          order_id: resp.pending_confirmation.order_id,
          amount: resp.pending_confirmation.amount,
          reason: resp.pending_confirmation.reason,
        });
      }
      await loadOrders(selectedCustomerId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Chat request failed.");
    } finally {
      setSending(false);
    }
  };

  const handleConfirmRefund = async () => {
    if (!pendingRefund || !selectedCustomerId) return;
    setSubmittingRefund(true);
    setError(null);
    setNotice(null);
    try {
      const created = await createSimulatedRefund(pendingRefund.order_id, {
        customer_id: selectedCustomerId,
        amount: Number(pendingRefund.amount),
        reason: pendingRefund.reason,
        confirmed: true,
        idempotency_key: `ui-${sessionId}-${pendingRefund.order_id}-${pendingRefund.amount}`,
      });
      setNotice(
        `Simulated refund ${created.refund_id} created (status: ${created.refund_status}). No real money was transferred.`
      );
      setPendingRefund(null);
      await loadOrders(selectedCustomerId);
      if (selectedOrder) {
        await handleCheckEligibility(selectedOrder);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create simulated refund.");
    } finally {
      setSubmittingRefund(false);
    }
  };

  const handleSimulateProcessing = async (refundId: string, status: "processed" | "failed") => {
    setSimulatingId(refundId);
    setError(null);
    setNotice(null);
    try {
      const updated = await simulateRefundProcessing(refundId, status);
      setNotice(
        `Simulated processing finalized ${updated.refund_id} → ${updated.refund_status} (demo only).`
      );
      await loadOrders(selectedCustomerId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to simulate refund processing.");
    } finally {
      setSimulatingId(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Refund Resolution Agent</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Reference AI agent calling LLMs exclusively through Tomato AI Gateway (M1–M7 active).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Badge variant="warning" className="gap-1">
            <AlertTriangle className="h-3 w-3" />
            Simulated Refunds Only
          </Badge>
          <Button
            variant="outline"
            size="sm"
            onClick={() => void loadOrders(selectedCustomerId)}
            disabled={!authenticated || !selectedCustomerId}
          >
            <RefreshCw className="mr-2 h-3.5 w-3.5" />
            Refresh
          </Button>
          {authenticated ? (
            <Button variant="outline" size="sm" onClick={() => void handleLock()}>
              <Lock className="mr-2 h-3.5 w-3.5" />
              Lock Demo
            </Button>
          ) : null}
        </div>
      </div>

      {!authChecked ? (
        <Card>
          <CardContent className="py-8 text-center text-sm text-muted-foreground">
            Checking demo access session...
          </CardContent>
        </Card>
      ) : !authenticated ? (
        <Card className="mx-auto max-w-md">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-lg">
              <Lock className="h-4 w-4" />
              Protected Refund Agent Demo
            </CardTitle>
            <CardDescription>
              {authConfigured
                ? "Enter the server-configured demo access code to unlock customer orders, refund simulations, and chat."
                : "Demo access authentication is not configured on the server yet. Set the required server environment variables and redeploy."}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {error ? (
              <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">
                {error}
              </div>
            ) : null}
            <form onSubmit={(e) => void handleUnlock(e)} className="space-y-3">
              <div className="space-y-1.5">
                <Label htmlFor="demo-passcode">Demo Access Code</Label>
                <Input
                  id="demo-passcode"
                  type="password"
                  autoComplete="off"
                  value={passcode}
                  onChange={(e) => setPasscode(e.target.value)}
                  placeholder="Enter access code"
                  disabled={!authConfigured || unlocking}
                />
              </div>
              <Button
                type="submit"
                className="w-full"
                disabled={!authConfigured || !passcode.trim() || unlocking}
              >
                {unlocking ? "Verifying..." : "Unlock Refund Agent"}
              </Button>
            </form>
          </CardContent>
        </Card>
      ) : (
      <>

      {error ? (
        <Card className="border-red-200 bg-red-50">
          <CardContent className="py-3 text-sm text-red-800">{error}</CardContent>
        </Card>
      ) : null}

      {notice ? (
        <Card className="border-emerald-200 bg-emerald-50">
          <CardContent className="flex items-center gap-2 py-3 text-sm text-emerald-900">
            <CheckCircle2 className="h-4 w-4 shrink-0" />
            {notice}
          </CardContent>
        </Card>
      ) : null}

      {loading ? (
        <p className="py-8 text-center text-sm text-muted-foreground">Loading demo customers…</p>
      ) : customers.length === 0 ? (
        <EmptyState
          icon={MessageSquareHeart}
          title="No sample customers found"
          description="Ensure the refund-agent service is running and seeded with fictional sample records."
        />
      ) : (
        <div className="grid gap-6 lg:grid-cols-12">
          {/* Left: Customer selector & orders */}
          <div className="space-y-4 lg:col-span-4">
            <Card>
              <CardHeader>
                <CardTitle className="text-base">Sample Customer (Fictional)</CardTitle>
              </CardHeader>
              <CardContent className="space-y-3">
                <div className="space-y-1">
                  <Label htmlFor="ra-customer">Customer</Label>
                  <select
                    id="ra-customer"
                    className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                    value={selectedCustomerId}
                    onChange={(e) => setSelectedCustomerId(e.target.value)}
                  >
                    {customers.map((c) => (
                      <option key={c.customer_id} value={c.customer_id}>
                        {c.customer_id} — {c.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="relative">
                  <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
                  <Input
                    className="pl-8"
                    placeholder="Search order ID…"
                    value={orderSearch}
                    onChange={(e) => setOrderSearch(e.target.value)}
                  />
                </div>
                <div className="space-y-2">
                  {filteredOrders.map((o) => (
                    <button
                      key={o.order_id}
                      type="button"
                      onClick={() => {
                        setSelectedOrder(o);
                        setEligibility(null);
                      }}
                      className={`w-full rounded-md border p-2.5 text-left text-xs transition-colors ${
                        selectedOrder?.order_id === o.order_id
                          ? "border-primary bg-primary/5"
                          : "hover:bg-accent/60"
                      }`}
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-mono font-semibold">{o.order_id}</span>
                        <Badge variant="outline">{o.order_status}</Badge>
                      </div>
                      <p className="mt-1 text-muted-foreground">
                        ₹{o.total_amount} · payment: {o.payment_status}
                      </p>
                      {o.refunds.length > 0 ? (
                        <p className="mt-0.5 text-[11px] text-amber-700">
                          {o.refunds.length} refund record(s)
                        </p>
                      ) : null}
                    </button>
                  ))}
                </div>
              </CardContent>
            </Card>
          </div>

          {/* Center: Chat */}
          <div className="space-y-4 lg:col-span-4">
            <Card className="flex h-[540px] flex-col">
              <CardHeader className="pb-3">
                <CardTitle className="flex items-center gap-2 text-base">
                  <Bot className="h-4 w-4" />
                  Assistant Chat
                </CardTitle>
                <CardDescription>
                  Calls <code>/v1/chat/completions</code> via Tomato Gateway.
                </CardDescription>
              </CardHeader>
              <CardContent className="flex flex-1 flex-col overflow-hidden">
                <div className="flex-1 space-y-3 overflow-y-auto pr-1">
                  {messages.length === 0 ? (
                    <p className="py-8 text-center text-xs text-muted-foreground">
                      Ask about an order (e.g., &ldquo;Check if ORD-1001 is eligible for a
                      refund&rdquo;).
                    </p>
                  ) : (
                    messages.map((m, idx) => (
                      <div
                        key={idx}
                        className={`rounded-lg p-2.5 text-xs ${
                          m.role === "user"
                            ? "ml-6 bg-primary text-primary-foreground"
                            : "mr-4 bg-muted"
                        }`}
                      >
                        <p className="whitespace-pre-wrap">{m.content}</p>
                        {m.tools && m.tools.length > 0 ? (
                          <div className="mt-2 flex flex-wrap gap-1">
                            {m.tools.map((t, i) => (
                              <Badge key={i} variant="outline" className="gap-1 text-[10px]">
                                <Wrench className="h-2.5 w-2.5" />
                                {t.tool_name} ({t.status})
                              </Badge>
                            ))}
                          </div>
                        ) : null}
                        {m.promptVersion || (m.requestIds && m.requestIds.length > 0) ? (
                          <p className="mt-1.5 font-mono text-[10px] opacity-70">
                            {m.promptVersion ? `prompt=${m.promptVersion} ` : ""}
                            {m.requestIds?.[0] ? `req=${m.requestIds[0]}` : ""}
                          </p>
                        ) : null}
                      </div>
                    ))
                  )}
                </div>
                <form onSubmit={(e) => void handleSendChat(e)} className="mt-3 flex gap-2 border-t pt-3">
                  <Input
                    placeholder="Ask about your order or refund…"
                    value={inputText}
                    onChange={(e) => setInputText(e.target.value)}
                    disabled={sending}
                  />
                  <Button type="submit" size="sm" disabled={sending || !inputText.trim()}>
                    <Send className="h-3.5 w-3.5" />
                  </Button>
                </form>
              </CardContent>
            </Card>
          </div>

          {/* Right: Order & refund details + confirmation */}
          <div className="space-y-4 lg:col-span-4">
            {pendingRefund ? (
              <Card className="border-amber-300 bg-amber-50">
                <CardHeader className="pb-2">
                  <CardTitle className="flex items-center gap-2 text-sm text-amber-950">
                    <ShieldAlert className="h-4 w-4" />
                    Confirm Simulated Refund
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-2 text-xs text-amber-950">
                  <p>Order: <strong className="font-mono">{pendingRefund.order_id}</strong></p>
                  <p>Amount: <strong>₹{pendingRefund.amount}</strong></p>
                  <p>Reason: {pendingRefund.reason}</p>
                  <p className="text-[11px] opacity-80">
                    Simulated demo action — no real money will be transferred.
                  </p>
                  <div className="flex gap-2 pt-1">
                    <Button size="sm" onClick={() => void handleConfirmRefund()} disabled={submittingRefund}>
                      {submittingRefund ? "Submitting…" : "Confirm Refund"}
                    </Button>
                    <Button size="sm" variant="outline" onClick={() => setPendingRefund(null)}>
                      Cancel
                    </Button>
                  </div>
                </CardContent>
              </Card>
            ) : null}

            {selectedOrder ? (
              <Card>
                <CardHeader>
                  <CardTitle className="font-mono text-base">{selectedOrder.order_id}</CardTitle>
                  <CardDescription>
                    ₹{selectedOrder.total_amount} · {selectedOrder.payment_status} ·{" "}
                    {selectedOrder.delivery_status}
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-3 text-xs">
                  <div>
                    <p className="font-semibold">Items</p>
                    <ul className="mt-1 space-y-1 text-muted-foreground">
                      {selectedOrder.items.map((item) => (
                        <li key={item.item_id}>
                          {item.quantity}× {item.product_name} (₹{item.unit_price})
                        </li>
                      ))}
                    </ul>
                  </div>

                  <div className="flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => void handleCheckEligibility(selectedOrder)}
                    >
                      Check Eligibility
                    </Button>
                    {eligibility?.eligible ? (
                      <Button
                        size="sm"
                        onClick={() =>
                          setPendingRefund({
                            order_id: selectedOrder.order_id,
                            amount: eligibility.remaining_refundable_amount,
                            reason: "Customer requested refund via demo console",
                          })
                        }
                      >
                        Request Simulated Refund
                      </Button>
                    ) : null}
                  </div>

                  {eligibility ? (
                    <div
                      className={`rounded-md border p-2.5 ${
                        eligibility.eligible
                          ? "border-emerald-200 bg-emerald-50 text-emerald-950"
                          : "border-red-200 bg-red-50 text-red-950"
                      }`}
                    >
                      <p className="font-semibold">
                        {eligibility.eligible ? "Eligible" : "Ineligible"} ({eligibility.code})
                      </p>
                      <p className="mt-1">{eligibility.reason}</p>
                      <p className="mt-1">
                        Remaining refundable: <strong>₹{eligibility.remaining_refundable_amount}</strong>
                      </p>
                    </div>
                  ) : null}

                  <div>
                    <p className="font-semibold">Refund History (Simulated)</p>
                    {selectedOrder.refunds.length === 0 ? (
                      <p className="mt-1 text-muted-foreground">No refunds recorded yet.</p>
                    ) : (
                      <div className="mt-1.5 space-y-2">
                        {selectedOrder.refunds.map((r) => (
                          <div key={r.refund_id} className="rounded border p-2">
                            <div className="flex items-center justify-between">
                              <span className="font-mono font-medium">{r.refund_id}</span>
                              <Badge variant={r.refund_status === "processed" ? "success" : "outline"}>
                                {r.refund_status}
                              </Badge>
                            </div>
                            <p className="mt-1 text-muted-foreground">
                              ₹{r.refund_amount} · {r.refund_reason}
                            </p>
                            {r.refund_status === "pending" ? (
                              <div className="mt-2 flex gap-2">
                                <Button
                                  size="sm"
                                  variant="outline"
                                  disabled={simulatingId === r.refund_id}
                                  onClick={() => void handleSimulateProcessing(r.refund_id, "processed")}
                                >
                                  Simulate Processed
                                </Button>
                                <Button
                                  size="sm"
                                  variant="outline"
                                  disabled={simulatingId === r.refund_id}
                                  onClick={() => void handleSimulateProcessing(r.refund_id, "failed")}
                                >
                                  Simulate Failed
                                </Button>
                              </div>
                            ) : null}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </CardContent>
              </Card>
            ) : null}
          </div>
        </div>
      )}
      </>
      )}
    </div>
  );
}
