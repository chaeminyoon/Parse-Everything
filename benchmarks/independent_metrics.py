"""Independent external evaluation metrics decoupled from parsing_agent.

Implements standard, self-contained document parsing metrics with zero imports
from ``src/parsing_agent`` so benchmark comparisons avoid self-metric bias:

- ``compute_cer``: Character Error Rate via exact Levenshtein distance.
- ``compute_wer``: Word Error Rate via exact token Levenshtein distance.
- ``compute_teds``: Tree-Edit-Distance-based Similarity (Zhang-Shasha DP over
  ``table -> tr -> td`` ordered labeled trees) with optimal multi-table matching.
- ``compute_heading_tree_f1``: Precision, recall, and F1 over ordered
  ``(level, normalized_text)`` Markdown ATX headings.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from html.parser import HTMLParser
import re
from typing import Sequence

_WS_RE = re.compile(r"\s+")
_ATX_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_MD_BOLD_ITALIC_RE = re.compile(r"(\*\*|__|\*|_)(.+?)\1")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_HTML_TABLE_BLOCK_RE = re.compile(r"<table\b[^>]*>.*?</table>", re.IGNORECASE | re.DOTALL)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def normalize_whitespace(text: str) -> str:
    """Collapse arbitrary whitespace runs into single spaces and strip ends."""
    return _WS_RE.sub(" ", (text or "").strip())


def _levenshtein_distance(seq_a: Sequence, seq_b: Sequence) -> int:
    """Exact edit distance using Myers' bit-parallel algorithm in pure Python."""
    if seq_a == seq_b:
        return 0
    m = len(seq_a)
    n = len(seq_b)
    if m == 0:
        return n
    if n == 0:
        return m

    # Trim common prefix and suffix to shrink the bitvector width.
    start = 0
    limit = min(m, n)
    while start < limit and seq_a[start] == seq_b[start]:
        start += 1
    end_a = m
    end_b = n
    while end_a > start and end_b > start and seq_a[end_a - 1] == seq_b[end_b - 1]:
        end_a -= 1
        end_b -= 1

    a = seq_a[start:end_a]
    b = seq_b[start:end_b]
    m = len(a)
    n = len(b)
    if m == 0:
        return n
    if n == 0:
        return m

    # Keep the shorter sequence on the bitvector side for speed.
    if m > n:
        a, b = b, a
        m, n = n, m

    mask = (1 << m) - 1
    peq: dict[object, int] = defaultdict(int)
    for idx, item in enumerate(a):
        peq[item] |= 1 << idx

    pv = mask
    mv = 0
    score = m
    high_bit = 1 << (m - 1)

    for item in b:
        eq = peq.get(item, 0)
        xv = eq | mv
        xh = (((eq & pv) + pv) ^ pv) | eq
        ph = mv | (~(xh | pv) & mask)
        mh = pv & xh
        if ph & high_bit:
            score += 1
        elif mh & high_bit:
            score -= 1
        ph = ((ph << 1) | 1) & mask
        mh = (mh << 1) & mask
        pv = mh | (~(xv | ph) & mask)
        mv = ph & xv

    return score


def compute_cer(reference: str, hypothesis: str) -> float:
    """Compute Character Error Rate (CER) after whitespace normalization."""
    ref_norm = normalize_whitespace(reference)
    hyp_norm = normalize_whitespace(hypothesis)
    if not ref_norm and not hyp_norm:
        return 0.0
    if not ref_norm:
        return 1.0
    dist = _levenshtein_distance(ref_norm, hyp_norm)
    return dist / len(ref_norm)


def compute_wer(reference: str, hypothesis: str) -> float:
    """Compute Word Error Rate (WER) after whitespace normalization."""
    ref_words = normalize_whitespace(reference).split()
    hyp_words = normalize_whitespace(hypothesis).split()
    if not ref_words and not hyp_words:
        return 0.0
    if not ref_words:
        return 1.0
    dist = _levenshtein_distance(ref_words, hyp_words)
    return dist / len(ref_words)


