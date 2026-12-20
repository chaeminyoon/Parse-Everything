"""셀 단위 표 구조 메트릭 (TEDS-lite).

PDF 자체에서 추출한 표 그리드(PyMuPDF find_tables)를 기준으로, 후보
마크다운의 표를 셀 단위로 비교한다. 진짜 TEDS(트리 편집 거리)와 달리
행 인덱스 정렬 기반의 근사라서 TEDS-lite라고 부른다 — 행 삽입/삭제에는
관대하지 않지만, "라벨은 남았는데 셀 내용·열 구조가 깨진 표"를 열 개수
일관성보다 훨씬 세밀하게 잡는다.

한계: PDF에 괘선이 없는 표는 find_tables가 못 찾으므로 기준 그리드가
없어 None을 반환한다. 이 메트릭은 total_score에 섞지 않고 진단용으로만
리포트에 남긴다 — 골든셋 라벨과의 상관이 확인되면 그때 가중치를 준다.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

import fitz

from parsing_agent.period_columns import comparable_grid

Grid = list[list[str]]

_WS_RE = re.compile(r"\s+")


def _normalize_cell(text: str | None) -> str:
    return _WS_RE.sub(" ", (text or "").strip()).lower()


def extract_pdf_table_grids(pdf_path, *, max_pages: int | None = None) -> list[Grid]:
    """PDF에서 괘선 기반 표 그리드를 추출한다. 표가 없으면 빈 목록."""
    try:
        from parsing_agent.pdf_context import get_pdf_context

        return get_pdf_context(pdf_path).get_reference_grids(max_pages=max_pages)
    except (OSError, RuntimeError, ValueError):
        return []


def parse_markdown_table_grid(table_lines: list[str]) -> Grid:
    """마크다운 표 블록을 그리드로 변환한다. 구분선(---) 행은 제외."""
    grid: Grid = []
    for line in table_lines:
        stripped = line.strip()
        if not (stripped.startswith("|") and stripped.endswith("|")):
            continue
        cells = [_normalize_cell(cell) for cell in stripped.split("|")[1:-1]]
        if cells and all(set(cell) <= {"-", ":", " "} for cell in cells):
            continue
        grid.append(cells)
    return [row for row in grid if any(row)]


def _cell_similarity(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def teds_lite(reference: Grid, candidate: Grid) -> float:
    """행 인덱스 정렬 기반 셀 단위 유사도. 0~1.

    행 수·열 수 차이는 빈 셀과의 비교로 자연스럽게 페널티가 된다
    (큰 쪽 그리드의 전체 셀 수로 나누므로 누락·과잉 모두 감점).
    """
    if not reference or not candidate:
        return 0.0
    row_count = max(len(reference), len(candidate))
    total_cells = 0
    score = 0.0
    for row_index in range(row_count):
        ref_row = reference[row_index] if row_index < len(reference) else []
        cand_row = candidate[row_index] if row_index < len(candidate) else []
        column_count = max(len(ref_row), len(cand_row))
        for column_index in range(column_count):
            ref_cell = ref_row[column_index] if column_index < len(ref_row) else ""
            cand_cell = cand_row[column_index] if column_index < len(cand_row) else ""
            total_cells += 1
            score += _cell_similarity(ref_cell, cand_cell)
    if total_cells == 0:
        return 0.0
    return score / total_cells


def extract_reference_grids(pdf_path, *, max_pages: int | None = None) -> list[Grid]:
    """기준 그리드의 단일 진입점 — 괘선 그리드 우선, 없으면 시각 모델 그리드.

    괘선 없는 표·그림 표 문서는 find_tables가 빈 목록을 내서 심판 부재가
    된다. 그때만 docling TableFormer 그리드로 폴백한다 (편향 주의는
    docling_reference_grids docstring 참조; 미설치면 그대로 빈 목록).
    """
    grids = extract_pdf_table_grids(pdf_path, max_pages=max_pages)
    if grids:
        return grids
    try:
        from parsing_agent.docling_parser import docling_reference_grids
    except ImportError:  # pragma: no cover
        return grids
    return docling_reference_grids(pdf_path)


_TOKEN_RE = re.compile(r"\w+")


def _grid_token_set(grid: Grid) -> frozenset[str]:
    tokens: set[str] = set()
    for row in grid:
        for cell in row:
            if cell:
                tokens.update(_TOKEN_RE.findall(cell))
    return frozenset(tokens)


def _row_token_set(row: list[str]) -> frozenset[str]:
    tokens: set[str] = set()
    for cell in row:
        if cell:
            tokens.update(_TOKEN_RE.findall(cell))
    return frozenset(tokens)


def _collapse_reference_header_tiers(reference: Grid, depth: int) -> Grid | None:
    """Collapse ``depth`` (2 or 3) multi-row header tiers in ``reference`` into one ``Parent / Child`` row."""
    if len(reference) <= depth or depth < 2:
        return None
    width = max((len(r) for r in reference[:depth]), default=0)
    if width < 2:
        return None
    tiers: list[list[str]] = [
        [r[c] if c < len(r) else "" for c in range(width)]
        for r in reference[:depth]
    ]
    # Propagate parent group headers horizontally across empty spanned sibling columns,
    # except pure top-left corner stub headers over non-numeric category columns.
    body = reference[depth:]
    for lvl in range(depth - 1):
        row = tiers[lvl]
        child = tiers[lvl + 1]
        cur = ""
        cur_start = 0
        for c in range(width):
            if row[c]:
                cur = row[c]
                cur_start = c
            elif cur:
                # Propagate when child has a sub-header OR body column has digits
                col_has_digit = any(
                    c < len(br) and any(ch.isdigit() for ch in br[c])
                    for br in body
                )
                if child[c] or col_has_digit or cur_start > 0:
                    row[c] = cur
    combined_header: list[str] = []
    for c in range(width):
        parts: list[str] = []
        for lvl in range(depth):
            val = tiers[lvl][c].strip()
            if val and val not in parts:
                parts.append(val)
        combined_header.append(" / ".join(parts))
    return [combined_header, *body]


def calculate_2d_relational_binding_f1(reference: Grid, candidate: Grid) -> float:
    """Compute F1 overlap of 2D ``(row_stub, col_header, cell_value)`` relational triples."""
    from collections import Counter

    def _triples(grid: Grid) -> Counter[tuple[str, str, str]]:
        if len(grid) < 2:
            return Counter()
        hdr = grid[0]
        bag: Counter[tuple[str, str, str]] = Counter()
        for row in grid[1:]:
            if not row:
                continue
            stub = _normalize_cell(row[0])
            for c_idx in range(1, len(row)):
                val = _normalize_cell(row[c_idx])
                if not val:
                    continue
                col_h = _normalize_cell(hdr[c_idx]) if c_idx < len(hdr) else ""
                bag[(stub, col_h, val)] += 1
        return bag

    ref_t = _triples(reference)
    cand_t = _triples(candidate)
    if not ref_t and not cand_t:
        return 1.0
    if not ref_t or not cand_t:
        return 0.0
    inter = sum((ref_t & cand_t).values())
    return (2.0 * inter) / (sum(ref_t.values()) + sum(cand_t.values()))


def _teds_lite_best_offset_single(reference: Grid, candidate: Grid, *, max_offsets: int = 400) -> float:
    if not reference or not candidate:
        return 0.0
    limit = min(max(len(candidate) - 1, 0), max_offsets)
    if limit == 0:
        return teds_lite(reference, candidate)

    # Offset 0 is always evaluated; for merged multi-page tables, only probe offsets
    # whose anchor row overlaps with reference's top 2 rows (avoids 400x blind scans).
    ref_anchor_tokens = _row_token_set(reference[0])
    if len(reference) > 1:
        ref_anchor_tokens = ref_anchor_tokens | _row_token_set(reference[1])

    candidate_offsets: list[int] = [0]
    if ref_anchor_tokens:
        for offset in range(1, limit + 1):
            row_tokens = _row_token_set(candidate[offset])
            if row_tokens and (row_tokens & ref_anchor_tokens):
                candidate_offsets.append(offset)
    else:
        candidate_offsets.extend(range(1, min(limit + 1, 16)))

    best = 0.0
    ref_len = len(reference)
    # Unmatched dense rows contribute zero. Later offsets have no more
    # remaining rows, so stop when even a perfect suffix cannot win.
    width = len(reference[0])
    dense = (width > 0 and all(len(row) == width and all(row) for row in reference)
             and all(len(row) == width for row in candidate))
    for offset in candidate_offsets:
        if dense and (len(candidate) - offset) / ref_len <= best:
            break
        window = candidate[offset : offset + ref_len]
        if not window:
            break
        score = teds_lite(reference, window)
        if score > best:
            best = score
            if best >= 0.999:
                break
    return best


def teds_lite_best_offset(reference: Grid, candidate: Grid, *, max_offsets: int = 400) -> float:
    """행 오프셋 및 다단 병합 헤더(`Parent / Child`) 정렬을 허용한 TEDS-lite.

    1) 페이지 경계로 잘렸던 표를 후보가 하나로 병합하면 오프셋 정렬로 공정하게 채점한다.
    2) 원본 기준 그리드가 2~3단 병합 헤더 행을 별도 행으로 갖고 후보가 이를
       ``Parent / Child`` 단일 헤더 행으로 합친 경우, 행 인덱스가 1~2행씩 밀려
       정상 표가 오판(역감점)되는 현상을 다단 헤더 접기 비교로 해소한다.
    """
    if not reference or not candidate:
        return 0.0
    best = _teds_lite_best_offset_single(reference, candidate, max_offsets=max_offsets)
    if best < 0.999 and len(reference) >= 3 and candidate[0] and any(" / " in cell for cell in candidate[0]):
        for depth in (2, 3):
            collapsed = _collapse_reference_header_tiers(reference, depth)
            if collapsed is not None:
                alt = _teds_lite_best_offset_single(collapsed, candidate, max_offsets=max_offsets)
                if alt > best:
                    best = alt
    return best


def _extract_candidate_grids(candidate_text: str) -> list[Grid]:
    grids: list[Grid] = []
    current: list[str] = []
    for line in [*candidate_text.splitlines(), ""]:
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            current.append(line)
            continue
        if current:
            grid = parse_markdown_table_grid(current)
            if len(grid) >= 2:
                grids.append(grid)
            current = []
    return grids


def calculate_table_cell_similarity(
    reference_grids: list[Grid],
    candidate_text: str,
    *,
    grids=None,
    pair_cache=None,
    period_model=False,
) -> float | None:
    """PDF 기준 그리드 각각을 후보의 가장 비슷한 표와 매칭해 평균 낸다.

    기준 그리드가 없으면 None (메트릭 미적용). 후보에 표가 하나도 없으면
    0.0 — 원본에 괘선 표가 있는데 후보가 표를 전부 잃은 경우다.
    """
    if not reference_grids:
        return None
    candidate_grids = (
        grids if grids is not None else _extract_candidate_grids(candidate_text)
    )
    if not candidate_grids:
        return 0.0

    # Pre-compute token sets once to rank candidate tables by token overlap descending
    # so the true match hits best >= 0.999 immediately (avoiding MxK SequenceMatcher scans).
    cand_tokens = [_grid_token_set(grid) for grid in candidate_grids]
    total = 0.0
    for reference in reference_grids:
        ref_tokens = _grid_token_set(reference)
        ref_len = len(ref_tokens)
        if ref_tokens:
            scored_candidates = [
                (len(ref_tokens & cand_tokens[idx]), idx)
                for idx in range(len(candidate_grids))
                if not cand_tokens[idx] or (ref_tokens & cand_tokens[idx])
            ]
            scored_candidates.sort(key=lambda item: item[0], reverse=True)
            ordered_indices = [idx for _, idx in scored_candidates]
            top_overlap = scored_candidates[0][0] if scored_candidates else 0
        else:
            ordered_indices = list(range(len(candidate_grids)))
            top_overlap = 0

        best = 0.0
        for idx in ordered_indices:
            if best >= 0.999:
                break
            # Skip candidates whose token overlap is far below the already-found best match
            if ref_len > 0 and best >= 0.85 and len(ref_tokens & cand_tokens[idx]) < top_overlap * 0.6:
                break
            source_grid = (
                comparable_grid(reference, candidate_grids[idx])
                if period_model
                else reference
            )
            if pair_cache is None:
                score = teds_lite_best_offset(source_grid, candidate_grids[idx])
            else:
                key = (
                    tuple(map(tuple, source_grid)),
                    tuple(map(tuple, candidate_grids[idx])),
                )
                if key not in pair_cache:
                    if len(pair_cache) >= 512:
                        pair_cache.pop(next(iter(pair_cache)))
                    pair_cache[key] = teds_lite_best_offset(
                        source_grid, candidate_grids[idx]
                    )
                score = pair_cache[key]
            if score > best:
                best = score
        total += best
    return total / len(reference_grids)
