"""Background evaluation runner executing through the real Gateway pipeline (M6).

Every evaluation call goes through ``POST /v1/chat/completions`` with
``X-Tomato-No-Cache: true`` so authentication, M3 rate limits & budgets, M2 routing,
and M5 input/output guardrails are ALWAYS enforced.
"""

from __future__ import annotations

import logging
import math
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.models import (
    EvalCaseResult,
    EvalCombinationResult,
    EvalRun,
    UsageRecord,
)
from app.evaluations.scoring import sanitize_preview, score_case_output

logger = logging.getLogger(__name__)

GatewayCaller = Callable[[dict[str, Any], dict[str, str]], Awaitable[tuple[int, dict[str, Any], dict[str, str]]]]


def _percentile(values: list[float], pct: float) -> float | None:
    if len(values) < 2:
        return round(values[0], 2) if (values and pct == 50.0) else None
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    low = math.floor(k)
    high = math.ceil(k)
    if low == high:
        return round(ordered[int(k)], 2)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (k - low), 2)


async def default_http_gateway_caller(
    gateway_url: str,
    timeout_seconds: float,
    payload: dict[str, Any],
    headers: dict[str, str],
) -> tuple[int, dict[str, Any], dict[str, str]]:
    """Invoke the Gateway /v1/chat/completions endpoint over HTTP."""
    url = f"{gateway_url.rstrip('/')}/v1/chat/completions"
    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        resp = await client.post(url, json=payload, headers=headers)
        try:
            body = resp.json()
        except Exception:
            body = {"error": {"message": f"Non-JSON response (HTTP {resp.status_code})."}}
        return resp.status_code, body, dict(resp.headers)