def markdown_to_plain_text(markdown: str) -> str:
    """Convert Markdown/HTML output to plain text for CER/WER comparison."""
    cleaned = _HTML_COMMENT_RE.sub(" ", markdown or "")
    cleaned = re.sub(r"<br\s*/?>", " ", cleaned, flags=re.IGNORECASE)
    lines: list[str] = []
    in_fence = False
    fence_char = ""

    for raw_line in cleaned.splitlines():
        fence_match = _FENCE_RE.match(raw_line)
        if fence_match:
            marker = fence_match.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
                continue
            if marker == fence_char:
                in_fence = False
                fence_char = ""
                continue

        line = raw_line.strip()
        if not line:
            continue

        # Strip ATX heading prefix.
        heading_match = _ATX_HEADING_RE.match(line)
        if heading_match:
            line = heading_match.group(2).strip()
        else:
            line = _LIST_PREFIX_RE.sub("", line)

        # Handle Markdown pipe table lines and drop separator lines.
        if "|" in line and (line.startswith("|") or line.endswith("|") or line.count("|") >= 2):
            inner = line.strip("|")
            cells = [cell.strip() for cell in inner.split("|")]
            if cells and all(cell and set(cell) <= {"-", ":", " "} for cell in cells):
                continue
            line = " ".join(cell for cell in cells if cell)

        line = _HTML_TAG_RE.sub(" ", line)
        line = _MD_LINK_RE.sub(r"\1", line)
        for _ in range(2):
            line = _MD_BOLD_ITALIC_RE.sub(r"\2", line)
        line = line.replace("`", "")
        line = normalize_whitespace(line)
        if line:
            lines.append(line)

    return normalize_whitespace(" ".join(lines))


# ---------------------------------------------------------------------------
# TEDS (Zhang-Shasha ordered labeled tree edit distance over table -> tr -> td)
# ---------------------------------------------------------------------------


@dataclass
class _TreeNode:
    tag: str
    text: str = ""
    children: list[_TreeNode] = field(default_factory=list)


