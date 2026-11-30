"""Schema drift between a client's approved mapping version and a new file (pure; no I/O).

Each column is described by its heading, its position and the *shapes* of its masked sample
values (``9-#-#`` for a date, ``$9,9.9`` for an amount): structure, never a value. A column is

- **unchanged**: same heading (case and spacing aside) and an overlapping shape: the approved
  mapping is carried, no model;
- **format changed**: same heading, but no shape in common (a date written 05/17/2026 instead
  of 2026-05-17): the mapping is carried and the file goes to a person to confirm how the
  client's parse settings treat that column;
- **renamed**: a new heading for a version column that has gone, paired by position and shape
  (or, if the position moved, by shape alone) when exactly one candidate fits;
- **added** / **removed**: the rest.

Known limit (ADR 0020): shapes can't tell 03/04/2026 (day first) from 03/04/2026 (month first),
and a column whose heading and shape stay the same but whose *meaning* changed isn't a schema
change at all; only the data-drift checks can notice that.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from claims_onboarding.mapping.shape import value_shape

SAMPLE_VALUES = 200
UNCHANGED, FORMAT_CHANGED, RENAMED, ADDED, REMOVED = (
    "unchanged", "format_changed", "renamed", "added", "removed")  # fmt: skip


def norm_heading(heading: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", heading.lower()).split())


def signature(value: str) -> str:
    """A value's shape with run lengths dropped: ``2026-05-17`` -> ``9-9-9``."""
    return re.sub(r"\{\d+\}", "", value_shape(value))


def shapes_of(values: Sequence[str], min_share: float = 0.15) -> dict[str, float]:
    """The signatures that make up at least ``min_share`` of a column's non-blank samples."""
    counts = Counter(signature(v) for v in values[:SAMPLE_VALUES] if v.strip())
    total = sum(counts.values())
    if not total:
        return {}
    return {sig: round(n / total, 3) for sig, n in counts.most_common() if n / total >= min_share}


def same_shape(a: dict[str, float], b: dict[str, float]) -> bool:
    """True if the two columns share a signature, or either has no samples to compare."""
    return not a or not b or bool(a.keys() & b.keys())


@dataclass(frozen=True)
class VersionColumn:
    header: str
    position: int
    target_field: str | None  # None: a column the approved mapping left unmapped
    shapes: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class FileColumnInfo:
    header: str
    position: int
    shapes: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class ColumnDiff:
    kind: str
    header: str | None  # the file's heading (None for a removed column)
    position: int | None  # the file's position (None for a removed column)
    target_field: str | None = None
    old_header: str | None = None  # the version's heading (renamed, removed)
    old_shapes: tuple[str, ...] = ()
    new_shapes: tuple[str, ...] = ()


@dataclass
class SchemaDiff:
    columns: list[ColumnDiff]
    total: int  # columns in the version or in the file, whichever is more

    def of(self, kind: str) -> list[ColumnDiff]:
        return [c for c in self.columns if c.kind == kind]

    @property
    def changed(self) -> int:
        """Columns a person has to look at. A column replaced by an unrelated one (one removed,
        one added) counts once, not twice, so the share can never exceed 100%."""
        return (len(self.of(RENAMED)) + len(self.of(FORMAT_CHANGED))
                + max(len(self.of(ADDED)), len(self.of(REMOVED))))  # fmt: skip

    @property
    def changed_share(self) -> float:
        return self.changed / self.total if self.total else 0.0

    def carries(self) -> list[ColumnDiff]:
        """Columns whose approved mapping is carried (a mapped target, same heading)."""
        return [c for c in self.columns if c.kind in (UNCHANGED, FORMAT_CHANGED)
                and c.target_field is not None]  # fmt: skip

    def needs_suggestion(self) -> list[ColumnDiff]:
        """The columns that go to Phase 5 and an analyst: new headings."""
        return [c for c in self.columns if c.kind in (RENAMED, ADDED)]

    def counts(self) -> dict[str, int]:
        return {k: len(self.of(k)) for k in (UNCHANGED, FORMAT_CHANGED, RENAMED, ADDED, REMOVED)}

    def reonboarding(self, max_share: float) -> bool:
        """More than ``max_share`` of the columns changed (exactly the limit is not)."""
        return self.changed_share > max_share

    def to_json(self) -> dict[str, object]:
        return {
            "total": self.total, "changed": self.changed,
            "changed_share": round(self.changed_share, 3), "counts": self.counts(),
            "columns": [
                {"kind": c.kind, "header": c.header, "position": c.position,
                 "target_field": c.target_field, "old_header": c.old_header,
                 "old_shapes": list(c.old_shapes), "new_shapes": list(c.new_shapes)}
                for c in self.columns if c.kind != UNCHANGED],
        }  # fmt: skip


def diff(version: Sequence[VersionColumn], file: Sequence[FileColumnInfo]) -> SchemaDiff:
    """Compare a file's columns with the approved version's."""
    old = list(version)
    new = list(file)
    by_heading: dict[str, FileColumnInfo] = {}
    for c in new:
        by_heading.setdefault(norm_heading(c.header), c)
    out: list[ColumnDiff] = []
    matched_old: set[int] = set()
    matched_new: set[int] = set()
    for o in old:
        hit = by_heading.get(norm_heading(o.header))
        if hit is None or hit.position in matched_new:
            continue
        matched_old.add(o.position)
        matched_new.add(hit.position)
        kind = UNCHANGED if same_shape(o.shapes, hit.shapes) else FORMAT_CHANGED
        out.append(ColumnDiff(kind, hit.header, hit.position, o.target_field, o.header,
                              tuple(o.shapes), tuple(hit.shapes)))  # fmt: skip
    left_old = [o for o in old if o.position not in matched_old]
    left_new = [c for c in new if c.position not in matched_new]
    paired_new: set[int] = set()
    paired_old: set[int] = set()
    # renamed: the same position with a compatible shape, then (if unique) shape alone
    for o in left_old:
        same_pos = [c for c in left_new if c.position == o.position and c.position not in paired_new
                    and same_shape(o.shapes, c.shapes)]  # fmt: skip
        if len(same_pos) == 1:
            _pair(out, o, same_pos[0], paired_old, paired_new)
    for o in left_old:
        if o.position in paired_old:
            continue
        fits = [c for c in left_new if c.position not in paired_new and o.shapes and c.shapes
                and same_shape(o.shapes, c.shapes)]  # fmt: skip
        rivals = [x for x in left_old if x.position not in paired_old and x.shapes
                  and any(same_shape(x.shapes, c.shapes) for c in fits)]  # fmt: skip
        if len(fits) == 1 and len(rivals) == 1:
            _pair(out, o, fits[0], paired_old, paired_new)
    for o in left_old:
        if o.position not in paired_old:
            out.append(ColumnDiff(REMOVED, None, None, o.target_field, o.header, tuple(o.shapes)))
    for c in left_new:
        if c.position not in paired_new:
            out.append(ColumnDiff(ADDED, c.header, c.position, None, None, (), tuple(c.shapes)))
    out.sort(key=lambda d: (d.position if d.position is not None else 10_000, d.header or ""))
    return SchemaDiff(out, max(len(old), len(new)))


def _pair(out: list[ColumnDiff], o: VersionColumn, c: FileColumnInfo, paired_old: set[int],
          paired_new: set[int]) -> None:  # fmt: skip
    paired_old.add(o.position)
    paired_new.add(c.position)
    out.append(ColumnDiff(RENAMED, c.header, c.position, o.target_field, o.header,
                          tuple(o.shapes), tuple(c.shapes)))  # fmt: skip
