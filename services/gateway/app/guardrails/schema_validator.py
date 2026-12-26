"""Zero-dependency JSON Schema output validator & repair prompt builder (M5).

Supports standard JSON Schema keywords: ``type``, ``required``, ``properties``,
``additionalProperties``, ``items``, ``enum``, ``minLength``, ``maxLength``,
``minimum``, ``maximum``, ``pattern``, and ``nullable``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class SchemaValidationResult:
    valid: bool
    errors: list[str] = field(default_factory=list)
    parsed_json: Any = None


def extract_requested_json_schema(
    payload: dict[str, Any],
    *,
    header_schema_json: str | None = None,
) -> dict[str, Any] | None:
    """Extract an optional JSON Schema from OpenAI ``response_format`` or header."""
    response_format = payload.get("response_format")
    if isinstance(response_format, dict):
        rf_type = response_format.get("type")
        if rf_type == "json_schema":
            js = response_format.get("json_schema")
            if isinstance(js, dict) and isinstance(js.get("schema"), dict):
                return js["schema"]
            if isinstance(response_format.get("schema"), dict):
                return response_format["schema"]

    if isinstance(payload.get("json_schema"), dict):
        return payload["json_schema"]

    if header_schema_json and header_schema_json.strip():
        try:
            parsed = json.loads(header_schema_json)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return None
    return None


def _check_type(value: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return value is None
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    return True


def _validate_node(value: Any, schema: dict[str, Any], path: str, errors: list[str]) -> None:
    if schema.get("nullable") and value is None:
        return

    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: value must be one of {schema['enum']}.")
        return

    expected = schema.get("type")
    if isinstance(expected, str):
        if not _check_type(value, expected):
            errors.append(f"{path}: expected type '{expected}', got '{type(value).__name__}'.")
            return
    elif isinstance(expected, list):
        if not any(_check_type(value, t) for t in expected):
            errors.append(f"{path}: expected one of types {expected}.")
            return

    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            errors.append(f"{path}: length must be >= {schema['minLength']}.")
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            errors.append(f"{path}: length must be <= {schema['maxLength']}.")
        if "pattern" in schema and not re.search(str(schema["pattern"]), value):
            errors.append(f"{path}: does not match pattern '{schema['pattern']}'.")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: value must be >= {schema['minimum']}.")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: value must be <= {schema['maximum']}.")

    if isinstance(value, dict):
        for req in schema.get("required") or []:
            if req not in value:
                errors.append(f"{path}: missing required field '{req}'.")
        props = schema.get("properties") or {}
        for key, prop_schema in props.items():
            if key in value and isinstance(prop_schema, dict):
                _validate_node(value[key], prop_schema, f"{path}.{key}", errors)
        if schema.get("additionalProperties") is False:
            extra_keys = [k for k in value if k not in props]
            if extra_keys:
                errors.append(f"{path}: unexpected additional properties {extra_keys}.")

    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        item_schema = schema["items"]
        for idx, item in enumerate(value):
            _validate_node(item, item_schema, f"{path}[{idx}]", errors)


def validate_json_output(content: str | None, schema: dict[str, Any]) -> SchemaValidationResult:
    """Strictly parse JSON text and validate it against the supplied JSON Schema."""
    if not isinstance(content, str) or not content.strip():
        return SchemaValidationResult(valid=False, errors=["$: empty response content."])

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        return SchemaValidationResult(valid=False, errors=[f"$: malformed JSON ({exc.msg})."])

    errors: list[str] = []
    _validate_node(parsed, schema, "$", errors)
    return SchemaValidationResult(valid=not errors, errors=errors, parsed_json=parsed if not errors else None)


def build_repair_messages(
    original_messages: list[dict[str, Any]],
    invalid_output: str,
    schema: dict[str, Any],
    errors: list[str],
) -> list[dict[str, Any]]:
    """Construct a single controlled repair prompt instructing the model to output valid JSON."""
    repair_instruction = (
        "Your previous output did not conform to the required JSON Schema.\n"
        f"Validation errors: {'; '.join(errors[:5])}\n"
        f"Required JSON Schema: {json.dumps(schema, separators=(',', ':'))}\n"
        "Respond with ONLY valid JSON that satisfies the schema. No markdown fences or prose."
    )
    return [
        *original_messages,
        {"role": "assistant", "content": invalid_output[:2000]},
        {"role": "user", "content": repair_instruction},
    ]
