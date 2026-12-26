"""OpenAI-compatible /v1/chat/completions endpoint (M1–M5).

Pipeline order:
Authentication -> Rate Limiting -> Input Guardrails -> Semantic Cache Lookup
-> Budget Reservation -> Provider Routing -> Output Guardrails -> Response -> Cache Storage.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request, status
from fastapi.responses import JSONResponse, StreamingResponse

from app.accounting.budgets import (
    BudgetExceededError,
    BudgetManager,
    PricingUnavailableError,
    ReservationHandle,
)
from app.accounting.tokens import (
    TokenUsage,
    build_estimated_stream_usage,
    estimate_request_tokens,
    extract_provider_usage,
)
from app.cache.eligibility import evaluate_request_eligibility, is_response_cacheable
from app.cache.embeddings import EmbeddingError, EmbeddingResult, EmbeddingService
from app.cache.sse_replay import can_replay_as_sse, replay_cached_response_as_sse
from app.cache.store import SemanticCacheStore
from app.core.schemas import CHAT_COMPLETION_OPENAPI_EXAMPLES, ChatCompletionRequest
from app.guardrails.engine import (
    GuardrailsEngine,
    PendingGuardrailEvent,
    TeamGuardrailPolicy,
)
from app.guardrails.schema_validator import (
    build_repair_messages,
    extract_requested_json_schema,
    validate_json_output,
)
from app.middleware.auth import AuthenticatedContext, authenticate_team
from app.observability.tracer import TraceEnqueueError, TraceEvent, TraceProducer
from app.prompts.resolver import PromptResolutionError, resolve_team_prompt
from app.providers.base import ProviderError
from app.routing.resilience import AllProvidersUnavailableError, parse_chaos_fail_provider
from app.routing.selector import ModelSelectionError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["Chat Completions"])


def _error_response(
    *,
    message: str,
    error_type: str,
    status_code: int,
    code: str | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "message": message,
                "type": error_type,
                "code": code,
            }
        },
        headers=headers,
    )


def _format_sse(data: dict[str, Any] | str) -> str:
    payload = data if isinstance(data, str) else json.dumps(data, separators=(",", ":"))
    return f"data: {payload}\n\n"


def _parse_optional_uuid(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    try:
        return str(uuid.UUID(raw.strip()))
    except ValueError:
        return None


async def _safe_enqueue_trace(
    tracer: TraceProducer | None,
    event: TraceEvent,
    *,
    started_perf: float,
) -> JSONResponse | None:
    """Compute final timings and enqueue trace asynchronously without blocking on DB writes.

    Returns a 503 JSONResponse only when ``TRACE_REDIS_MODE='strict'`` and Redis enqueue fails.
    """
    if tracer is None:
        return None
    total_ms = round((time.perf_counter() - started_perf) * 1000.0, 3)
    event.duration_ms = total_ms
    if event.provider_duration_ms is not None:
        event.gateway_overhead_ms = round(max(0.0, total_ms - event.provider_duration_ms), 3)
    else:
        event.gateway_overhead_ms = total_ms
    try:
        enqueue_ms = await tracer.enqueue(event)
        event.queue_enqueue_ms = enqueue_ms
        return None
    except TraceEnqueueError as exc:
        return _error_response(
            message=str(exc),
            error_type="service_unavailable",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="trace_pipeline_unavailable",
            headers={"X-Tomato-Request-Id": event.request_id},
        )
    except Exception as exc:
        logger.warning("Unexpected trace enqueue error request_id=%s err=%s", event.request_id, type(exc).__name__)
        return None


def _extract_delta_text(chunk: dict[str, Any]) -> str:
    pieces: list[str] = []
    for choice in chunk.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta") or {}
        if isinstance(delta.get("content"), str):
            pieces.append(delta["content"])
        for tc in delta.get("tool_calls") or []:
            fn = tc.get("function") if isinstance(tc, dict) else None
            if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                pieces.append(fn["arguments"])
    return "".join(pieces)


def _stream_has_tool_calls(chunk: dict[str, Any]) -> bool:
    for choice in chunk.get("choices") or []:
        if isinstance(choice, dict):
            delta = choice.get("delta") or {}
            if delta.get("tool_calls"):
                return True
    return False


async def _sse_event_stream(
    chunk_iterator: AsyncIterator[dict[str, Any]],
    *,
    team_id: uuid.UUID,
    provider_name: str,
    model_name: str,
    request_payload: dict[str, Any],
    budget_manager: BudgetManager | None = None,
    reservation: ReservationHandle | None = None,
    cache_store: SemanticCacheStore | None = None,
    embedding_result: EmbeddingResult | None = None,
    request_fingerprint: str | None = None,
    generation_config: dict[str, Any] | None = None,
    prompt_version: str | None = None,
    cache_ttl_seconds: int | None = None,
    allow_cache_store: bool = True,
    tracer: TraceProducer | None = None,
    trace_event: TraceEvent | None = None,
    request_started_perf: float | None = None,
) -> AsyncIterator[str]:
    """Wrap provider chunk dicts as SSE ending with [DONE], reconcile usage, and cache if safe."""
    provider_usage: TokenUsage | None = None
    emitted_parts: list[str] = []
    stream_status = "completed"
    stream_error_code: str | None = None
    stream_failure_reason: str | None = None
    saw_tool_calls = False
    finish_reason: str | None = None
    last_chunk_id = "chatcmpl-stream"
    last_created = int(time.time())
    stream_started_perf = time.perf_counter()

    try:
        async for chunk in chunk_iterator:
            if isinstance(chunk.get("id"), str):
                last_chunk_id = chunk["id"]
            if isinstance(chunk.get("created"), int):
                last_created = chunk["created"]
            chunk_usage = extract_provider_usage(chunk)
            if chunk_usage is not None:
                provider_usage = chunk_usage
            if _stream_has_tool_calls(chunk):
                saw_tool_calls = True
            for choice in chunk.get("choices") or []:
                if isinstance(choice, dict) and choice.get("finish_reason"):
                    finish_reason = str(choice["finish_reason"])
            text_part = _extract_delta_text(chunk)
            if text_part:
                emitted_parts.append(text_part)
            yield _format_sse(chunk)
        yield _format_sse("[DONE]")
    except ProviderError as exc:
        stream_status = "stream_interrupted"
        stream_error_code = exc.code
        stream_failure_reason = f"{exc.code}: {exc.message}"
        logger.warning(
            "Streaming failed provider=%s status=%s code=%s",
            provider_name,
            exc.status_code,
            exc.code,
        )
        yield _format_sse(
            {
                "error": {
                    "message": exc.message,
                    "type": exc.error_type,
                    "code": exc.code,
                }
            }
        )
        yield _format_sse("[DONE]")
    except Exception:
        stream_status = "stream_interrupted"
        stream_error_code = "stream_interrupted"
        stream_failure_reason = "stream_interrupted"
        logger.exception("Unexpected streaming error provider=%s", provider_name)
        yield _format_sse(
            {
                "error": {
                    "message": f"Streaming interrupted by provider '{provider_name}'.",
                    "type": "upstream_error",
                    "code": "stream_interrupted",
                }
            }
        )
        yield _format_sse("[DONE]")
    finally:
        emitted_text = "".join(emitted_parts)
        reconciled_cost = Decimal("0.000000")
        reconciled_pricing_status = "unconfigured"
        reconciled_usage_source = "unavailable"
        reconciled_tokens = 0
        reconciled_in_tokens = 0
        reconciled_out_tokens = 0

        if budget_manager is not None and reservation is not None:
            final_usage = (
                provider_usage
                if provider_usage is not None
                else build_estimated_stream_usage(request_payload, emitted_text)
            )
            try:
                rec = await budget_manager.reconcile(
                    reservation,
                    provider=provider_name,
                    model=model_name,
                    usage=final_usage,
                    status=stream_status,
                )
                reconciled_cost = rec.cost_inr
                reconciled_pricing_status = rec.pricing_status
                reconciled_usage_source = rec.usage_source
                reconciled_tokens = rec.total_tokens
                reconciled_in_tokens = rec.input_tokens
                reconciled_out_tokens = rec.output_tokens
            except Exception as exc:
                logger.error(
                    "Failed to reconcile streaming usage request_id=%s error=%s",
                    reservation.request_id,
                    type(exc).__name__,
                )
                await budget_manager.release(reservation)

        if trace_event is not None and tracer is not None and request_started_perf is not None:
            trace_event.provider_duration_ms = round(
                (time.perf_counter() - stream_started_perf) * 1000.0, 3
            )
            trace_event.input_tokens = reconciled_in_tokens
            trace_event.output_tokens = reconciled_out_tokens
            trace_event.total_tokens = reconciled_tokens
            trace_event.usage_source = reconciled_usage_source
            trace_event.pricing_status = reconciled_pricing_status
            trace_event.cost_inr = (
                str(reconciled_cost) if reconciled_pricing_status != "unconfigured" else None
            )
            if stream_status != "completed":
                trace_event.status = "stream_interrupted"
                trace_event.error_code = stream_error_code or "stream_interrupted"
                trace_event.stream_error_stage = (
                    "after_first_chunk" if emitted_parts else "before_first_chunk"
                )
                trace_event.provider_failure_reason = stream_failure_reason
            else:
                trace_event.status = "success"
                trace_event.http_status = 200
            await _safe_enqueue_trace(tracer, trace_event, started_perf=request_started_perf)

        if (
            allow_cache_store
            and stream_status == "completed"
            and not saw_tool_calls
            and finish_reason in ("stop", "length")
            and cache_store is not None
            and embedding_result is not None
            and request_fingerprint is not None
            and emitted_text.strip()
        ):
            synthetic_completion = {
                "id": last_chunk_id,
                "object": "chat.completion",
                "created": last_created,
                "model": model_name,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": emitted_text},
                        "finish_reason": finish_reason,
                    }
                ],
            }
            cacheable, _ = is_response_cacheable(synthetic_completion)
            if cacheable:
                t_store = time.perf_counter()
                try:
                    await cache_store.store(
                        team_id=team_id,
                        embedding=embedding_result.vector,
                        embedding_model=embedding_result.model,
                        embedding_dim=embedding_result.dimensions,
                        request_fingerprint=request_fingerprint,
                        model=model_name,
                        generation_config=generation_config or {},
                        cached_response=synthetic_completion,
                        cache_metadata={
                            "provider": provider_name,
                            "estimated_cost_inr": str(reconciled_cost),
                            "pricing_status": reconciled_pricing_status,
                            "usage_source": reconciled_usage_source,
                            "total_tokens": reconciled_tokens,
                            "source": "stream",
                        },
                        prompt_version=prompt_version,
                        ttl_seconds=cache_ttl_seconds,
                    )
                    store_ms = (time.perf_counter() - t_store) * 1000.0
                    await cache_store.record_metrics(
                        team_id=team_id,
                        store_latency_ms=store_ms,
                        stored=True,
                    )
                except Exception as exc:
                    logger.warning("Failed to cache completed stream error=%s", type(exc).__name__)


@router.post(
    "/chat/completions",
    summary="Create chat completion",
    description=(
        "OpenAI-compatible chat completion endpoint routed through the Tomato AI Gateway pipeline: "
        "Authentication → Rate Limiting → Input Guardrails → Semantic Cache → Budget Reservation → "
        "Provider Routing/Fallback → Output Guardrails → Async Trace.\n\n"
        "Click **Authorize** and provide your team API key (`tmt_...`). "
        "Only `model` and `messages` are required; select an example from the dropdown for "
        "streaming, tool calling, or registered prompt usage."
    ),
)
async def create_chat_completion(
    request: Request,
    body: Annotated[ChatCompletionRequest, Body(openapi_examples=CHAT_COMPLETION_OPENAPI_EXAMPLES)],
    auth: AuthenticatedContext = Depends(authenticate_team),
):
    """Create an OpenAI-compatible chat completion through the full M1–M7 pipeline."""
    request_started_perf = time.perf_counter()
    request_id = f"req_{uuid.uuid4().hex}"
    settings = request.app.state.settings
    selector = request.app.state.selector
    executor = request.app.state.executor
    providers = request.app.state.providers
    rate_limiter = request.app.state.rate_limiter
    budget_manager: BudgetManager = request.app.state.budgets
    embeddings: EmbeddingService = request.app.state.embeddings
    cache_store: SemanticCacheStore = request.app.state.cache_store
    guardrails: GuardrailsEngine = request.app.state.guardrails
    tracer: TraceProducer | None = getattr(request.app.state, "tracer", None)
    guardrail_policy: TeamGuardrailPolicy = auth.guardrail_policy or TeamGuardrailPolicy()

    eval_run_id = _parse_optional_uuid(request.headers.get("X-Tomato-Eval-Run-Id"))
    eval_combo_id = _parse_optional_uuid(request.headers.get("X-Tomato-Eval-Combo-Id"))
    trace = TraceEvent(
        request_id=request_id,
        timestamp=(tracer.build_now_iso() if tracer is not None else ""),
        endpoint="/v1/chat/completions",
        http_status=200,
        status="success",
        requested_model=body.model,
        team_id=str(auth.team_id),
        api_key_id=str(auth.api_key_id),
        api_key_prefix=auth.key_prefix,
        request_type="eval" if eval_run_id else "chat_completion",
        is_streaming=bool(body.stream),
        eval_run_id=eval_run_id,
        eval_combination_id=eval_combo_id,
    )

    # 1. Per-API-key distributed RPM rate limiting (post-auth).
    rl = await rate_limiter.check_and_consume(
        auth.api_key_id,
        rpm_limit=auth.effective_rpm_limit,
    )
    rl_headers = {
        "X-Tomato-Request-Id": request_id,
        "X-RateLimit-Limit": str(rl.limit),
        "X-RateLimit-Remaining": str(rl.remaining),
    }
    if not rl.allowed:
        if rl.service_unavailable:
            trace.http_status = 503
            trace.status = "provider_error"
            trace.error_code = "rate_limiter_unavailable"
            await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
            return _error_response(
                message="Rate limiting service is temporarily unavailable. Please retry shortly.",
                error_type="service_unavailable",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code="rate_limiter_unavailable",
                headers={
                    "X-Tomato-Request-Id": request_id,
                    "Retry-After": str(rl.retry_after_seconds),
                },
            )
        trace.http_status = 429
        trace.status = "rate_limited"
        trace.error_code = "rate_limit_exceeded"
        await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
        return _error_response(
            message=(
                f"Rate limit exceeded for API key ({rl.limit} requests/minute). "
                f"Retry after {rl.retry_after_seconds}s."
            ),
            error_type="rate_limit_error",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            code="rate_limit_exceeded",
            headers={
                **rl_headers,
                "Retry-After": str(rl.retry_after_seconds),
            },
        )

    raw_payload = body.model_dump(exclude_none=True)
    req_headers_dict = dict(request.headers.items())
    prompt_version = request.headers.get("X-Tomato-Prompt-Version")
    guardrail_headers: dict[str, str] = {}

    # 1b. M6 Prompt Registry resolution (strictly team-scoped, before guardrails & cache).
    prompt_ref_dict = raw_payload.pop("prompt", None)
    header_prompt_name = request.headers.get("X-Tomato-Prompt-Name")
    if prompt_ref_dict is not None or header_prompt_name:
        async with request.app.state.db.session_factory() as prompt_session:
            try:
                resolved_prompt = await resolve_team_prompt(
                    prompt_session,
                    team_id=auth.team_id,
                    prompt_ref=prompt_ref_dict,
                    header_prompt_name=header_prompt_name,
                    header_prompt_version=prompt_version,
                )
            except PromptResolutionError as exc:
                trace.http_status = exc.status_code
                trace.status = "client_error"
                trace.error_code = exc.code
                await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
                return _error_response(
                    message=exc.message,
                    error_type="invalid_request_error",
                    status_code=exc.status_code,
                    code=exc.code,
                    headers=rl_headers,
                )
        if resolved_prompt is not None:
            raw_messages = list(raw_payload.get("messages") or [])
            raw_payload["messages"] = [
                {"role": "system", "content": resolved_prompt.rendered_text},
                *raw_messages,
            ]
            # Include exact prompt ID + version in cache fingerprint so versions never collide.
            prompt_version = resolved_prompt.cache_version_tag
            trace.prompt_id = str(resolved_prompt.prompt_id)
            trace.prompt_version = resolved_prompt.version_number
            guardrail_headers["X-Tomato-Prompt-Version"] = (
                f"{resolved_prompt.prompt_name}:v{resolved_prompt.version_number}"
            )

    # 2. M5 Input Guardrails (BEFORE embeddings, semantic cache, budgets, and providers).
    # Note: var_guard flags are also checked carefully — merge any non-blocking flag.
    if isinstance(prompt_ref_dict, dict) and isinstance(prompt_ref_dict.get("variables"), dict):
        var_texts = [
            f"{k}: {v}"
            for k, v in prompt_ref_dict["variables"].items()
            if v is not None and str(v).strip()
        ]
        if var_texts:
            var_guard = guardrails.evaluate_input(
                {"messages": [{"role": "user", "content": "\n".join(var_texts)}]},
                guardrail_policy,
            )
            if var_guard.events:
                await guardrails.persist_events(
                    team_id=auth.team_id,
                    request_id=request_id,
                    events=var_guard.events,
                )
            if not var_guard.allowed:
                trace.http_status = 400
                trace.status = "guardrail_blocked"
                trace.error_code = var_guard.block_code or "guardrail_blocked"
                if trace.error_code == "blocked_topic":
                    trace.blocked_topic_outcome = "blocked"
                elif "injection" in (trace.error_code or ""):
                    trace.prompt_injection_outcome = "blocked"
                trace.pii_detected = bool(var_guard.pii_detected)
                trace.pii_categories = sorted(var_guard.vault.counts.keys())
                await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
                return _error_response(
                    message=var_guard.block_message or "Request refused by guardrails.",
                    error_type="guardrail_error",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    code=var_guard.block_code or "guardrail_blocked",
                    headers={**rl_headers, **guardrail_headers, "X-Tomato-Guardrail": "blocked"},
                )
            if var_guard.pii_detected:
                input_var_pii_detected = True
                trace.pii_detected = True
                trace.pii_categories = sorted(set(trace.pii_categories) | set(var_guard.vault.counts.keys()))
            else:
                input_var_pii_detected = False
            input_var_flags = list(var_guard.flags)
        else:
            input_var_pii_detected = False
            input_var_flags = []
    else:
        input_var_pii_detected = False
        input_var_flags = []

    input_guard = guardrails.evaluate_input(raw_payload, guardrail_policy)
    if input_guard.events:
        await guardrails.persist_events(
            team_id=auth.team_id,
            request_id=request_id,
            events=input_guard.events,
        )
    if input_guard.pii_detected:
        trace.pii_detected = True
        trace.pii_categories = sorted(set(trace.pii_categories) | set(input_guard.vault.counts.keys()))
    if not input_guard.allowed:
        trace.http_status = 400
        trace.status = "guardrail_blocked"
        trace.error_code = input_guard.block_code or "guardrail_blocked"
        if trace.error_code == "blocked_topic":
            trace.blocked_topic_outcome = "blocked"
        elif "injection" in (trace.error_code or ""):
            trace.prompt_injection_outcome = "blocked"
        await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
        return _error_response(
            message=input_guard.block_message or "Request refused by guardrails.",
            error_type="guardrail_error",
            status_code=status.HTTP_400_BAD_REQUEST,
            code=input_guard.block_code or "guardrail_blocked",
            headers={**rl_headers, **guardrail_headers, "X-Tomato-Guardrail": "blocked"},
        )

    payload = input_guard.sanitized_payload
    merged_flags = list(dict.fromkeys([*input_var_flags, *input_guard.flags]))
    if "prompt_injection_flagged" in merged_flags:
        trace.prompt_injection_outcome = "flagged"
    if guardrail_policy.blocked_topics and trace.blocked_topic_outcome is None:
        trace.blocked_topic_outcome = "allowed"
    if guardrail_policy.prompt_injection_protection_enabled and trace.prompt_injection_outcome is None:
        trace.prompt_injection_outcome = "allowed"
    if merged_flags:
        guardrail_headers["X-Tomato-Guardrail-Flag"] = ",".join(merged_flags)

    # 3. M4 Semantic Cache Lookup (skipped automatically if PII was detected or flagged!).
    cache_header = "BYPASS"
    embedding_result: EmbeddingResult | None = None
    request_fingerprint: str | None = None
    generation_config: dict[str, Any] | None = None
    can_use_cache = (
        settings.semantic_cache_enabled
        and auth.cache_enabled
        and embeddings.is_configured
        and not input_guard.pii_detected
        and not input_var_pii_detected
        and "prompt_injection_flagged" not in merged_flags
    )
    if can_use_cache:
        eligibility = evaluate_request_eligibility(
            payload,
            headers=req_headers_dict,
            prompt_version=prompt_version,
            max_temperature=settings.cache_max_temperature,
        )
        if eligibility.eligible and eligibility.prompt_text and eligibility.request_fingerprint:
            request_fingerprint = eligibility.request_fingerprint
            generation_config = eligibility.generation_config
            t_emb = time.perf_counter()
            emb_ms = 0.0
            search_ms = 0.0
            try:
                embedding_result = await embeddings.embed(eligibility.prompt_text)
                emb_ms = (time.perf_counter() - t_emb) * 1000.0
                t_search = time.perf_counter()
                hit = await cache_store.lookup(
                    team_id=auth.team_id,
                    embedding=embedding_result.vector,
                    embedding_model=embedding_result.model,
                    embedding_dim=embedding_result.dimensions,
                    request_fingerprint=request_fingerprint,
                    similarity_threshold=auth.cache_similarity_threshold,
                    top_k=settings.cache_top_k,
                )
                search_ms = (time.perf_counter() - t_search) * 1000.0
                trace.cache_lookup_ms = round(emb_ms + search_ms, 3)

                if hit is not None and (not body.stream or can_replay_as_sse(hit.cached_response)):
                    trace.cache_outcome = "hit"
                    trace.cache_similarity = round(float(hit.similarity), 4)
                    trace.selected_model = hit.model
                    trace.cache_savings_estimate_inr = (
                        str(hit.estimated_savings_inr)
                        if hit.estimated_savings_inr is not None
                        else None
                    )
                    trace.http_status = 200
                    trace.status = "success"
                    strict_err = await _safe_enqueue_trace(
                        tracer, trace, started_perf=request_started_perf
                    )
                    if strict_err is not None:
                        return strict_err
                    await cache_store.record_metrics(
                        team_id=auth.team_id,
                        hit=True,
                        embedding_latency_ms=emb_ms,
                        search_latency_ms=search_ms,
                        estimated_savings_inr=hit.estimated_savings_inr,
                    )
                    hit_headers = {
                        **rl_headers,
                        **guardrail_headers,
                        "X-Tomato-Cache": "HIT",
                        "X-Tomato-Cache-Similarity": f"{hit.similarity:.4f}",
                        "X-Tomato-Cache-Entry-Id": str(hit.entry_id),
                        "X-Tomato-Model": hit.model,
                    }
                    if body.stream:
                        return StreamingResponse(
                            replay_cached_response_as_sse(hit.cached_response),
                            media_type="text/event-stream",
                            headers={
                                **hit_headers,
                                "Cache-Control": "no-cache",
                                "Connection": "keep-alive",
                                "X-Accel-Buffering": "no",
                            },
                        )
                    return JSONResponse(content=hit.cached_response, headers=hit_headers)

                cache_header = "MISS"
                trace.cache_outcome = "miss"
                await cache_store.record_metrics(
                    team_id=auth.team_id,
                    miss=True,
                    embedding_latency_ms=emb_ms,
                    search_latency_ms=search_ms,
                )
            except EmbeddingError as exc:
                logger.warning("Cache embedding skipped team=%s error=%s", auth.team_slug, exc)
                cache_header = "BYPASS"
                await cache_store.record_metrics(team_id=auth.team_id, error=True)
            except Exception as exc:
                logger.warning(
                    "Semantic cache lookup failed team=%s error=%s (falling through).",
                    auth.team_slug,
                    type(exc).__name__,
                )
                cache_header = "BYPASS"
                embedding_result = None
                await cache_store.record_metrics(team_id=auth.team_id, error=True)

    # 4. Build M2 policy candidate chain.
    snapshots = await executor.snapshots_for(list(providers.all().keys()))
    try:
        policy, candidates = selector.build_candidate_chain(
            body.model,
            team_default_provider=auth.default_provider,
            routing_policy=auth.routing_policy,
            snapshots=snapshots,
        )
    except ModelSelectionError as exc:
        trace.http_status = 400
        trace.status = "client_error"
        trace.error_code = exc.code
        await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
        return _error_response(
            message=exc.message,
            error_type="invalid_request_error",
            status_code=status.HTTP_400_BAD_REQUEST,
            code=exc.code,
            headers={**rl_headers, **guardrail_headers, "X-Tomato-Cache": cache_header},
        )
    trace.routing_policy = policy.value
    primary_provider_name = candidates[0].provider.name if candidates else None

    raw_chaos = request.headers.get("X-Tomato-Chaos")
    chaos_fail_provider: str | None = None
    if raw_chaos:
        if settings.effective_chaos_enabled:
            chaos_fail_provider = parse_chaos_fail_provider(raw_chaos)
        else:
            logger.warning("Ignoring X-Tomato-Chaos header (disabled in %s).", settings.environment)

    # 5. Atomic pre-flight budget reservation (only on cache miss/bypass).
    reservation: ReservationHandle | None = None
    eligible_targets: list[tuple[str, str]] = []
    if settings.budget_enforcement_enabled and candidates:
        primary_candidate = candidates[0]
        est_input, est_output = estimate_request_tokens(
            payload,
            default_completion_reserve=settings.default_completion_token_reserve,
        )
        if policy.value in ("openai_only", "gemini_only") or not settings.routing_fallback_enabled:
            eligible_targets = [(primary_candidate.provider.name, primary_candidate.resolved_model)]
        else:
            eligible_targets = [
                (c.provider.name, c.resolved_model)
                for c in candidates
                if c.provider.is_configured
            ] or [(primary_candidate.provider.name, primary_candidate.resolved_model)]

        try:
            reservation = await budget_manager.reserve(
                request_id=request_id,
                team_id=auth.team_id,
                api_key_id=auth.api_key_id,
                provider=primary_candidate.provider.name,
                model=primary_candidate.resolved_model,
                estimated_input_tokens=est_input,
                reserved_output_tokens=est_output,
                candidate_targets=eligible_targets,
            )
        except PricingUnavailableError as exc:
            trace.http_status = 503
            trace.status = "provider_error"
            trace.error_code = exc.code
            await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
            return _error_response(
                message=exc.message,
                error_type="service_unavailable",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code=exc.code,
                headers={**rl_headers, **guardrail_headers, "X-Tomato-Cache": cache_header},
            )
        except BudgetExceededError as exc:
            trace.http_status = 429
            trace.status = "budget_exceeded"
            trace.error_code = exc.code
            await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
            err_headers = {**rl_headers, **guardrail_headers, "X-Tomato-Cache": cache_header}
            if exc.retry_after_seconds:
                err_headers["Retry-After"] = str(exc.retry_after_seconds)
            return _error_response(
                message=exc.message,
                error_type="insufficient_quota",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                code=exc.code,
                headers=err_headers,
            )

    # 6a. Streaming SSE path.
    if body.stream:
        try:
            stream_exec = await executor.open_stream(
                candidates,
                payload,
                policy=policy,
                chaos_fail_provider=chaos_fail_provider,
            )
        except AllProvidersUnavailableError as exc:
            if reservation is not None:
                await budget_manager.release(reservation)
            trace.http_status = exc.status_code
            trace.status = "provider_error"
            trace.error_code = exc.code
            trace.stream_error_stage = "before_first_chunk"
            trace.provider_failure_reason = f"{exc.code}: {exc.message}"
            trace.circuit_breaker_outcome = "open_or_exhausted"
            await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
            err_headers = {**rl_headers, **guardrail_headers, "X-Tomato-Cache": cache_header}
            if exc.retry_after_seconds:
                err_headers["Retry-After"] = str(exc.retry_after_seconds)
            return _error_response(
                message=exc.message,
                error_type=exc.error_type,
                status_code=exc.status_code,
                code=exc.code,
                headers=err_headers,
            )
        except ProviderError as exc:
            if reservation is not None:
                await budget_manager.release(reservation)
            trace.http_status = exc.status_code
            trace.status = "provider_error"
            trace.error_code = exc.code
            trace.stream_error_stage = "before_first_chunk"
            trace.provider_failure_reason = f"{exc.code}: {exc.message}"
            await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
            err_headers = {**rl_headers, **guardrail_headers, "X-Tomato-Cache": cache_header}
            if exc.retry_after_seconds is not None and exc.status_code == 429:
                err_headers["Retry-After"] = str(max(1, int(exc.retry_after_seconds)))
            return _error_response(
                message=exc.message,
                error_type=exc.error_type,
                status_code=exc.status_code,
                code=exc.code,
                headers=err_headers,
            )

        trace.selected_provider = stream_exec.provider_name
        trace.selected_model = stream_exec.resolved_model
        trace.routing_policy = stream_exec.routing_policy
        trace.attempt_count = stream_exec.attempts
        trace.retry_count = max(0, stream_exec.attempts - 1)
        trace.fallback_used = stream_exec.fallback_used
        if stream_exec.fallback_used:
            trace.fallback_provider = stream_exec.provider_name
            trace.fallback_model = stream_exec.resolved_model
        trace.circuit_breaker_outcome = "closed"

        stream_headers = {
            **rl_headers,
            **guardrail_headers,
            "X-Tomato-Cache": cache_header,
            "X-Tomato-Provider": stream_exec.provider_name,
            "X-Tomato-Model": stream_exec.resolved_model,
            "X-Tomato-Routing-Policy": stream_exec.routing_policy,
            "X-Tomato-Attempts": str(stream_exec.attempts),
            "X-Tomato-Fallback-Used": str(stream_exec.fallback_used).lower(),
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
        if chaos_fail_provider:
            stream_headers["X-Tomato-Chaos-Triggered"] = f"fail-provider={chaos_fail_provider}"
        return StreamingResponse(
            _sse_event_stream(
                stream_exec.chunks,
                team_id=auth.team_id,
                provider_name=stream_exec.provider_name,
                model_name=stream_exec.resolved_model,
                request_payload=payload,
                budget_manager=budget_manager if reservation is not None else None,
                reservation=reservation,
                cache_store=cache_store if (can_use_cache and embedding_result is not None) else None,
                embedding_result=embedding_result,
                request_fingerprint=request_fingerprint,
                generation_config=generation_config,
                prompt_version=prompt_version,
                cache_ttl_seconds=auth.cache_ttl_seconds,
                allow_cache_store=not input_guard.pii_detected,
                tracer=tracer,
                trace_event=trace,
                request_started_perf=request_started_perf,
            ),
            media_type="text/event-stream",
            headers=stream_headers,
        )

    # 6b. Non-streaming path.
    provider_call_started = time.perf_counter()
    try:
        result = await executor.execute_chat_completion(
            candidates,
            payload,
            policy=policy,
            chaos_fail_provider=chaos_fail_provider,
        )
    except AllProvidersUnavailableError as exc:
        if reservation is not None:
            await budget_manager.release(reservation)
        trace.provider_duration_ms = round((time.perf_counter() - provider_call_started) * 1000.0, 3)
        trace.http_status = exc.status_code
        trace.status = "provider_error"
        trace.error_code = exc.code
        trace.provider_failure_reason = f"{exc.code}: {exc.message}"
        trace.circuit_breaker_outcome = "open_or_exhausted"
        await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
        err_headers = {**rl_headers, **guardrail_headers, "X-Tomato-Cache": cache_header}
        if exc.retry_after_seconds:
            err_headers["Retry-After"] = str(exc.retry_after_seconds)
        return _error_response(
            message=exc.message,
            error_type=exc.error_type,
            status_code=exc.status_code,
            code=exc.code,
            headers=err_headers,
        )
    except ProviderError as exc:
        if reservation is not None:
            await budget_manager.release(reservation)
        trace.provider_duration_ms = round((time.perf_counter() - provider_call_started) * 1000.0, 3)
        trace.http_status = exc.status_code
        trace.status = "provider_error"
        trace.error_code = exc.code
        trace.provider_failure_reason = f"{exc.code}: {exc.message}"
        await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
        err_headers = {**rl_headers, **guardrail_headers, "X-Tomato-Cache": cache_header}
        if exc.retry_after_seconds is not None and exc.status_code == 429:
            err_headers["Retry-After"] = str(max(1, int(exc.retry_after_seconds)))
        return _error_response(
            message=exc.message,
            error_type=exc.error_type,
            status_code=exc.status_code,
            code=exc.code,
            headers=err_headers,
        )

    trace.provider_duration_ms = round(float(result.latency_ms), 3)
    trace.selected_provider = result.provider_name
    trace.selected_model = result.resolved_model
    trace.routing_policy = result.routing_policy
    trace.attempt_count = result.attempts
    trace.retry_count = max(0, result.attempts - 1)
    trace.fallback_used = result.fallback_used
    if result.fallback_used and result.provider_name != primary_provider_name:
        trace.fallback_provider = result.provider_name
        trace.fallback_model = result.resolved_model
    trace.circuit_breaker_outcome = "closed"

    usage_source = "unavailable"
    reconciled_cost = Decimal("0.000000")
    reconciled_pricing_status = "unconfigured"
    reconciled_tokens = 0
    if reservation is not None:
        actual_usage = extract_provider_usage(result.response)
        reconciled = await budget_manager.reconcile(
            reservation,
            provider=result.provider_name,
            model=result.resolved_model,
            usage=actual_usage,
            status="completed",
        )
        usage_source = reconciled.usage_source
        reconciled_cost = reconciled.cost_inr
        reconciled_pricing_status = reconciled.pricing_status
        reconciled_tokens = reconciled.total_tokens
        trace.input_tokens = reconciled.input_tokens
        trace.output_tokens = reconciled.output_tokens
        trace.total_tokens = reconciled.total_tokens
        trace.usage_source = reconciled.usage_source
        trace.pricing_status = reconciled.pricing_status
        trace.cost_inr = (
            str(reconciled.cost_inr) if reconciled.pricing_status != "unconfigured" else None
        )
    else:
        raw_usage = extract_provider_usage(result.response)
        if raw_usage is not None:
            trace.input_tokens = raw_usage.input_tokens
            trace.output_tokens = raw_usage.output_tokens
            trace.total_tokens = raw_usage.total_tokens
            trace.usage_source = raw_usage.source

    # 7. M5 Output Guardrails (PII redaction, optional safe restore, optional JSON Schema validation).
    json_repaired = False
    active_response = result.response
    requested_schema = (
        extract_requested_json_schema(
            raw_payload,
            header_schema_json=request.headers.get("X-Tomato-Json-Schema"),
        )
        if guardrail_policy.json_schema_validation_enabled
        else None
    )

    if requested_schema is not None:
        raw_content = (
            (active_response.get("choices") or [{}])[0].get("message", {}).get("content")
            if active_response.get("choices")
            else None
        )
        validation = validate_json_output(raw_content, requested_schema)
        if not validation.valid:
            if guardrail_policy.json_schema_repair_enabled:
                repair_req_id = f"{request_id}_repair"
                repair_payload = dict(payload)
                repair_payload["messages"] = build_repair_messages(
                    payload.get("messages") or [],
                    raw_content or "",
                    requested_schema,
                    validation.errors,
                )
                repair_res: ReservationHandle | None = None
                if settings.budget_enforcement_enabled and candidates:
                    r_in, r_out = estimate_request_tokens(
                        repair_payload,
                        default_completion_reserve=settings.default_completion_token_reserve,
                    )
                    try:
                        repair_res = await budget_manager.reserve(
                            request_id=repair_req_id,
                            team_id=auth.team_id,
                            api_key_id=auth.api_key_id,
                            provider=candidates[0].provider.name,
                            model=candidates[0].resolved_model,
                            estimated_input_tokens=r_in,
                            reserved_output_tokens=r_out,
                            candidate_targets=eligible_targets or None,
                        )
                    except (BudgetExceededError, PricingUnavailableError) as exc:
                        await guardrails.persist_events(
                            team_id=auth.team_id,
                            request_id=request_id,
                            events=[
                                PendingGuardrailEvent(
                                    "output",
                                    "json_schema_failed",
                                    "blocked",
                                    f"Repair skipped: {type(exc).__name__}",
                                )
                            ],
                        )
                        return _error_response(
                            message=f"Output failed JSON Schema validation and repair could not run: {exc.message}",
                            error_type="validation_error",
                            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            code="json_schema_validation_failed",
                            headers={**rl_headers, **guardrail_headers, "X-Tomato-Cache": cache_header},
                        )
                try:
                    repair_result = await executor.execute_chat_completion(
                        candidates,
                        repair_payload,
                        policy=policy,
                        chaos_fail_provider=chaos_fail_provider,
                    )
                    if repair_res is not None:
                        await budget_manager.reconcile(
                            repair_res,
                            provider=repair_result.provider_name,
                            model=repair_result.resolved_model,
                            usage=extract_provider_usage(repair_result.response),
                            status="completed",
                        )
                    repair_content = (
                        (repair_result.response.get("choices") or [{}])[0].get("message", {}).get("content")
                        if repair_result.response.get("choices")
                        else None
                    )
                    validation = validate_json_output(repair_content, requested_schema)
                    if validation.valid:
                        active_response = repair_result.response
                        json_repaired = True
                        trace.json_schema_outcome = "repaired"
                        trace.repair_retry_outcome = "succeeded"
                        await guardrails.persist_events(
                            team_id=auth.team_id,
                            request_id=request_id,
                            events=[
                                PendingGuardrailEvent(
                                    "output",
                                    "json_schema_repair",
                                    "repaired",
                                    "Single controlled repair retry succeeded.",
                                )
                            ],
                        )
                except ProviderError:
                    if repair_res is not None:
                        await budget_manager.release(repair_res)

            if not validation.valid:
                trace.http_status = 422
                trace.status = "guardrail_blocked"
                trace.error_code = "json_schema_validation_failed"
                trace.json_schema_outcome = "failed"
                if guardrail_policy.json_schema_repair_enabled:
                    trace.repair_retry_outcome = "failed"
                await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
                await guardrails.persist_events(
                    team_id=auth.team_id,
                    request_id=request_id,
                    events=[
                        PendingGuardrailEvent(
                            "output",
                            "json_schema_failed",
                            "blocked",
                            f"Schema validation failed: {'; '.join(validation.errors)[:180]}",
                        )
                    ],
                )
                return _error_response(
                    message=f"Output failed JSON Schema validation: {'; '.join(validation.errors)}",
                    error_type="validation_error",
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    code="json_schema_validation_failed",
                    headers={**rl_headers, **guardrail_headers, "X-Tomato-Cache": cache_header},
                )

    out_guard = guardrails.sanitize_output(
        active_response,
        policy=guardrail_policy,
        vault=input_guard.vault,
    )
    if out_guard.events:
        await guardrails.persist_events(
            team_id=auth.team_id,
            request_id=request_id,
            events=out_guard.events,
        )
    active_response = out_guard.sanitized_response
    if out_guard.flags:
        existing_flag = guardrail_headers.get("X-Tomato-Guardrail-Flag")
        combined = ",".join(filter(None, [existing_flag, *out_guard.flags]))
        guardrail_headers["X-Tomato-Guardrail-Flag"] = combined
        trace.output_redaction_outcome = "redacted" if any("redacted" in f for f in out_guard.flags) else "flagged"
    elif guardrail_policy.pii_redaction_enabled:
        trace.output_redaction_outcome = "clean"
    if requested_schema is not None and trace.json_schema_outcome is None:
        trace.json_schema_outcome = "valid"

    # 8. Store eligible, safe completed response in semantic cache.
    if (
        can_use_cache
        and out_guard.safe_to_cache
        and embedding_result is not None
        and request_fingerprint is not None
    ):
        cacheable, _ = is_response_cacheable(active_response)
        if cacheable:
            t_store = time.perf_counter()
            try:
                await cache_store.store(
                    team_id=auth.team_id,
                    embedding=embedding_result.vector,
                    embedding_model=embedding_result.model,
                    embedding_dim=embedding_result.dimensions,
                    request_fingerprint=request_fingerprint,
                    model=result.resolved_model,
                    generation_config=generation_config or {},
                    cached_response=active_response,
                    cache_metadata={
                        "provider": result.provider_name,
                        "estimated_cost_inr": str(reconciled_cost),
                        "pricing_status": reconciled_pricing_status,
                        "usage_source": usage_source,
                        "total_tokens": reconciled_tokens,
                        "source": "completion",
                    },
                    prompt_version=prompt_version,
                    ttl_seconds=auth.cache_ttl_seconds,
                )
                store_ms = (time.perf_counter() - t_store) * 1000.0
                await cache_store.record_metrics(
                    team_id=auth.team_id,
                    store_latency_ms=store_ms,
                    stored=True,
                )
            except Exception as exc:
                logger.warning("Failed to store semantic cache entry error=%s", type(exc).__name__)

    trace.http_status = 200
    trace.status = "success"
    strict_err = await _safe_enqueue_trace(tracer, trace, started_perf=request_started_perf)
    if strict_err is not None:
        return strict_err

    resp_headers = {
        **rl_headers,
        **guardrail_headers,
        "X-Tomato-Cache": cache_header,
        "X-Tomato-Provider": result.provider_name,
        "X-Tomato-Model": result.resolved_model,
        "X-Tomato-Routing-Policy": result.routing_policy,
        "X-Tomato-Attempts": str(result.attempts),
        "X-Tomato-Fallback-Used": str(result.fallback_used).lower(),
        "X-Tomato-Usage-Source": usage_source,
    }
    if json_repaired:
        resp_headers["X-Tomato-Json-Repaired"] = "true"
    if chaos_fail_provider:
        resp_headers["X-Tomato-Chaos-Triggered"] = f"fail-provider={chaos_fail_provider}"
    return JSONResponse(content=active_response, headers=resp_headers)
