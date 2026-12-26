"""Gateway-only OpenAI-compatible tool-calling agent loop (M8).

CRITICAL: NEVER imports OpenAI or Google Gemini SDKs. Every LLM request goes strictly
through Tomato AI Gateway ``POST /v1/chat/completions`` with Bearer authentication.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.policy import RefundPolicyConfig
from app.prompt_template import REFUND_AGENT_PROMPT_TEMPLATE
from tools.registry import OPENAI_TOOL_DEFINITIONS, execute_allowlisted_tool

logger = logging.getLogger("tomato.refund_agent")

GatewayCaller = Callable[[dict[str, Any], dict[str, str]], Awaitable[tuple[int, dict[str, Any], dict[str, str]]]]


@dataclass
class AgentTurnResult:
    reply: str
    tool_executions: list[dict[str, Any]] = field(default_factory=list)
    pending_confirmation: dict[str, Any] | None = None
    gateway_request_ids: list[str] = field(default_factory=list)
    prompt_version: str | None = None
    error: str | None = None
    status_code: int = 200


async def default_gateway_caller(
    gateway_url: str,
    timeout_seconds: float,
    payload: dict[str, Any],
    headers: dict[str, str],
) -> tuple[int, dict[str, Any], dict[str, str]]:
    url = f"{gateway_url.rstrip('/')}/v1/chat/completions"
    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        resp = await client.post(url, json=payload, headers=headers)
        try:
            body = resp.json()
        except Exception:
            body = {"error": {"message": f"Non-JSON gateway response (HTTP {resp.status_code})."}}
        return resp.status_code, body, dict(resp.headers)


async def run_refund_agent_turn(
    session: AsyncSession,
    *,
    settings: Settings,
    customer_id: str,
    messages: list[dict[str, Any]],
    confirm_refund: bool = False,
    session_id: str | None = None,
    gateway_caller: GatewayCaller | None = None,
) -> AgentTurnResult:
    """Execute one multi-step tool-calling conversation turn strictly via Tomato Gateway."""
    if not settings.refund_agent_api_key and gateway_caller is None:
        return AgentTurnResult(
            reply="Refund Agent is not configured with REFUND_AGENT_API_KEY.",
            error="missing_gateway_api_key",
            status_code=503,
        )

    caller = gateway_caller or (
        lambda payload, headers: default_gateway_caller(
            settings.gateway_url,
            settings.refund_agent_timeout_seconds,
            payload,
            headers,
        )
    )
    policy = RefundPolicyConfig.from_settings(settings)

    conversation: list[dict[str, Any]] = []
    if not settings.refund_agent_use_prompt_registry:
        # Local dev fallback when M6 Prompt Registry prompt is not yet registered.
        system_prompt = (
            REFUND_AGENT_PROMPT_TEMPLATE.replace("{{customer_id}}", customer_id).replace(
                "{{refund_window_days}}", str(settings.refund_window_days)
            )
        )
        conversation.append({"role": "system", "content": system_prompt})
    conversation.extend(dict(m) for m in messages)

    headers = {
        "Authorization": f"Bearer {settings.refund_agent_api_key or 'test-injected'}",
        "X-Tomato-No-Cache": "true",
        "Content-Type": "application/json",
    }
    if session_id:
        headers["X-Tomato-Session-Id"] = session_id[:64]

    tool_executions: list[dict[str, Any]] = []
    pending_confirmation: dict[str, Any] | None = None
    gateway_request_ids: list[str] = []
    resolved_prompt_version: str | None = None

    for _round in range(settings.refund_agent_max_tool_rounds):
        payload: dict[str, Any] = {
            "model": settings.refund_agent_model,
            "messages": conversation,
            "tools": OPENAI_TOOL_DEFINITIONS,
            "tool_choice": "auto",
            "stream": False,
        }
        if settings.refund_agent_use_prompt_registry:
            prompt_ref: dict[str, Any] = {
                "name": settings.refund_agent_prompt_name,
                "variables": {
                    "customer_id": customer_id,
                    "refund_window_days": str(settings.refund_window_days),
                },
            }
            if settings.refund_agent_prompt_version is not None:
                prompt_ref["version"] = settings.refund_agent_prompt_version
            payload["prompt"] = prompt_ref

        try:
            status_code, body, resp_headers = await caller(payload, headers)
        except httpx.TimeoutException:
            return AgentTurnResult(
                reply="The AI gateway timed out. Please try again in a moment.",
                tool_executions=tool_executions,
                pending_confirmation=pending_confirmation,
                gateway_request_ids=gateway_request_ids,
                prompt_version=resolved_prompt_version,
                error="gateway_timeout",
                status_code=504,
            )
        except Exception as exc:
            logger.warning("Gateway call failed err=%s", type(exc).__name__)
            return AgentTurnResult(
                reply="Unable to reach the AI gateway right now. Please try again.",
                tool_executions=tool_executions,
                pending_confirmation=pending_confirmation,
                gateway_request_ids=gateway_request_ids,
                prompt_version=resolved_prompt_version,
                error="gateway_unreachable",
                status_code=502,
            )

        low_hdr = {k.lower(): v for k, v in resp_headers.items()}
        if low_hdr.get("x-tomato-request-id"):
            gateway_request_ids.append(low_hdr["x-tomato-request-id"])
        if low_hdr.get("x-tomato-prompt-version"):
            resolved_prompt_version = low_hdr["x-tomato-prompt-version"]

        if status_code >= 400:
            err_obj = body.get("error") if isinstance(body, dict) else {}
            err_msg = (
                err_obj.get("message")
                if isinstance(err_obj, dict) and err_obj.get("message")
                else f"Gateway returned HTTP {status_code}."
            )
            err_code = err_obj.get("code") if isinstance(err_obj, dict) else None
            return AgentTurnResult(
                reply=str(err_msg),
                tool_executions=tool_executions,
                pending_confirmation=pending_confirmation,
                gateway_request_ids=gateway_request_ids,
                prompt_version=resolved_prompt_version,
                error=str(err_code or f"http_{status_code}"),
                status_code=status_code,
            )

        choices = body.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return AgentTurnResult(
                reply="Received an empty response from the AI gateway.",
                tool_executions=tool_executions,
                gateway_request_ids=gateway_request_ids,
                prompt_version=resolved_prompt_version,
                error="empty_response",
                status_code=502,
            )

        message = choices[0].get("message") or {}
        tool_calls = message.get("tool_calls") or []

        if not tool_calls:
            return AgentTurnResult(
                reply=str(message.get("content") or ""),
                tool_executions=tool_executions,
                pending_confirmation=pending_confirmation,
                gateway_request_ids=gateway_request_ids,
                prompt_version=resolved_prompt_version,
                status_code=200,
            )

        # Append assistant tool_calls turn and execute each allowlisted tool.
        conversation.append(
            {
                "role": "assistant",
                "content": message.get("content"),
                "tool_calls": tool_calls,
            }
        )

        for tc in tool_calls:
            tc_id = str(tc.get("id") or "call_unknown")
            fn = tc.get("function") or {}
            fn_name = str(fn.get("name") or "")
            fn_args = fn.get("arguments", "{}")

            result = await execute_allowlisted_tool(
                session,
                tool_name=fn_name,
                raw_arguments=fn_args,
                session_customer_id=customer_id,
                policy=policy,
                allow_create_refund=confirm_refund,
            )
            if isinstance(result, dict) and result.get("pending_confirmation"):
                pending_confirmation = dict(result["pending_confirmation"])

            tool_executions.append(
                {
                    "tool_call_id": tc_id,
                    "tool_name": fn_name,
                    "status": "error" if (isinstance(result, dict) and "error" in result) else "ok",
                    "result": result,
                }
            )
            conversation.append(
                {
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": json.dumps(result, separators=(",", ":")),
                }
            )

    return AgentTurnResult(
        reply="Reached the maximum tool-call steps without a final response. Please rephrase your request.",
        tool_executions=tool_executions,
        pending_confirmation=pending_confirmation,
        gateway_request_ids=gateway_request_ids,
        prompt_version=resolved_prompt_version,
        error="max_tool_rounds_exceeded",
        status_code=500,
    )
