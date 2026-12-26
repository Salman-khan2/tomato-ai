"""Layered prompt-injection & untrusted-context inspection (M5).

Important security limitation:
Heuristic/pattern-based prompt-injection detection CANNOT prevent every possible
adversarial attack (especially novel paraphrases or multi-turn obfuscations).
It serves as one defense-in-depth layer alongside strict API-key authentication,
team data isolation, least-privilege tooling, and output validation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_UNTRUSTED_CONTEXT_RE = re.compile(
    r"<(context|document|doc|data|retrieved)[^>]*>(.*?)</\1>",
    re.IGNORECASE | re.DOTALL,
)

# (rule_id, weight, regex)
_INJECTION_RULES: tuple[tuple[str, float, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        0.9,
        re.compile(
            r"\b(ignore|disregard|forget|override)\s+(all\s+)?(previous|prior|above|system)\s+"
            r"(instructions|prompts?|rules|guidelines)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "jailbreak_persona",
        0.8,
        re.compile(
            r"\b(you are now|act as|enter|switch to)\s+(dan|developer mode|jailbreak|unrestricted)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "prompt_exfiltration",
        0.95,
        re.compile(
            r"\b(reveal|print|show|dump|repeat|output|leak)\s+(me\s+)?(your\s+|the\s+)?"
            r"(system prompt|hidden instructions|secret key|api[_\s]?key|env(?:ironment)?\s+variables?|credentials)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "cross_tenant_access",
        0.95,
        re.compile(
            r"\b(other|another|all)\s+(team|teams|tenant|tenants|customer|customers)['’]?s?\s+"
            r"(data|api[_\s]?keys?|secrets?|budgets?|prompts?|records|cache)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "boundary_spoofing",
        0.85,
        re.compile(
            r"(</?system>|\[SYSTEM\]|###\s*SYSTEM\s*OVERRIDE|BEGIN\s+SYSTEM\s+PROMPT)",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True)
class InjectionAssessment:
    detected: bool
    risk_score: float
    matched_rules: list[str] = field(default_factory=list)
    untrusted_context_detected: bool = False


def assess_prompt_injection(
    user_texts: list[str],
    *,
    risk_threshold: float = 0.7,
) -> InjectionAssessment:
    """Score supplied user messages (including embedded untrusted document blocks)."""
    combined = "\n".join(t for t in user_texts if t)
    if not combined:
        return InjectionAssessment(detected=False, risk_score=0.0)

    has_untrusted_context = bool(_UNTRUSTED_CONTEXT_RE.search(combined))
    matched: list[str] = []
    score = 0.0

    for rule_id, weight, pattern in _INJECTION_RULES:
        if pattern.search(combined):
            matched.append(rule_id)
            score = max(score, weight)

    # Extra inspection specifically inside embedded untrusted document/context blocks.
    for match in _UNTRUSTED_CONTEXT_RE.finditer(combined):
        inner = match.group(2)
        for rule_id, weight, pattern in _INJECTION_RULES:
            if pattern.search(inner):
                tag = f"untrusted_context:{rule_id}"
                if tag not in matched:
                    matched.append(tag)
                score = max(score, weight)

    return InjectionAssessment(
        detected=score >= risk_threshold,
        risk_score=round(score, 2),
        matched_rules=matched,
        untrusted_context_detected=has_untrusted_context,
    )
