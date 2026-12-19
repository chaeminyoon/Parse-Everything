"""Small development set transcribed from rendered pages, using physical PDF indices."""

import argparse
import json
from pathlib import Path
import re
from parsing_agent.table_metrics import _extract_candidate_grids

GOLD = {
    ("38158-2", 29): [
        ("재개발 면적(누적)", ["‘25", "‘30"], ["9.9㎢", "21.2㎢"]),
        ("총투자액(누적)", ["‘25", "‘30"], ["4.5조원", "6.8조원"]),
        ("일자리 창출(누적)", ["‘25", "‘30"], ["2.8만개", "4.0만개"]),
    ],
    ("38158-3", 11): [
        (
            "총면적",
            ["기정", "변경", "증감"],
            ["3,315,607.8", "3,327,015.8", "증) 11,408"],
        )
    ],
    ("67503-2", 29): [
        (
            "성장률",
            "2019 2020 2021 2022 2023 2024 2025 2026(e) 2027(e)".split(),
            "3.0 -2.7 6.7 3.8 3.3 3.4 3.4 3.1 3.2".split(),
        ),
        (
            "북미 ‘컨’ 물동량 (증가율)",
            "2024 2025 2026(e) 2027(e) 2028(e) 2029(e) 2030(e)".split(),
            [
                "77.4 (11.0)",
                "78.9 (1.9)",
                "78.7 (-0.2)",
                "80.4 (2.1)",
                "82.1 (2.1)",
                "83.8 (2.0)",
                "85.5 (2.1)",
            ],
        ),
    ],
}
GROUPS = [
    (
        "원도심 활력제고",
        [
            "부산 북항 1단계",
            "부산 북항 2단계",
            "인천 내항",
            "제주 내항",
            "거제 고현항",
            "목포 남항",
            "포항 구항",
        ],
    ),
    (
        "해양산업육성·지원",
        [
            "광양항 묘도",
            "광양항 3투기장",
            "인천 영종도",
            "울산항 매암투기장",
            "군산항 금란도",
            "동해·묵호항(2단계)",
            "여수항 신항",
        ],
    ),
    (
        "지역생활·문화거점",
        ["대천항 투기장", "구룡포항", "장항항", "부산 용호부두", "목포 내항"],
    ),
]


def norm(text):
    return "".join(text.split()).replace("’", "‘").lower()


def score(text, key):
    parts = re.split(r"<!--\s*page\s+(\d+)\s*-->", text)
    body = dict(zip(parts[1::2], parts[2::2])).get(str(key[1]), "")
    cells = {}
    for grid in _extract_candidate_grids(body):
        for row in grid[1:]:
            for header, value in zip(grid[0][1:], row[1:]):
                cells.setdefault((norm(row[0]), norm(header)), []).append(norm(value))
    hits = []
    for label, headers, values in GOLD[key]:
        for header, value in zip(headers, values, strict=True):
            hits.append(cells.get((norm(label), norm(header))) == [norm(value)])
    result = {"cells": [sum(hits), len(hits)]}
    if key == ("38158-2", 29):
        orders = []
        for title, items in GROUPS:
            offset = norm(body).find(norm(title))
            positions = [norm(body).find(norm(item)) for item in items]
            orders.append(
                offset >= 0
                and offset < min(positions)
                and positions == sorted(positions)
                and all(
                    norm(body).find(norm(other))
                    not in range(offset + 1, max(positions))
                    for name, others in GROUPS
                    for other in [name, *others]
                    if other != title and other not in items
                )
            )
        result["ordered_groups"] = [sum(orders), len(orders)]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    for key in GOLD:
        print(
            key, score((directory / (key[0] + ".md")).read_text(encoding="utf8"), key)
        )
