from dataclasses import replace

import pytest

from parsing_agent.document_ir import _extract_header_numeric_pairs
from parsing_agent.monthly_tables import monthly_matches, recover_monthly
from parsing_agent.pdf_context import CachedPageBlock, CachedPageLine


def line(text, x, y, bold=False):
    return CachedPageLine((x - 5, y - 3, x + 5, y + 3), text, 6, bold)


def sample():
    lines = [
        line("Not seasonally adjusted", 120, 10),
        line("Seasonally adjusted", 200, 10),
        line("Status", 45, 18),
    ]
    for i, month in enumerate(["May", "June", "May", "June"]):
        lines.extend([line(month, 100 + 40 * i, 20), line("2025", 100 + 40 * i, 28)])
    lines.append(line("Men, 20 years and over", 45, 40, True))
    for j, name in enumerate(["Employed", "Unemployed", "Participation rate"]):
        lines.append(line(name + ".....", 40, 50 + j * 10))
        lines.extend(
            line(str(10 * j + i + 1), 100 + 40 * i, 50 + j * 10) for i in range(4)
        )
    return lines


def recover(lines):
    return recover_monthly([CachedPageBlock((0, 0, 240, 90), tuple(lines))], 2)


def test_monthly_labels_survive_shuffle_and_ages_are_not_amounts():
    t = recover(reversed(sample()))
    assert t.page_number == 2 and t.monthly
    assert t.rows[0][1] == "Not seasonally adjusted / May 2025"
    assert t.rows[0][3] == "Seasonally adjusted / May 2025"
    assert t.rows[1][0] == "Men, 20 years and over / Employed"
    pairs = _extract_header_numeric_pairs(t.rows[0], t.rows[1:])
    assert len(pairs) == 12 and all(p["col_index"] for p in pairs)
    assert monthly_matches([t], [t.rows])
    assert not monthly_matches([t], [t.rows[:-1]])
    assert not monthly_matches([t], [t.rows, t.rows])
    assert not monthly_matches([t], [[t.rows[0], t.rows[2], t.rows[1], t.rows[3]]])


@pytest.mark.parametrize(
    "issue", ["gap", "misaligned", "collision", "prose", "year", "duplicate", "shift"]
)
def test_abstain(issue):
    lines = sample()
    if issue == "gap":
        lines.pop(-2)
    if issue == "misaligned":
        lines[-1] = line("5", 250, 70)
    if issue == "collision":
        lines.append(lines[-1])
    if issue == "prose":
        lines[-1] = replace(lines[-1], text="total")
    if issue == "year":
        lines.pop(4)
    if issue == "duplicate":
        lines[5] = replace(lines[5], text="May")
    if issue == "shift":
        lines[1] = line("Seasonally adjusted", 140, 10)
    assert recover(lines) is None
