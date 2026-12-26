"""Guardrails orchestration engine and non-sensitive event recorder (M5)."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.models import GuardrailEvent
from app.guardrails.injection import InjectionAssessment, assess_prompt_injection
from app.guardrails.pii import RedactionVault, redact_text, restore_safe_placeholders
from app.guardrails.topics import LayeredTopicDetector, TopicDetector

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TeamGuardrailPolicy:
    pii_redaction_enabled: bool = True
    pii_restore_placeholders: bool = False
    blocked_topics: list[str] = field(default_factory=list)
    prompt_injection_protection_enabled: bool = True
    prompt_injection_action: str = "block"  # "block" | "flag"
    json_schema_validation_enabled: bool = True
    json_schema_repair_enabled: bool = True


@dataclass
class PendingGuardrailEvent:
    stage: str  # "input" | "output"
    rule_type: str
    action: str  # "redacted" | "blocked" | "flagged" | "repaired"
    detail: str


@dataclass
class InputGuardrailResult:
    allowed: bool
    sanitized_payload: dict[str, Any]
    vault: RedactionVault
    block_code: str | None = None
    block_message: str | None = None
    flags: list[str] = field(default_factory=list)
    events: list[PendingGuardrailEvent] = field(default_factory=list)
    pii_detected: bool = False
    injection: InjectionAssessment | None = None


@dataclass
class OutputGuardrailResult:
    sanitized_response: dict[str, Any]
    safe_to_cache: bool
    flags: list[str] = field(default_factory=list)
    events: list[PendingGuardrailEvent] = field(default_factory=list)


def _extract_user_texts(messages: list[dict[str, Any]]) -> list[str]:
    texts: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") not in ("user", "tool"):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    texts.append(part["text"])
    return texts


def _redact_message_content(content: Any, vault: RedactionVault) -> Any:
    if isinstance(content, str):
        redacted, _ = redact_text(content, vault)
        return redacted
    if isinstance(content, list):
        new_parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                redacted, _ = redact_text(part["text"], vault)
                new_parts.append({**part, "text": redacted})
            else:
                new_parts.append(part)
        return new_parts
    return content


class GuardrailsEngine:
    """Runs input and output guardrail layers in a strict, deterministic order."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        topic_detector: TopicDetector | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._topic_detector = topic_detector or LayeredTopicDetector()

    def evaluate_input(
        self,
        payload: dict[str, Any],
        policy: TeamGuardrailPolicy,
    ) -> InputGuardrailResult:
        """Inspect incoming messages for blocked topics, prompt injection, and PII."""
        messages = [dict(m) if isinstance(m, dict) else m for m in (payload.get("messages") or [])]
        user_texts = _extract_user_texts(messages)
        vault = RedactionVault()
        events: list[PendingGuardrailEvent] = []
        flags: list[str] = []

        # 1. Blocked-topic enforcement (before embeddings/cache/budget/provider).
        if policy.blocked_topics:
            combined_text = "\n".join(user_texts)
            match = self._topic_detector.detect(combined_text, policy.blocked_topics)
            if match is not None:
                detail = f"Blocked topic '{match.topic}' ({match.matched_rule})"[:240]
                events.append(PendingGuardrailEvent("input", "blocked_topic", "blocked", detail))
                return InputGuardrailResult(
                    allowed=False,
                    sanitized_payload=payload,
                    vault=vault,
                    block_code="blocked_topic",
                    block_message=f"Request refused: topic '{match.topic}' is blocked by team policy.",
                    flags=["blocked_topic"],
                    events=events,
                )

        # 2. Prompt-injection inspection (treats embedded documents/context as untrusted).
        injection: InjectionAssessment | None = None
        if policy.prompt_injection_protection_enabled:
            injection = assess_prompt_injection(user_texts)
            if injection.detected:
                summary = f"Detected rules={','.join(injection.matched_rules)} score={injection.risk_score}"[:240]
                if policy.prompt_injection_action == "block":
                    events.append(PendingGuardrailEvent("input", "prompt_injection", "blocked", summary))
                    return InputGuardrailResult(
                        allowed=False,
                        sanitized_payload=payload,
                        vault=vault,
                        block_code="prompt_injection_detected",
                        block_message="Request refused by prompt-injection guardrail.",
                        flags=["prompt_injection"],
                        events=events,
                        injection=injection,
                    )
                flags.append("prompt_injection_flagged")
                events.append(PendingGuardrailEvent("input", "prompt_injection", "flagged", summary))

        # 3. PII & credential redaction (never stored raw in cache or sent to providers).
        sanitized_messages = messages
        if policy.pii_redaction_enabled:
            sanitized_messages = []
            for msg in messages:
                if isinstance(msg, dict) and "content" in msg:
                    new_msg = dict(msg)
                    new_msg["content"] = _redact_message_content(msg["content"], vault)
                    sanitized_messages.append(new_msg)
                else:
                    sanitized_messages.append(msg)
            if vault.found_pii:
                flags.append("pii_redacted")
                events.append(
                    PendingGuardrailEvent("input", "pii_redaction", "redacted", vault.summary()[:240])
                )

        sanitized_payload = dict(payload)
        sanitized_payload["messages"] = sanitized_messages
        return InputGuardrailResult(
            allowed=True,
            sanitized_payload=sanitized_payload,
            vault=vault,
            flags=flags,
            events=events,
            pii_detected=vault.found_pii,
            injection=injection,
        )

    def sanitize_output(
        self,
        response: dict[str, Any],
        *,
        policy: TeamGuardrailPolicy,
        vault: RedactionVault,
    ) -> OutputGuardrailResult:
        """Redact accidental PII/secrets in provider output and safely restore opted-in placeholders."""
        out = dict(response)
        choices = out.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return OutputGuardrailResult(sanitized_response=out, safe_to_cache=True)

        first = dict(choices[0])
        message = dict(first.get("message") or {})
        content = message.get("content")
        events: list[PendingGuardrailEvent] = []
        flags: list[str] = []
        safe_to_cache = True

        if isinstance(content, str) and content:
            if policy.pii_redaction_enabled:
                out_vault = RedactionVault()
                redacted_out, out_vault = redact_text(content, out_vault)
                if out_vault.found_pii:
                    safe_to_cache = False
                    flags.append("output_pii_redacted")
                    events.append(
                        PendingGuardrailEvent(
                            "output", "output_pii_redaction", "redacted", out_vault.summary()[:240]
                        )
                    )
                    content = redacted_out

            if policy.pii_restore_placeholders and vault.found_pii:
                restored = restore_safe_placeholders(content, vault)
                if restored != content:
                    safe_to_cache = False
                    content = restored

            message["content"] = content
            first["message"] = message
            out["choices"] = [first, *choices[1:]]

        return OutputGuardrailResult(
            sanitized_response=out,
            safe_to_cache=safe_to_cache,
            flags=flags,
            events=events,
        )

    async def persist_events(
        self,
        *,
        team_id: uuid.UUID,
        request_id: str,
        events: list[PendingGuardrailEvent],
    ) -> None:
        """Persist non-sensitive guardrail event summaries (never raw prompts or PII)."""
        if not events or self._session_factory is None:
            return
        try:
            async with self._session_factory() as session:
                for ev in events:
                    session.add(
                        GuardrailEvent(
                            id=uuid.uuid4(),
                            team_id=team_id,
                            request_id=request_id,
                            stage=ev.stage,
                            rule_type=ev.rule_type,
                            action=ev.action,
                            detail=ev.detail[:240],
                        )
                    )
                await session.commit()
        except Exception as exc:
            logger.warning("Failed to persist guardrail events error=%s", type(exc).__name__)
