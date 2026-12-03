"""Decide whether a change touches the paths a job cares about (``.github/claims-paths.txt``).

    python scripts/path_gate.py --list deploy --base-branch deploy --fallback <sha>
    python scripts/path_gate.py --list ci --base <sha> --merge-base

Prints the decision and the files that matched, and (in GitHub Actions) writes
``changed=true|false`` to ``$GITHUB_OUTPUT`` and a short note to the job summary.

It fails open: when the base commit is missing or unknown (a first deploy, a force push, a
shallow clone) the answer is "changed", because running too much is safe and skipping a
needed deploy or test is not. Standard library only, so any job can run it before installing
anything.

Dependency files are special. ``uv.lock`` and the root ``pyproject.toml`` are shared by every
product, so a plain path match would redeploy a product for another product's dependency. A
paths-file line ``requirements:<package>[+group...]=<file>,<file>`` makes those files count only
when the *resolved requirements* of that package's install closure change, read from ``uv.lock``
at the two commits (the third-party packages, versions and hashes reachable from the package and
the named dependency groups; workspace members are skipped because their source is covered by
the path patterns). If a lockfile cannot be read, the files count as changed.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_PATHS_FILE = ".github/claims-paths.txt"
ZERO_SHA = "0" * 40
LOCKFILE = "uv.lock"
REQUIREMENTS_PREFIX = "requirements:"


@dataclass(frozen=True)
class Decision:
    changed: bool
    reason: str
    matched: tuple[str, ...] = field(default_factory=tuple)


def parse_lists(text: str) -> dict[str, list[str]]:
    """``[name]`` sections of patterns; ``@other`` includes another section (defined earlier)."""
    lists: dict[str, list[str]] = {}
    current: list[str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = lists.setdefault(line[1:-1].strip(), [])
        elif current is None:
            raise ValueError(f"pattern outside a [list]: {line}")
        elif line.startswith("@"):
            current.extend(lists[line[1:].strip()])
        else:
            current.append(line)
    return lists


def matches(path: str, pattern: str) -> bool:
    if pattern.startswith(REQUIREMENTS_PREFIX):
        return False  # a requirements gate, decided by ``decide`` from the lockfile
    if pattern.endswith("/**"):
        return path.startswith(pattern[:-2])
    if any(c in pattern for c in "*?["):
        return fnmatch.fnmatchcase(path, pattern)
    return path == pattern


def relevant(paths: Sequence[str], patterns: Sequence[str]) -> tuple[str, ...]:
    return tuple(p for p in paths if any(matches(p, pat) for pat in patterns))


def _git(repo: Path, *args: str) -> str | None:
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    return done.stdout.strip() if done.returncode == 0 else None


def _commit(repo: Path, ref: str) -> str | None:
    return _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")


def resolve_base(
    repo: Path, *, base: str | None, base_branch: str | None, fallback: str | None
) -> tuple[str | None, str]:
    """The commit to compare with, and where it came from."""
    if base and base != ZERO_SHA:
        return _commit(repo, base), f"base {base[:12]}"
    if base_branch:
        for ref in (f"refs/remotes/origin/{base_branch}", f"refs/heads/{base_branch}"):
            sha = _commit(repo, ref)
            if sha:
                return sha, f"the last deployed commit ({base_branch} {sha[:12]})"
    if fallback and fallback != ZERO_SHA:
        return _commit(repo, fallback), f"fallback base {fallback[:12]}"
    return None, "no base commit"


@dataclass(frozen=True)
class RequirementsGate:
    """Files that count only when ``package``'s resolved requirements change."""

    package: str
    groups: tuple[str, ...]
    files: tuple[str, ...]


def parse_requirements_gate(pattern: str) -> RequirementsGate:
    """``requirements:ai-portfolio+nlp-models+serve=uv.lock,pyproject.toml``."""
    spec, _, files = pattern.removeprefix(REQUIREMENTS_PREFIX).partition("=")
    package, *groups = spec.split("+")
    names = tuple(f.strip() for f in files.split(",") if f.strip())
    if not package or not names:
        raise ValueError(f"malformed requirements gate: {pattern}")
    return RequirementsGate(package.strip(), tuple(g.strip() for g in groups), names)


class LockError(ValueError):
    """The lockfile cannot be read or does not hold what the gate expects."""


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def resolved_requirements(
    lock_text: str, package: str, groups: Sequence[str] = ()
) -> frozenset[str]:
    """The third-party packages (name, version, source and hashes) that installing ``package``
    with ``groups`` would put in the environment, read from a ``uv.lock``. Workspace members
    (editable, virtual or directory sources) are walked for their dependencies but not listed:
    their code is covered by the path patterns."""
    try:
        data = tomllib.loads(lock_text)
    except tomllib.TOMLDecodeError as exc:
        raise LockError(f"not a readable lockfile: {exc}") from None
    by_name: dict[str, list[dict[str, Any]]] = {}
    for entry in data.get("package", []):
        by_name.setdefault(_norm(entry["name"]), []).append(entry)

    def find(ref: dict[str, Any]) -> list[dict[str, Any]]:
        found = by_name.get(_norm(ref["name"]), [])
        if "version" in ref:
            found = [e for e in found if e.get("version") == ref["version"]]
        if not found:
            raise LockError(f"{ref['name']} is not in the lockfile")
        return found

    roots = find({"name": package})
    stack: list[dict[str, Any]] = []
    for root in roots:
        stack += root.get("dependencies", [])
        for group in groups:
            stack += root.get("dev-dependencies", {}).get(group, [])
    seen: set[tuple[str, str, str]] = set()
    listed: set[str] = set()
    while stack:
        ref = stack.pop()
        for entry in find(ref):
            key = (entry["name"], entry.get("version", ""), ",".join(sorted(ref.get("extra", []))))
            if key in seen:
                continue
            seen.add(key)
            stack += entry.get("dependencies", [])
            for extra in ref.get("extra", []):
                stack += entry.get("optional-dependencies", {}).get(extra, [])
            source = entry.get("source", {})
            if {"editable", "virtual", "directory"} & set(source):
                continue
            listed.add(
                json.dumps(
                    {
                        "name": _norm(entry["name"]),
                        "version": entry.get("version", ""),
                        "source": source,
                        "sdist": entry.get("sdist", {}).get("hash", ""),
                        "wheels": sorted(w.get("hash", "") for w in entry.get("wheels", [])),
                    },
                    sort_keys=True,
                )
            )
    return frozenset(listed)


