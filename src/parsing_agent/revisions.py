"""Lossless, immutable regions at the parser/repair boundary."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from hashlib import sha256

from parsing_agent.table_metrics import parse_markdown_table_grid

_PAGE = re.compile(r"<!--\s*page\s+(\d+)\s*-->")
NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])\d+(?:,\d{3})*(?:\.\d+)?%?(?![A-Za-z0-9])")


def normalize_number(token: str) -> str:
    return token.replace(",", "").rstrip("%")


GridKey = tuple[tuple[str, ...], ...]


@dataclass(frozen=True, slots=True)
class Region:
    kind: str
    page: int | None
    raw: str
    digest: str
    grid: GridKey = ()
    consistency: float | None = None

    words: tuple = field(default=(), repr=False, compare=False)
    numbers: tuple = field(default=(), repr=False, compare=False)

    @classmethod
    def parse(cls, kind, page, raw):
        grid = ()
        consistency = None
        if kind == "table":
            lines = raw.splitlines()
            grid = tuple(tuple(row) for row in parse_markdown_table_grid(lines))
            widths = Counter(line.strip().count("|") - 1 for line in lines)
            if len(lines) >= 2:
                consistency = widths.most_common(1)[0][1] / len(lines)
        words = Counter(re.findall(r"\w+", raw.lower()))
        numbers = Counter(normalize_number(m[0]) for m in NUMBER_RE.finditer(raw))
        return cls(
            kind,
            page,
            raw,
            sha256(raw.encode()).hexdigest(),
            grid,
            consistency,
            tuple(words.items()),
            tuple(numbers.items()),
        )


def chunks(text):
    page = None
    block = []
    kind = None
    for line in text.splitlines(keepends=True):
        value = line.strip()
        marker = _PAGE.fullmatch(value)
        current = (
            "page"
            if marker
            else "space"
            if not value
            else "table"
            if value.startswith("|") and value.endswith("|")
            else "heading"
            if value.startswith("#")
            else "text"
        )
        if block and (current != kind or current in ("page", "heading")):
            yield kind, page, "".join(block)
            block = []
        if marker:
            page = int(marker[1])
        block.append(line)
        kind = current
    if block:
        yield kind, page, "".join(block)


@dataclass(frozen=True, slots=True)
class Revision:
    regions: tuple[Region, ...]
    digest: str
    changed: tuple[int, ...]
    removed: int

    @classmethod
    def build(cls, text, previous=None):
        old = (
            {}
            if previous is None
            else {(r.kind, r.page, r.raw): r for r in previous.regions}
        )
        regions = []
        changed = []
        for kind, page, raw in chunks(text):
            region = old.get((kind, page, raw))
            if region is None:
                changed.append(len(regions))
                region = Region.parse(kind, page, raw)
            regions.append(region)
        before = Counter(previous.regions) if previous else Counter()
        removed = sum((before - Counter(regions)).values())
        return cls(
            tuple(regions), sha256(text.encode()).hexdigest(), tuple(changed), removed
        )

    def render(self):
        return "".join(r.raw for r in self.regions)

    def change(self, index, raw):
        if not 0 <= index < len(self.regions):
            raise IndexError(index)
        return self.edit({index: raw})

    def edit(self, patches):
        """Apply region edits atomically. Re-segment only when boundaries change."""
        if not patches:
            return self
        if any(not 0 <= i < len(self.regions) for i in patches):
            raise IndexError("invalid region")
        items = list(self.regions)
        changed = []
        for i, raw in sorted(patches.items()):
            old = items[i]
            if old.raw == raw:
                continue
            parts = list(chunks(raw))
            if (
                len(parts) != 1
                or parts[0][0] != old.kind
                or old.kind == "page"
                or (i + 1 < len(items) and not raw.endswith((chr(10), chr(13))))
            ):
                return Revision.build(
                    "".join(patches.get(j, r.raw) for j, r in enumerate(self.regions)),
                    self,
                )
            items[i] = Region.parse(old.kind, old.page, raw)
            changed.append(i)
        if not changed:
            return self
        digest = sha256()
        for region in items:
            digest.update(region.raw.encode())
        return Revision(tuple(items), digest.hexdigest(), tuple(changed), len(changed))

    def transform(self, predicate, operation):
        return self.edit(
            {i: operation(r.raw) for i, r in enumerate(self.regions) if predicate(r)}
        )

    def report(self):
        return {
            "sha256": self.digest,
            "regions": len(self.regions),
            "changed": list(self.changed),
            "removed": self.removed,
            "reused": len(self.regions) - len(self.changed),
        }

    def counts(self, field):
        total = Counter()
        for region in self.regions:
            total.update(dict(getattr(region, field)))
        return total

    def grids(self):
        return [[list(row) for row in r.grid] for r in self.regions if len(r.grid) >= 2]

    def consistency(self):
        from parsing_agent.evaluation import calculate_table_structure_consistency

        if any(
            (r.kind != "table" and "|" in r.raw)
            or (
                r.kind == "table"
                and any(line.strip() == "|" for line in r.raw.splitlines())
            )
            for r in self.regions
        ):
            return calculate_table_structure_consistency(self.render())
        scores = [r.consistency for r in self.regions if r.consistency is not None]
        return sum(scores) / len(scores) if scores else 1.0


def synchronize(candidate, previous=None):
    old = previous or candidate.revision
    if candidate.revision and candidate.revision.render() == candidate.content:
        return candidate
    revision = Revision.build(candidate.content, old)
    metadata = dict(candidate.metadata)
    if metadata.get("ir_elements") and metadata.get("ir_content_sha256") not in (
        None,
        revision.digest,
    ):
        from parsing_agent.table_ir import reconcile_ir_elements

        reconciled = reconcile_ir_elements(metadata.get("ir_elements"), revision)
        if reconciled is not None:
            metadata["ir_elements"] = reconciled
            metadata["ir_content_sha256"] = revision.digest
        else:
            metadata.pop("ir_elements", None)
    return replace(
        candidate, revision=revision, content=revision.render(), metadata=metadata
    )
