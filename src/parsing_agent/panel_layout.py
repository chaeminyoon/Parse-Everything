"""Recover aligned year/value panels and numbered columns from PDF coordinates."""

from collections import defaultdict
import re

_YEAR = re.compile(r"([‘’'՚]\d{2}|(?:19|20)\d\d)\s+([+-]?[\d,.]+\s*[가-힣%㎡㎢㎥]+)")
_ITEM = re.compile(r"[❶-❿①-⑳]")


def bounds(lines):
    return [
        f(line.bbox[i] for line in lines) for i, f in enumerate((min, min, max, max))
    ]


def recover_panel(blocks, page, tolerance=7):
    lines = sorted(
        (l for b in blocks for l in b.lines if l.text.strip()),
        key=lambda l: (l.bbox[1], l.bbox[0]),
    )
    values = [l for l in lines if _YEAR.fullmatch(l.text.strip())]
    if len(values) < 4 or len(values) % 2:
        return None
    # Require repeated aligned year pairs with a distinct left-hand label.
    pairs = []
    used = set()
    for a in values:
        if a in used:
            continue
        pair = sorted(
            [
                b
                for b in values
                if b not in used and abs(a.bbox[1] - b.bbox[1]) <= tolerance
            ],
            key=lambda b: b.bbox[0],
        )
        if len(pair) != 2 or pair[0].bbox[2] >= pair[1].bbox[0]:
            return None
        labels = [
            l
            for l in lines
            if l.bbox[2] < pair[0].bbox[0]
            and abs(l.bbox[1] - a.bbox[1]) <= tolerance
            and len(l.text.strip()) >= 3
        ]
        if not labels:
            return None
        label = max(labels, key=lambda l: l.bbox[2])
        years, nums = zip(*[_YEAR.fullmatch(l.text.strip()).groups() for l in pair])
        if years[0] == years[1] or (
            pairs
            and (
                pairs[0][0] != years
                or any(
                    abs(x.bbox[0] - y.bbox[0]) > 8 for x, y in zip(pair, pairs[0][3])
                )
            )
        ):
            return None
        pairs.append((years, label, nums, pair))
        used.update([label, *pair])
    if len(used) != 3 * len(pairs):
        return None
    box = bounds(used)
    rows = [["항목", *pairs[0][0]]]
    for i, (_, label, nums, pair) in enumerate(pairs):
        row = [label.text.strip(), *nums]
        bottom = pairs[i + 1][1].bbox[1] if i + 1 < len(pairs) else box[3] + 12
        notes = [""] * 3
        for l in lines:
            if (
                l not in used
                and label.bbox[1] + 7 < l.bbox[1] < bottom
                and l.text.strip().startswith("(")
                and l.bbox[0] >= box[0] - 15
                and l.bbox[2] <= box[2] + 5
            ):
                used.add(l)
                col = min(
                    range(3), key=lambda j: abs([label, *pair][j].bbox[2] - l.bbox[2])
                )
                notes[col] += " " + l.text.strip()
        rows.append(row)
        if any(notes):
            if not notes[0]:
                return None
            rows.append(
                [label.text.strip() + notes[0], *[n.strip() or "—" for n in notes[1:]]]
            )
    entries = [
        dict(
            kind="table",
            page=page,
            pages=[page],
            table_id=f"p{page}-metrics",
            bbox=bounds(used),
            rows=rows,
            col_count=3,
            has_spanning_cells=False,
        )
    ]

    def text_entry(group, text):
        entries.append(dict(kind="text", page=page, bbox=bounds(group), text=text))
        used.update(group)

    columns = defaultdict(list)
    for l in lines:
        if _ITEM.match(l.text.strip()):
            x = round(l.bbox[0])
            columns[next((k for k in columns if abs(k - x) <= 3), x)].append(l)
    runs = []
    for col in columns.values():
        run = []
        for line in col:
            if run and ord(line.text.strip()[0]) != ord(run[-1].text.strip()[0]) + 1:
                runs.append(run)
                run = []
            run.append(line)
        runs.append(run)
    for column in runs:
        if len(column) < 3 or any(
            ord(l.text.strip()[0]) != ord(column[0].text.strip()[0]) + idx
            for idx, l in enumerate(column)
        ):
            continue
        first = column[0]
        headers = [
            l
            for l in lines
            if l not in used
            and 0 < first.bbox[1] - l.bbox[1] < 65
            and abs(l.bbox[0] - first.bbox[0]) < 25
            and len(l.text.strip()) > 2
        ]
        if not headers:
            continue
        group = [headers[-1], *column]
        text_entry(group, "\n".join(l.text.strip() for l in group))
    for l in lines:
        if l in used:
            continue
        if re.fullmatch("[가-힣]", l.text.strip()):
            run = [l]
            for other in lines:
                if (
                    other not in used
                    and abs(other.bbox[0] - l.bbox[0]) < 3
                    and 0 < other.bbox[1] - run[-1].bbox[1] < 28
                    and re.fullmatch("[가-힣]", other.text.strip())
                ):
                    run.append(other)
            if len(run) >= 3:
                text_entry(run, "".join(t.text.strip() for t in run))
                continue
        text_entry([l], l.text.strip())
    ordered = sorted(entries, key=lambda e: (e["bbox"][1], e["bbox"][0]))
    # Align the tops of neighboring columns before applying left-to-right order.
    numbered = [e for e in ordered if "\n" in e.get("text", "")]
    if (
        len(numbered) > 1
        and max(e["bbox"][1] for e in numbered) - min(e["bbox"][1] for e in numbered)
        < 5
    ):
        indices = [ordered.index(e) for e in numbered]
        for idx, entry in zip(indices, sorted(numbered, key=lambda e: e["bbox"][0])):
            ordered[idx] = entry
    for idx, entry in enumerate(ordered):
        if entry["kind"] == "table":
            continue
        if (
            idx
            and abs(ordered[idx - 1]["bbox"][1] - entry["bbox"][1]) < 2
            and ordered[idx - 1]["bbox"][0] > entry["bbox"][0]
        ):
            ordered[idx - 1], ordered[idx] = ordered[idx], ordered[idx - 1]
    return ordered