def _names(items: frozenset[str]) -> set[str]:
    return {f"{json.loads(i)['name']}=={json.loads(i)['version']}" for i in items}


def requirements_changed(
    repo: Path, start: str, end: str, gate: RequirementsGate
) -> tuple[bool, str]:
    """Whether ``gate.package``'s resolved requirements differ between two commits, and why.
    Fails open: anything unreadable counts as changed."""
    old, new = _git(repo, "show", f"{start}:{LOCKFILE}"), _git(repo, "show", f"{end}:{LOCKFILE}")
    if old is None or new is None:
        return True, f"{LOCKFILE} is missing at one of the commits"
    try:
        before = resolved_requirements(old, gate.package, gate.groups)
        after = resolved_requirements(new, gate.package, gate.groups)
    except (LockError, KeyError, TypeError) as exc:
        return True, f"could not read {LOCKFILE} ({exc})"
    if before == after:
        return False, f"the resolved requirements of {gate.package} are unchanged"
    gone, came = sorted(_names(before) - _names(after)), sorted(_names(after) - _names(before))
    detail = (
        ", ".join([*(f"+{n}" for n in came[:5]), *(f"-{n}" for n in gone[:5])])
        or "hashes or sources"
    )
    return True, f"the resolved requirements of {gate.package} changed ({detail})"


def decide(
    repo: Path,
    patterns: Sequence[str],
    *,
    head: str = "HEAD",
    base: str | None = None,
    base_branch: str | None = None,
    fallback: str | None = None,
    merge_base: bool = False,
) -> Decision:
    start, source = resolve_base(repo, base=base, base_branch=base_branch, fallback=fallback)
    end = _commit(repo, head)
    if start is None or end is None:
        return Decision(True, f"{source} is unknown here: assume changed")
    if merge_base:
        joint = _git(repo, "merge-base", start, end)
        if joint is None:
            return Decision(True, f"no merge base with {source}: assume changed")
        start = joint
    names = _git(repo, "diff", "--name-only", start, end)
    if names is None:
        return Decision(True, f"could not diff against {source}: assume changed")
    files = [n for n in names.splitlines() if n]
    gates = [parse_requirements_gate(p) for p in patterns if p.startswith(REQUIREMENTS_PREFIX)]
    hit = list(relevant(files, patterns))
    notes: list[str] = []
    for gate in gates:
        touched = [f for f in gate.files if f in files]
        if not touched:
            continue
        changed, why = requirements_changed(repo, start, end, gate)
        if changed:
            hit += [f for f in touched if f not in hit]
            notes.append(why)
        else:
            notes.append(f"{', '.join(touched)} changed but {why}")
    where = f"{len(files)} files changed since {source}"
    tail = f" ({'; '.join(notes)})" if notes else ""
    if hit:
        return Decision(True, f"{where}; {len(hit)} on the list{tail}", tuple(hit))
    return Decision(False, f"{where}; none on the list{tail}")


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--list", required=True, help="which list in the paths file")
    p.add_argument("--paths-file", default=DEFAULT_PATHS_FILE)
    p.add_argument("--repo", default=".")
    p.add_argument("--head", default="HEAD")
    p.add_argument("--base", help="compare with this commit")
    p.add_argument("--base-branch", help="compare with this branch's head (e.g. deploy)")
    p.add_argument("--fallback", help="compare with this commit if the branch is absent")
    p.add_argument("--merge-base", action="store_true", help="compare from the merge base")
    a = p.parse_args(argv)
    repo = Path(a.repo)
    lists = parse_lists((repo / a.paths_file).read_text("utf-8"))
    if a.list not in lists:
        print(f"no list named {a.list!r} in {a.paths_file}", file=sys.stderr)
        return 2
    d = decide(repo, lists[a.list], head=a.head, base=a.base, base_branch=a.base_branch,
               fallback=a.fallback, merge_base=a.merge_base)  # fmt: skip
    lines = [f"{a.list}: changed={str(d.changed).lower()} ({d.reason})"]
    lines += [f"  matched: {m}" for m in d.matched[:20]]
    if len(d.matched) > 20:
        lines.append(f"  ... and {len(d.matched) - 20} more")
    print("\n".join(lines))
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"changed={str(d.changed).lower()}\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("```\n" + "\n".join(lines) + "\n```\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