class _HtmlTableTreeParser(HTMLParser):
    """Parse HTML ``<table>`` fragments into ``table -> tr -> td`` trees."""

    def __init__(self, *, structure_only: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._structure_only = structure_only
        self.tables: list[_TreeNode] = []
        self._current_table: _TreeNode | None = None
        self._current_row: _TreeNode | None = None
        self._in_cell = False
        self._cell_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        lowered = tag.lower()
        if lowered == "table":
            self._current_table = _TreeNode(tag="table")
        elif lowered == "tr" and self._current_table is not None:
            self._current_row = _TreeNode(tag="tr")
        elif lowered in {"td", "th"} and self._current_row is not None:
            self._in_cell = True
            self._cell_chunks = []
        elif lowered == "br" and self._in_cell:
            self._cell_chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered in {"td", "th"} and self._in_cell and self._current_row is not None:
            cell_text = "" if self._structure_only else normalize_whitespace("".join(self._cell_chunks))
            self._current_row.children.append(_TreeNode(tag="td", text=cell_text))
            self._in_cell = False
            self._cell_chunks = []
        elif lowered == "tr" and self._current_row is not None and self._current_table is not None:
            if self._current_row.children:
                self._current_table.children.append(self._current_row)
            self._current_row = None
        elif lowered == "table" and self._current_table is not None:
            if self._current_table.children:
                self.tables.append(self._current_table)
            self._current_table = None

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_chunks.append(data)


def _clean_md_cell(cell: str) -> str:
    text = re.sub(r"<br\s*/?>", " ", cell, flags=re.IGNORECASE)
    text = _HTML_TAG_RE.sub(" ", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    for _ in range(2):
        text = _MD_BOLD_ITALIC_RE.sub(r"\2", text)
    text = text.replace("`", "")
    return normalize_whitespace(text)


def _is_md_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(bool(cell) and set(cell) <= {"-", ":", " "} for cell in cells)


def _markdown_block_to_tree(lines: list[str], *, structure_only: bool) -> _TreeNode | None:
    rows: list[list[str]] = []
    saw_separator = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("|"):
            stripped = stripped[1:]
        if stripped.endswith("|"):
            stripped = stripped[:-1]
        raw_cells = [cell.strip() for cell in stripped.split("|")]
        if _is_md_separator_row(raw_cells):
            saw_separator = True
            continue
        rows.append(["" if structure_only else _clean_md_cell(cell) for cell in raw_cells])

    if not rows or (len(rows) < 2 and not saw_separator):
        return None
    if max((len(r) for r in rows), default=0) < 2 and not saw_separator:
        return None

    table_node = _TreeNode(tag="table")
    for row in rows:
        row_node = _TreeNode(tag="tr", children=[_TreeNode(tag="td", text=cell) for cell in row])
        table_node.children.append(row_node)
    return table_node if table_node.children else None


def _parse_html_tables(html_text: str, *, structure_only: bool) -> list[_TreeNode]:
    parser = _HtmlTableTreeParser(structure_only=structure_only)
    parser.feed(html_text)
    parser.close()
    return parser.tables


def _extract_predicted_table_trees(pred_markdown: str, *, structure_only: bool) -> list[_TreeNode]:
    """Extract Markdown pipe tables and HTML <table> blocks in document order."""
    if not pred_markdown:
        return []

    # Replace HTML table blocks with unique placeholders so document order is preserved.
    html_trees: list[_TreeNode] = []
    placeholder_prefix = "@@HTML_TABLE_"

    def _replace_html_table(match: re.Match[str]) -> str:
        parsed = _parse_html_tables(match.group(0), structure_only=structure_only)
        if not parsed:
            return "\n"
        tokens: list[str] = []
        for tree in parsed:
            idx = len(html_trees)
            html_trees.append(tree)
            tokens.append(f"\n{placeholder_prefix}{idx}@@\n")
        return "\n".join(tokens)

    text_with_tokens = _HTML_TABLE_BLOCK_RE.sub(_replace_html_table, pred_markdown)
    trees: list[_TreeNode] = []
    md_buffer: list[str] = []
    in_fence = False
    fence_char = ""

    def _flush_md() -> None:
        if md_buffer:
            tree = _markdown_block_to_tree(md_buffer, structure_only=structure_only)
            if tree is not None:
                trees.append(tree)
            md_buffer.clear()

    for line in [*text_with_tokens.splitlines(), ""]:
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            _flush_md()
            marker = fence_match.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            continue
        if in_fence:
            continue

        stripped = line.strip()
        if stripped.startswith(placeholder_prefix) and stripped.endswith("@@"):
            _flush_md()
            idx_str = stripped[len(placeholder_prefix) : -2]
            if idx_str.isdigit():
                trees.append(html_trees[int(idx_str)])
            continue

        if "|" in stripped and (stripped.startswith("|") or stripped.endswith("|") or stripped.count("|") >= 2):
            md_buffer.append(line)
        else:
            _flush_md()

    return trees


def _index_tree(root: _TreeNode) -> tuple[list[_TreeNode], list[int], list[int]]:
    """Return 1-indexed postorder nodes, leftmost leaf indices, and keyroots."""
    nodes: list[_TreeNode] = [None]  # type: ignore[list-item]
    leftmost: list[int] = [0]

    def _postorder(node: _TreeNode) -> int:
        first_leaf: int | None = None
        for child in node.children:
            child_left = _postorder(child)
            if first_leaf is None:
                first_leaf = child_left
        idx = len(nodes)
        nodes.append(node)
        l_idx = idx if first_leaf is None else first_leaf
        leftmost.append(l_idx)
        return l_idx

    _postorder(root)

    seen_left: set[int] = set()
    keyroots: list[int] = []
    for idx in range(len(nodes) - 1, 0, -1):
        l_idx = leftmost[idx]
        if l_idx not in seen_left:
            seen_left.add(l_idx)
            keyroots.append(idx)
    keyroots.reverse()
    return nodes, leftmost, keyroots


def _node_relabel_cost(a: _TreeNode, b: _TreeNode, *, structure_only: bool) -> float:
    if a.tag != b.tag:
        return 1.0
    if a.tag != "td" or structure_only:
        return 0.0
    if not a.text and not b.text:
        return 0.0
    if a.text == b.text:
        return 0.0
    max_len = max(len(a.text), len(b.text))
    return _levenshtein_distance(a.text, b.text) / max_len


def tree_edit_distance(tree_a: _TreeNode, tree_b: _TreeNode, *, structure_only: bool = False) -> float:
    """Exact Zhang-Shasha ordered labeled tree edit distance."""
    nodes_a, left_a, kr_a = _index_tree(tree_a)
    nodes_b, left_b, kr_b = _index_tree(tree_b)
    n_a = len(nodes_a) - 1
    n_b = len(nodes_b) - 1

    treedist = [[0.0] * (n_b + 1) for _ in range(n_a + 1)]

    for i_root in kr_a:
        li = left_a[i_root]
        rows = i_root - li + 1
        for j_root in kr_b:
            lj = left_b[j_root]
            cols = j_root - lj + 1
            fd = [[0.0] * (cols + 1) for _ in range(rows + 1)]

            for i_off in range(1, rows + 1):
                fd[i_off][0] = fd[i_off - 1][0] + 1.0
            for j_off in range(1, cols + 1):
                fd[0][j_off] = fd[0][j_off - 1] + 1.0

            for i_off in range(1, rows + 1):
                i = li + i_off - 1
                for j_off in range(1, cols + 1):
                    j = lj + j_off - 1
                    if left_a[i] == li and left_b[j] == lj:
                        relabel = _node_relabel_cost(nodes_a[i], nodes_b[j], structure_only=structure_only)
                        best = min(
                            fd[i_off - 1][j_off] + 1.0,
                            fd[i_off][j_off - 1] + 1.0,
                            fd[i_off - 1][j_off - 1] + relabel,
                        )
                        fd[i_off][j_off] = best
                        treedist[i][j] = best
                    else:
                        p = left_a[i] - li
                        q = left_b[j] - lj
                        fd[i_off][j_off] = min(
                            fd[i_off - 1][j_off] + 1.0,
                            fd[i_off][j_off - 1] + 1.0,
                            fd[p][q] + treedist[i][j],
                        )

    return treedist[n_a][n_b]


def _tree_size(node: _TreeNode) -> int:
    return 1 + sum(_tree_size(child) for child in node.children)


def _min_cost_assignment(cost_matrix: list[list[float]]) -> list[tuple[int, int]]:
    """Hungarian (Jonker-Volgenant) optimal rectangular min-cost assignment."""
    n_rows = len(cost_matrix)
    n_cols = len(cost_matrix[0]) if n_rows else 0
    if n_rows == 0 or n_cols == 0:
        return []

    transposed = False
    if n_rows > n_cols:
        transposed = True
        cost = [[cost_matrix[r][c] for r in range(n_rows)] for c in range(n_cols)]
        n_rows, n_cols = n_cols, n_rows
    else:
        cost = cost_matrix

    inf = float("inf")
    u = [0.0] * (n_rows + 1)
    v = [0.0] * (n_cols + 1)
    p = [0] * (n_cols + 1)
    way = [0] * (n_cols + 1)

    for i in range(1, n_rows + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (n_cols + 1)
        used = [False] * (n_cols + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            for j in range(1, n_cols + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(n_cols + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    pairs: list[tuple[int, int]] = []
    for j in range(1, n_cols + 1):
        if p[j] != 0:
            r_idx = p[j] - 1
            c_idx = j - 1
            pairs.append((c_idx, r_idx) if transposed else (r_idx, c_idx))
    return pairs


def compute_teds(
    ref_tables_html: list[str],
    pred_markdown: str,
    structure_only: bool = False,
) -> float | None:
    """Compute normalized TEDS similarity in [0.0, 1.0], or None if no ref tables."""
    ref_trees: list[_TreeNode] = []
    for html_frag in ref_tables_html:
        ref_trees.extend(_parse_html_tables(html_frag, structure_only=structure_only))
    if not ref_trees:
        return None

    pred_trees = _extract_predicted_table_trees(pred_markdown, structure_only=structure_only)
    ref_sizes = [_tree_size(tree) for tree in ref_trees]
    if not pred_trees:
        return 0.0

    pred_sizes = [_tree_size(tree) for tree in pred_trees]
    ted_matrix = [
        [tree_edit_distance(r_tree, p_tree, structure_only=structure_only) for p_tree in pred_trees]
        for r_tree in ref_trees
    ]
    # Minimize total TED = sum_{matched} TED(i,j) + sum_{unmatched} size.
    # Equivalently minimize sum_{matched} (TED(i,j) - ref_size[i] - pred_size[j]).
    cost_matrix = [
        [ted_matrix[i][j] - ref_sizes[i] - pred_sizes[j] for j in range(len(pred_trees))]
        for i in range(len(ref_trees))
    ]
    pairs = _min_cost_assignment(cost_matrix)

    matched_ref = {i for i, _ in pairs}
    matched_pred = {j for _, j in pairs}
    total_ted = sum(ted_matrix[i][j] for i, j in pairs)
    total_ted += sum(ref_sizes[i] for i in range(len(ref_trees)) if i not in matched_ref)
    total_ted += sum(pred_sizes[j] for j in range(len(pred_trees)) if j not in matched_pred)

    total_max = sum(max(ref_sizes[i], pred_sizes[j]) for i, j in pairs)
    total_max += sum(ref_sizes[i] for i in range(len(ref_trees)) if i not in matched_ref)
    total_max += sum(pred_sizes[j] for j in range(len(pred_trees)) if j not in matched_pred)

    if total_max <= 0:
        return 1.0
    return max(0.0, min(1.0, 1.0 - (total_ted / total_max)))


# ---------------------------------------------------------------------------
# Heading Tree F1
# ---------------------------------------------------------------------------


def _normalize_heading_text(text: str) -> str:
    cleaned = _MD_LINK_RE.sub(r"\1", text or "")
    for _ in range(2):
        cleaned = _MD_BOLD_ITALIC_RE.sub(r"\2", cleaned)
    cleaned = cleaned.replace("`", "")
    return normalize_whitespace(cleaned).lower()


def extract_markdown_headings(markdown: str) -> list[tuple[int, str]]:
    """Extract ``(level, normalized_text)`` ATX headings outside code fences."""
    headings: list[tuple[int, str]] = []
    in_fence = False
    fence_char = ""
    for line in (markdown or "").splitlines():
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
                continue
            if marker == fence_char:
                in_fence = False
                fence_char = ""
                continue
        if in_fence:
            continue
        match = _ATX_HEADING_RE.match(line)
        if not match:
            continue
        level = len(match.group(1))
        text = _normalize_heading_text(match.group(2))
        if text:
            headings.append((level, text))
    return headings


def _lcs_length(seq_a: Sequence, seq_b: Sequence) -> int:
    if not seq_a or not seq_b:
        return 0
    dp = [0] * (len(seq_b) + 1)
    for item_a in seq_a:
        prev = 0
        for idx, item_b in enumerate(seq_b, start=1):
            cur = dp[idx]
            if item_a == item_b:
                dp[idx] = prev + 1
            elif dp[idx - 1] > dp[idx]:
                dp[idx] = dp[idx - 1]
            prev = cur
    return dp[-1]


def compute_heading_tree_f1(
    ref_headings: list[tuple[int, str]],
    pred_markdown: str,
) -> dict[str, float]:
    """Compute precision, recall, F1 over ordered ``(level, text)`` headings."""
    norm_ref = [
        (int(level), _normalize_heading_text(text))
        for level, text in ref_headings
        if _normalize_heading_text(text)
    ]
    norm_pred = extract_markdown_headings(pred_markdown)

    if not norm_ref and not norm_pred:
        return {"precision": 1.0, "recall": 1.0, "f1": 1.0}
    if not norm_ref:
        return {"precision": 0.0, "recall": 1.0, "f1": 0.0}
    if not norm_pred:
        return {"precision": 0.0, "recall": 0.0, "f1": 0.0}

    tp = _lcs_length(norm_ref, norm_pred)
    precision = tp / len(norm_pred)
    recall = tp / len(norm_ref)
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}
