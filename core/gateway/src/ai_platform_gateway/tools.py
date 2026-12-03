"""Checking a model's tool call against the tool's JSON Schema (a small, strict subset).

Models sometimes send arguments that are not JSON, miss a required field, add one, or use
a value outside the allowed set. :func:`validate_call` says so in plain words, so the loop
can send one corrective message and, if the model still gets it wrong, fail the answer.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ai_platform_gateway.types import ToolCall, ToolSpec

_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


def validate_value(value: object, schema: Mapping[str, Any], path: str) -> list[str]:
    """Problems with ``value`` against ``schema`` (type, enum, bounds, nested objects)."""
    kind = schema.get("type")
    if kind is not None:
        ok = isinstance(value, _TYPES[kind])
        if kind in ("number", "integer") and isinstance(value, bool):
            ok = False
        if not ok:
            return [f"{path}: expected {kind}, got {type(value).__name__}"]
    problems: list[str] = []
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: {value!r} is not one of {list(schema['enum'])}")
    if isinstance(value, int | float) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            problems.append(f"{path}: {value} is below the minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            problems.append(f"{path}: {value} is above the maximum {schema['maximum']}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            problems.append(f"{path}: needs at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            problems.append(f"{path}: allows at most {schema['maxItems']} items")
        if "items" in schema:
            for i, item in enumerate(value):
                problems += validate_value(item, schema["items"], f"{path}[{i}]")
    if isinstance(value, dict):
        props: Mapping[str, Any] = schema.get("properties", {})
        problems += [
            f"{path}.{k}: is required" for k in schema.get("required", []) if k not in value
        ]
        for key, item in value.items():
            if key in props:
                problems += validate_value(item, props[key], f"{path}.{key}")
            elif schema.get("additionalProperties", False) is False:
                problems.append(f"{path}.{key}: is not a known argument")
    return problems


def validate_call(call: ToolCall, specs: Sequence[ToolSpec]) -> list[str]:
    """Why ``call`` cannot be run (empty list: it can)."""
    spec = next((s for s in specs if s.name == call.name), None)
    if spec is None:
        return [f"{call.name or '(no name)'!r} is not a tool; use one of {[s.name for s in specs]}"]
    if call.argument_error:
        return [f"{call.name}: {call.argument_error}"]
    return validate_value(call.arguments, {"type": "object", **spec.parameters}, call.name)
