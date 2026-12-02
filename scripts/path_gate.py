"""Decide whether a change touches the paths a job cares about (``.github/claims-paths.txt``).

    python scripts/path_gate.py --list deploy --base-branch deploy --fallback <sha>
    python scripts/path_gate.py --list ci --base <sha> --merge-base

Prints the decision and the files that matched, and (in GitHub Actions) writes
``changed=true|false`` to ``$GITHUB_OUTPUT`` and a short note to the job summary.

It fails open: when the base commit is missing or unknown (a first deploy, a force push, a
shallow clone) the answer is "changed", because running too much is safe and skipping a
needed deploy or test is not. Standard library only, so any job can run it before installing
anything.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PATHS_FILE = ".github/claims-paths.txt"
ZERO_SHA = "0" * 40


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
    hit = relevant(files, patterns)
    where = f"{len(files)} files changed since {source}"
    if hit:
        return Decision(True, f"{where}; {len(hit)} on the list", hit)
    return Decision(False, f"{where}; none on the list")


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