async def execute_eval_run(
    session_factory: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    *,
    api_key: str,
    gateway_caller: GatewayCaller,
) -> None:
    """Execute a queued evaluation run asynchronously with per-case error isolation."""
    try:
        async with session_factory() as session:
            run = (await session.execute(select(EvalRun).where(EvalRun.id == run_id))).scalar_one_or_none()
            if run is None or run.status in ("completed", "cancelled"):
                return
            run.status = "running"
            run.started_at = datetime.now(timezone.utc)
            await session.commit()

            combo_rows = (
                await session.execute(
                    select(EvalCombinationResult).where(EvalCombinationResult.run_id == run_id)
                )
            ).scalars().all()
            combos = [
                {
                    "id": c.id,
                    "model": c.model,
                    "prompt_version_id": c.prompt_version_id,
                    "provider": c.provider,
                }
                for c in combo_rows
            ]
            dataset_snapshot = dict(run.dataset_snapshot or {})
            prompt_meta_map = dict(dataset_snapshot.get("_prompt_meta") or {})
            cases = list(dataset_snapshot.get("cases") or [])

        cancelled = False
        for combo in combos:
            combo_id = combo["id"]
            combo_model = combo["model"]
            combo_pv_id = combo["prompt_version_id"]
            combo_provider_seen = combo["provider"]

            for case in cases:
                case_idx = int(case["case_index"])
                # Re-check cancellation flag before each case.
                async with session_factory() as session:
                    run_check = (
                        await session.execute(select(EvalRun).where(EvalRun.id == run_id))
                    ).scalar_one()
                    if run_check.cancel_requested:
                        run_check.status = "cancelled"
                        run_check.completed_at = datetime.now(timezone.utc)
                        await session.commit()
                        cancelled = True
                        break

                    # Idempotency: skip if this (combination_id, case_index) already finished.
                    existing_case = (
                        await session.execute(
                            select(EvalCaseResult.id).where(
                                EvalCaseResult.combination_id == combo_id,
                                EvalCaseResult.case_index == case_idx,
                            )
                        )
                    ).scalar_one_or_none()
                    if existing_case is not None:
                        continue

                payload: dict[str, Any] = {
                    "model": combo_model,
                    "messages": list(case["input_messages"]),
                    "stream": False,
                }
                if combo_pv_id is not None:
                    prompt_meta = prompt_meta_map.get(str(combo_pv_id))
                    if prompt_meta:
                        payload["prompt"] = {
                            "name": prompt_meta["name"],
                            "version": int(prompt_meta["version_number"]),
                            "variables": dict(case.get("variables") or {}),
                        }

                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "X-Tomato-No-Cache": "true",
                    "X-Tomato-Eval-Run-Id": str(run_id),
                    "X-Tomato-Eval-Combo-Id": str(combo_id),
                    "Content-Type": "application/json",
                }

                started = time.perf_counter()
                case_status = "error"
                score_val: float | None = None
                scoring_method = "deterministic"
                details: dict[str, Any] = {}
                error_msg: str | None = None
                preview: str | None = None
                req_id: str | None = None
                in_tok = out_tok = tot_tok = 0
                usage_source = "unavailable"
                cost_inr: Decimal | None = None
                pricing_status = "unconfigured"
                provider_used: str | None = None

                try:
                    status_code, body, resp_headers = await gateway_caller(payload, headers)
                    latency_ms = (time.perf_counter() - started) * 1000.0
                    resp_hdr_low = {k.lower(): v for k, v in resp_headers.items()}
                    req_id = resp_hdr_low.get("x-tomato-request-id")
                    provider_used = resp_hdr_low.get("x-tomato-provider")
                    usage_source_hdr = resp_hdr_low.get("x-tomato-usage-source")

                    if status_code >= 400:
                        err_obj = body.get("error") if isinstance(body, dict) else {}
                        error_msg = str(
                            err_obj.get("message") if isinstance(err_obj, dict) else f"HTTP {status_code}"
                        )[:300]
                        details = {"http_status": status_code}
                    else:
                        content = ""
                        choices = body.get("choices") or []
                        if choices and isinstance(choices[0], dict):
                            msg = choices[0].get("message") or {}
                            content = str(msg.get("content") or "")
                        preview = sanitize_preview(content)

                        scored = score_case_output(
                            output_text=content,
                            expected_answer=case.get("expected_answer"),
                            expected_properties=case.get("expected_properties"),
                            rubric=case.get("rubric"),
                        )
                        case_status = "passed" if scored.passed else "failed"
                        score_val = scored.score
                        scoring_method = scored.scoring_method
                        details = scored.details

                        # Pull real gateway usage & cost from usage_records when available.
                        usage_dict = body.get("usage") if isinstance(body, dict) else None
                        if isinstance(usage_dict, dict):
                            in_tok = int(usage_dict.get("prompt_tokens") or 0)
                            out_tok = int(usage_dict.get("completion_tokens") or 0)
                            tot_tok = int(usage_dict.get("total_tokens") or (in_tok + out_tok))
                            usage_source = usage_source_hdr or "provider"

                        if req_id:
                            async with session_factory() as u_session:
                                u_row = (
                                    await u_session.execute(
                                        select(UsageRecord).where(UsageRecord.request_id == req_id)
                                    )
                                ).scalar_one_or_none()
                                if u_row is not None:
                                    in_tok = u_row.input_tokens
                                    out_tok = u_row.output_tokens
                                    tot_tok = u_row.total_tokens
                                    usage_source = u_row.usage_source
                                    pricing_status = u_row.pricing_status
                                    # Never report fabricated 0 as confirmed cost when unconfigured.
                                    cost_inr = (
                                        Decimal(str(u_row.cost_inr))
                                        if u_row.pricing_status != "unconfigured"
                                        else None
                                    )
                                    provider_used = provider_used or u_row.provider
                except Exception as exc:
                    latency_ms = (time.perf_counter() - started) * 1000.0
                    error_msg = f"Eval call error: {type(exc).__name__}"[:300]
                    logger.warning("Eval case failed run=%s combo=%s case=%d err=%s", run_id, combo_id, case_idx, type(exc).__name__)

                async with session_factory() as session:
                    session.add(
                        EvalCaseResult(
                            id=uuid.uuid4(),
                            run_id=run_id,
                            combination_id=combo_id,
                            case_index=case_idx,
                            status=case_status,
                            score=score_val,
                            scoring_method=scoring_method,
                            rubric=case.get("rubric"),
                            latency_ms=round(latency_ms, 2),
                            input_tokens=in_tok,
                            output_tokens=out_tok,
                            total_tokens=tot_tok,
                            usage_source=usage_source,
                            cost_inr=cost_inr,
                            pricing_status=pricing_status,
                            response_preview=preview,
                            details=details,
                            error_message=error_msg,
                            request_id=req_id,
                        )
                    )
                    try:
                        run_row = (
                            await session.execute(select(EvalRun).where(EvalRun.id == run_id))
                        ).scalar_one()
                        run_row.completed_tasks += 1
                        if case_status == "error":
                            run_row.failed_tasks += 1
                        if provider_used and not combo_provider_seen:
                            combo_row = (
                                await session.execute(
                                    select(EvalCombinationResult).where(
                                        EvalCombinationResult.id == combo_id
                                    )
                                )
                            ).scalar_one()
                            combo_row.provider = provider_used
                            combo_provider_seen = provider_used
                        await session.commit()
                    except IntegrityError:
                        await session.rollback()

            if cancelled:
                break

            await _recompute_combination_aggregate(session_factory, combo_id)

        async with session_factory() as session:
            run_final = (
                await session.execute(select(EvalRun).where(EvalRun.id == run_id))
            ).scalar_one()
            if not cancelled and run_final.status == "running":
                run_final.status = "completed"
                run_final.completed_at = datetime.now(timezone.utc)
                await session.commit()
    except Exception as exc:
        logger.error("Evaluation run crashed run=%s error=%s", run_id, type(exc).__name__)
        async with session_factory() as session:
            run_err = (
                await session.execute(select(EvalRun).where(EvalRun.id == run_id))
            ).scalar_one_or_none()
            if run_err is not None:
                run_err.status = "failed"
                run_err.error_message = f"Runner error: {type(exc).__name__}"[:500]
                run_err.completed_at = datetime.now(timezone.utc)
                await session.commit()