def split_unit(rows, blocks, box):
    """Separate a unit caption accidentally absorbed by consecutive year headers."""
    if not rows or len(rows[0]) < 4 or "단위" not in "".join(rows[0]):
        return None
    headers = [
        re.findall(r"(?:19|20)\d\d(?:\(e\))?", cell, re.I) for cell in rows[0][1:]
    ]
    if not all(len(x) == 1 for x in headers):
        return None
    captions = [
        l
        for b in blocks
        for l in b.lines
        if "단위" in l.text
        and abs(l.bbox[3] - box[1]) < 16
        and box[0] <= l.bbox[0] <= box[2]
    ]
    if len(captions) != 1:
        return None
    return captions[0], [[rows[0][0], *[x[0] for x in headers]], *rows[1:]]


_FORM_VALUE_NUM_RE = re.compile(
    r"^(?:[$₩€£]?\s*[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?|\d{2,4}[-./]\d{1,2}[-./]\d{1,2}|\d{6}-\d{7}|\d{2,3}-\d{3,4}-\d{4})$"
)
_FORM_LABEL_TEXT_RE = re.compile(r"[가-힣A-Za-z]{2,}")


def normalize_box_form_rows(rows: list[list[str]]) -> list[list[str]] | None:
    """Detect dense key-value box forms where row 0 already holds ``Label | Value`` data pairs.

    In tax/permit forms (e.g. ``| 신청인 | 홍길동 | 허가면적 | 1,250 |`` or ``| 1a. Gross income | 84,500 | 1b. Tax | 9,200 |``),
    putting numeric values in the Markdown header row breaks ``header_numeric_binding`` and corrupts
    2D KV extraction. Prepending a clean ``항목 / 값`` (or ``Field / Value``) header preserves every row as data.
    """
    if not rows or len(rows) < 2:
        return None
    col_cnt = len(rows[0])
    if col_cnt < 2 or col_cnt > 8 or col_cnt % 2 != 0:
        return None
    if any(len(r) != col_cnt for r in rows):
        return None

    first = [str(c or "").strip() for c in rows[0]]
    even_labels = [first[c] for c in range(0, col_cnt, 2)]
    odd_values = [first[c] for c in range(1, col_cnt, 2)]

    # Row 0 must have text labels in even slots AND at least one standalone numeric/date/ID value in odd slots
    if not all(lbl and _FORM_LABEL_TEXT_RE.search(lbl) and not _FORM_VALUE_NUM_RE.match(lbl) for lbl in even_labels):
        return None
    if not any(_FORM_VALUE_NUM_RE.match(val) for val in odd_values if val):
        return None

    # Confirm subsequent rows also follow Label | Value pairing (even slots predominantly non-numeric labels)
    even_non_num = 0
    even_total = 0
    for r in rows[1:]:
        for c in range(0, col_cnt, 2):
            v = str(r[c] or "").strip()
            if v:
                even_total += 1
                if not _FORM_VALUE_NUM_RE.match(v):
                    even_non_num += 1
    if even_total == 0 or (even_non_num / even_total) < 0.75:
        return None

    has_korean = any(re.search(r"[가-힣]", cell) for r in rows for cell in r if cell)
    pair_cnt = col_cnt // 2
    if pair_cnt == 1:
        synth_header = ["항목", "내용"] if has_korean else ["Field", "Value"]
    else:
        synth_header = [
            (f"항목 {i}" if k == 0 else f"내용 {i}") if has_korean else (f"Field {i}" if k == 0 else f"Value {i}")
            for i in range(1, pair_cnt + 1)
            for k in (0, 1)
        ]
    return [synth_header, *rows]

