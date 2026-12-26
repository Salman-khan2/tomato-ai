"""Deterministic and transparent rubric scoring for M6 evaluations.

Scoring methodology & honest limitations:
- ``deterministic``: exact normalized answer match and/or structured
  ``expected_properties`` checks (``contains``, ``not_contains``, ``min_chars``,
  ``max_chars``, ``regex``, ``json_required_keys``). 100% reproducible.
- ``rubric_heuristic``: keyword/clause overlap against a plain-text rubric when no
  deterministic criterion is provided. Explicitly labeled as heuristic — NOT an
  objective semantic grade or LLM judgement.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

_REDACT_RE = re.compile(
    r"(Bearer\s+[A-Za-z0-9\-._~+/]+=*|sk-[A-Za-z0-9\-_]{10,}|"
    r"tmt_[a-f0-9]{8}_[A-Za-z0-9\-_]+|AIza[0-9A-Za-z\-_]{20,}|"
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b)"
)


@dataclass(frozen=True)
class CaseScoreResult:
    passed: bool
    score: float  # 0.0 to 1.0
    scoring_method: str  # "deterministic" | "rubric_heuristic" | "llm_judge"
    details: dict[str, Any] = field(default_factory=dict)
    judge_model: str | None = None


def sanitize_preview(text: str | None, max_len: int = 400) -> str | None:
    """Redact potential secrets/emails and truncate output for safe eval inspection."""
    if not text:
        return None
    redacted = _REDACT_RE.sub("[REDACTED]", text)
    return redacted[:max_len]


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def score_case_output(
    *,
    output_text: str,
    expected_answer: str | None = None,
    expected_properties: dict[str, Any] | None = None,
    rubric: str | None = None,
) -> CaseScoreResult:
    """Evaluate a model output using deterministic checks or rubric heuristic."""
    checks: list[dict[str, Any]] = []
    output = output_text or ""
    out_norm = _normalize(output)

    has_deterministic = bool(expected_answer is not None and expected_answer.strip()) or bool(
        expected_properties
    )

    if has_deterministic:
        props = expected_properties or {}
        if expected_answer is not None and expected_answer.strip():
            match_mode = str(props.get("match_mode") or "exact").lower()
            exp_norm = _normalize(expected_answer)
            if match_mode == "contains":
                ok = exp_norm in out_norm
                checks.append({"check": "expected_answer_contains", "passed": ok})
            else:
                ok = out_norm == exp_norm
                checks.append({"check": "expected_answer_exact", "passed": ok})

        for needle in props.get("contains") or []:
            ok = _normalize(str(needle)) in out_norm
            checks.append({"check": f"contains:{needle}", "passed": ok})

        for forbidden in props.get("not_contains") or []:
            ok = _normalize(str(forbidden)) not in out_norm
            checks.append({"check": f"not_contains:{forbidden}", "passed": ok})

        if "min_chars" in props:
            ok = len(output.strip()) >= int(props["min_chars"])
            checks.append({"check": f"min_chars:{props['min_chars']}", "passed": ok})

        if "max_chars" in props:
            ok = len(output.strip()) <= int(props["max_chars"])
            checks.append({"check": f"max_chars:{props['max_chars']}", "passed": ok})

        if props.get("regex"):
            try:
                ok = bool(re.search(str(props["regex"]), output, re.IGNORECASE))
            except re.error:
                ok = False
            checks.append({"check": f"regex:{props['regex']}", "passed": ok})

        if props.get("json_required_keys"):
            req_keys = [str(k) for k in props["json_required_keys"]]
            try:
                parsed = json.loads(output)
                if isinstance(parsed, dict):
                    missing = [k for k in req_keys if k not in parsed]
                    checks.append(
                        {"check": "json_required_keys", "passed": not missing, "missing": missing}
                    )
                else:
                    checks.append(
                        {"check": "json_required_keys", "passed": False, "error": "not_object"}
                    )
            except json.JSONDecodeError:
                checks.append(
                    {"check": "json_required_keys", "passed": False, "error": "malformed_json"}
                )

        if not checks:
            return CaseScoreResult(
                passed=bool(output.strip()),
                score=1.0 if output.strip() else 0.0,
                scoring_method="deterministic",
                details={"checks": [{"check": "non_empty", "passed": bool(output.strip())}]},
            )

        passed_count = sum(1 for c in checks if c["passed"])
        score = round(passed_count / len(checks), 4)
        return CaseScoreResult(
            passed=passed_count == len(checks),
            score=score,
            scoring_method="deterministic",
            details={"checks": checks},
        )

    # Transparent heuristic rubric check (when no deterministic criteria are supplied).
    if rubric and rubric.strip():
        stop_words = {"the", "and", "for", "with", "that", "this", "from", "must", "should", "have", "been"}
        terms = sorted(
            {
                tok
                for tok in re.findall(r"[a-z0-9]{4,}", rubric.lower())
                if tok not in stop_words
            }
        )
        if not terms:
            ok = bool(output.strip())
            return CaseScoreResult(
                passed=ok,
                score=1.0 if ok else 0.0,
                scoring_method="rubric_heuristic",
                details={"note": "Rubric had no key terms; checked non-empty output."},
            )
        matched = [t for t in terms if t in out_norm]
        score = round(len(matched) / len(terms), 4)
        return CaseScoreResult(
            passed=score >= 0.5,
            score=score,
            scoring_method="rubric_heuristic",
            details={
                "note": "Heuristic term overlap (not an LLM judge).",
                "matched_terms": matched,
                "total_terms": len(terms),
            },
        )

    # Fallback: non-empty response check.
    ok = bool(output.strip())
    return CaseScoreResult(
        passed=ok,
        score=1.0 if ok else 0.0,
        scoring_method="deterministic",
        details={"checks": [{"check": "non_empty", "passed": ok}]},
    )
