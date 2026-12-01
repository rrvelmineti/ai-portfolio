"""Response-shape contracts between the API and the screens (QA, ADR 0026).

A contract is a small, readable shape: ``{"id": "string", "rows": "int|null", "items": [{...}]}``.
Types: ``string``, ``int``, ``number``, ``bool``, ``object``, ``array`` and ``any``; ``|null``
allows null; a trailing ``?`` on a key makes it optional. Extra keys in a response are fine
(additive changes never break a screen); a missing key or a changed type fails.

The shapes keep only the keys the screens actually read: a key is consumed when its name appears
in the scripts under ``static/``. Both directions are checked, so a contract cannot go stale
either: a key no screen reads any more has to be removed from its contract.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SRC = Path(__file__).resolve().parents[1] / "src" / "claims_onboarding"
CONTRACTS = Path(__file__).parent / "contracts"
SCALARS = {"string", "int", "number", "bool", "object", "array", "any"}


def screens_text() -> str:
    """Every screen's script, plus the app's shared script: what the browser actually runs."""
    return "\n".join(p.read_text("utf-8") for p in sorted((SRC / "static").glob("*.js")))


def kind(value: Any) -> str:  # noqa: ANN401 - any JSON value
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "array" if isinstance(value, list) else "object"


def consumed(key: str, text: str) -> bool:
    """Does a screen read ``key``? (``.key``, ``["key"]``, ``key:`` in an object, a quoted key)"""
    return bool(re.search(rf"(?<![A-Za-z0-9_$]){re.escape(key)}(?![A-Za-z0-9_$])", text))


def infer(value: Any, text: str) -> Any:  # noqa: ANN401
    """A shape for ``value`` with only the keys the screens read (the starting point)."""
    if isinstance(value, dict):
        return {k: infer(v, text) for k, v in value.items() if consumed(k, text)}
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return [infer(value[0], text)]
    return kind(value)


def check(value: Any, spec: Any, path: str = "$") -> list[str]:  # noqa: ANN401
    """The problems of ``value`` against ``spec`` (empty when it conforms)."""
    if isinstance(spec, str):
        allowed = set(spec.split("|"))
        if "any" in allowed:
            return []
        got = kind(value)
        if got == "int" and "number" in allowed:
            return []
        return [] if got in allowed else [f"{path}: expected {spec}, got {got}"]
    if isinstance(spec, list):
        if not isinstance(value, list):
            return [f"{path}: expected an array, got {kind(value)}"]
        problems: list[str] = []
        for i, item in enumerate(value[:20]):
            problems += check(item, spec[0], f"{path}[{i}]")
        return problems
    if spec.get("|null") is True:
        if value is None:
            return []
        spec = {k: v for k, v in spec.items() if k != "|null"}
    if not isinstance(value, dict):
        return [f"{path}: expected an object, got {kind(value)}"]
    problems = []
    for key, sub in spec.items():
        optional = key.endswith("?")
        name = key.rstrip("?")
        if name not in value:
            if not optional:
                problems.append(f"{path}.{name}: missing")
            continue
        problems += check(value[name], sub, f"{path}.{name}")
    return problems


def spec_keys(spec: Any) -> list[str]:  # noqa: ANN401
    """Every object key named in a shape (for the 'still read by a screen' check)."""
    if isinstance(spec, dict):
        out = [k.rstrip("?") for k in spec if k != "|null"]
        for sub in spec.values():
            out += spec_keys(sub)
        return out
    if isinstance(spec, list) and spec:
        return spec_keys(spec[0])
    return []


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((CONTRACTS / f"{name}.json").read_text("utf-8"))
    return data


def used_api_paths(text: str) -> set[str]:
    """The API paths the screens call, as templates (``/files/{id}/letter``)."""
    found = set()
    for m in re.finditer(r"""api\(\s*(["'])(/[^"']*)\1(\s*\+\s*[^,)]*)?""", text):
        path, rest = m.group(2), m.group(3) or ""
        tail = re.findall(r"""\+\s*(["'])([^"']*)\1""", rest)
        template = path + ("{id}" if re.search(r"\+\s*[A-Za-z$(]", rest) else "")
        template += "".join(t[1] for t in tail)
        found.add(re.sub(r"\?.*", "", template))
    return found