async def _recompute_combination_aggregate(
    session_factory: async_sessionmaker[AsyncSession],
    combination_id: uuid.UUID,
) -> None:
    async with session_factory() as session:
        combo = (
            await session.execute(
                select(EvalCombinationResult).where(EvalCombinationResult.id == combination_id)
            )
        ).scalar_one()
        rows = (
            await session.execute(
                select(EvalCaseResult).where(EvalCaseResult.combination_id == combination_id)
            )
        ).scalars().all()
        if not rows:
            return

        passed = sum(1 for r in rows if r.status == "passed")
        failed = sum(1 for r in rows if r.status == "failed")
        errors = sum(1 for r in rows if r.status == "error")
        scored = [r.score for r in rows if r.score is not None]
        latencies = [r.latency_ms for r in rows if r.latency_ms is not None]
        methods = {r.scoring_method for r in rows}
        usage_sources = {r.usage_source for r in rows}
        priced_costs = [Decimal(str(r.cost_inr)) for r in rows if r.cost_inr is not None]
        pricing_statuses = {r.pricing_status for r in rows}

        combo.passed_cases = passed
        combo.failed_cases = failed
        combo.error_cases = errors
        combo.accuracy_score = round(sum(scored) / len(scored), 4) if scored else None
        combo.avg_latency_ms = round(sum(latencies) / len(latencies), 2) if latencies else None
        combo.p50_latency_ms = _percentile(latencies, 50.0)
        combo.p95_latency_ms = _percentile(latencies, 95.0)
        combo.input_tokens = sum(r.input_tokens for r in rows)
        combo.output_tokens = sum(r.output_tokens for r in rows)
        combo.total_tokens = sum(r.total_tokens for r in rows)
        combo.scoring_method = next(iter(methods)) if len(methods) == 1 else "mixed"
        combo.usage_source = (
            next(iter(usage_sources)) if len(usage_sources) == 1 else "mixed"
        )
        if priced_costs and "unconfigured" not in pricing_statuses:
            combo.estimated_cost_inr = sum(priced_costs, Decimal("0.000000"))
            combo.pricing_status = (
                "configured" if pricing_statuses == {"configured"} else "requires_confirmation"
            )
        else:
            combo.estimated_cost_inr = None
            combo.pricing_status = "unconfigured"

        await session.commit()
