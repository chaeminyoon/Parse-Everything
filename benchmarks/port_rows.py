"""Page, table and row specific checks on held-out port releases."""

import re
import sys
from pathlib import Path

from benchmarks.budget_rows import ROWS
from parsing_agent.table_metrics import _extract_candidate_grids

PORTS = {
    ("63605", 2): [("총사업비", "227,231 220,546 386,764 367,798")],
    ("65152", 1): [
        ("부산청", "21 43,709"),
        ("인천청", "22 52,737"),
        ("여수청", "22 56,210"),
        ("마산청", "9 4,938"),
        ("동해청", "4 3,655"),
        ("군산청", "9 20,411"),
        ("목포청", "10 27,914"),
        ("포항청", "16 158,880"),
        ("평택청", "18 28,560"),
        ("울산청", "11 28,098"),
        ("대산청", "4 45,300"),
        ("부산시", "1 151"),
        ("강원도", "13 3,236"),
        ("충남도", "4 20,766"),
        ("전남도", "1 869"),
        ("경남도", "11 32,164"),
        ("제주도", "9 12,847"),
        ("1. 외곽시설", "4 3,146 3 1,680 1 1,466"),
        ("2. 임항교통시설", "5 6,346 3 6,123 2 223"),
        ("3. 계류시설", "11 29,314 6 10,763 5 18,551"),
        ("7. 화물유통", "42 120,612 39 115,110 3 5,502"),
        ("8. 선박공급시설", "3 324 1 95 2 229"),
        ("9. 항만후생보안", "14 17,645 7 15,752 7 1,893"),
        ("11. 기타시설", "82 282,697 63 240,528 19 42,169"),
    ],
    ("67584", 2): [
        ("부산청", "13 23,772"),
        ("인천청", "10 21,626"),
        ("여수청", "8 9,952"),
        ("마산청", "3 1,915"),
        ("동해청", "1 380"),
        ("목포청", "3 110,706"),
        ("포항청", "6 5,837"),
        ("평택청", "9 29,947"),
        ("울산청", "3 1,290"),
        ("대산청", "3 6,571"),
        ("강원도", "7 4,920"),
        ("전남도", "1 2,112"),
        ("경북도", "1 197"),
        ("경남도", "5 13,400"),
        ("제주도", "5 19,655"),
        ("1. 계류시설", "5 1,363 4 1,316 1 47"),
        ("4. 유통 및 판매시설", "4 6,463 3 3,789 1 2,674"),
        ("5. 기타 기능시설", "14 141,475 5 112,218 9 29,257"),
        ("8. 기타 지원시설", "14 12,922 9 7,293 5 5,629"),
        ("9. 항만친수시설", "3 6,785 1 4,305 2 2,480"),
        ("10.준설(유지준설포함)", "4 15,454 3 15,257 1 197"),
    ],
    ("66373", 1): [
        ("총물동량", "39,341 39,622 38,289 13,418 12,174 13,253 38,845"),
        ("총물동량", "7,336 7,779 7,960 2,616 2,484 2,764 7,865"),
    ],
    ("63603", 1): [
        ("총물동량", "39,154 38,350 39,455 13,052 13,296 12,681 39,028"),
        ("총물동량", "7,132 7,557 7,844 2,703 2,551 2,643 7,897"),
    ],
}


def norm(v):
    return "".join(v.casefold().split())


def score(text, page, labels):
    pages = re.split(r"(?m)^<!-- page (\d+) -->\s*$", text)
    body = dict(zip(pages[1::2], pages[2::2])).get(
        str(page), text if page == 1 and len(pages) == 1 else ""
    )
    rows = [row for grid in _extract_candidate_grids(body) for row in grid[1:] if row]
    total = matched = exact = 0
    for label, values in labels:
        truth = values.split()
        total += len(truth)
        candidates = [r for r in rows if norm(r[0]) == norm(label)]
        if not candidates:
            continue
        row = candidates[0]
        rows.remove(row)
        hits = sum(norm(a) == b for a, b in zip(row[1:], truth))
        matched += hits
        exact += hits == len(truth)
    return matched, total, exact, len(labels)


if __name__ == "__main__":
    for folder in sys.argv[1:]:
        for (doc, page), labels in {("42949", 2): ROWS, **PORTS}.items():
            path = Path(folder) / doc / (doc + ".md")
            if path.exists():
                print(folder, doc, score(path.read_text(), page, labels))
