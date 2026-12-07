"""Generate deterministic Ground-Truth PDF suite and gt_spec.json.

Creates 6 realistic PDFs in ``benchmarks/gt_pdfs/`` with real extractable
UTF-8 Korean + English text (via system TrueType/TTC font embedding + subsetting)
and matching ground-truth specifications in ``benchmarks/gt_pdfs/gt_spec.json``:

1. ``01_nested_technical_spec.pdf``   -- H1/H2/H3 hierarchy + paragraphs + bullets
2. ``02_bilingual_report.pdf``        -- Mixed Korean + English headings and prose
3. ``03_bordered_table.pdf``          -- Dense bordered metrics/financial table
4. ``04_borderless_table.pdf``        -- Whitespace / subtle-rule borderless table
5. ``05_multipage_split_table.pdf``   -- 2-page split table with repeated header
6. ``06_mixed_report.pdf``            -- Sections + prose + 2 tables + units
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
from typing import Any

import fitz

DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "gt_pdfs"

_FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)

PAGE_WIDTH = 595.0  # A4
PAGE_HEIGHT = 842.0
MARGIN_X = 54.0
MARGIN_TOP = 56.0
MARGIN_BOTTOM = 56.0
CONTENT_WIDTH = PAGE_WIDTH - 2 * MARGIN_X

HEADING_SIZES = {1: 19.0, 2: 14.5, 3: 12.0}
BODY_SIZE = 10.2
TABLE_SIZE = 9.2


def resolve_unicode_font() -> Path:
    for candidate in _FONT_CANDIDATES:
        path = Path(candidate)
        if path.exists():
            return path
    raise FileNotFoundError(
        "No suitable UTF-8 system font found. Checked: " + ", ".join(_FONT_CANDIDATES)
    )


def _table_to_html(headers: list[str], rows: list[list[str]]) -> str:
    parts = ["<table><thead><tr>"]
    for cell in headers:
        parts.append(f"<th>{html.escape(cell)}</th>")
    parts.append("</tr></thead><tbody>")
    for row in rows:
        parts.append("<tr>")
        for cell in row:
            parts.append(f"<td>{html.escape(cell)}</td>")
        parts.append("</tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


class _PdfCanvas:
    """Simple deterministic layout helper using a single embedded UTF-8 font."""

    def __init__(self, font_path: Path) -> None:
        self.doc = fitz.open()
        self.font_path = str(font_path)
        self.font = fitz.Font(fontfile=self.font_path)
        self.page: fitz.Page | None = None
        self.y = MARGIN_TOP
        self.toc: list[list[Any]] = []
        self.new_page()

    def new_page(self) -> None:
        self.page = self.doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        self.page.insert_font(fontname="u8", fontfile=self.font_path)
        self.y = MARGIN_TOP

    def _ensure_space(self, needed: float) -> None:
        if self.y + needed > PAGE_HEIGHT - MARGIN_BOTTOM:
            self.new_page()

    def _wrap_text(self, text: str, fontsize: float, max_width: float) -> list[str]:
        words = text.split(" ")
        lines: list[str] = []
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if self.font.text_length(candidate, fontsize=fontsize) <= max_width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                current = word
        if current:
            lines.append(current)
        return lines or [""]

    def add_heading(self, level: int, text: str, *, record_toc: bool = False) -> None:
        fontsize = HEADING_SIZES[level]
        line_height = fontsize * 1.45
        space_before = {1: 12.0, 2: 9.0, 3: 6.0}[level]
        self._ensure_space(space_before + line_height + 6.0)
        self.y += space_before
        assert self.page is not None
        # Slight horizontal accent rule for H1 to reinforce visual hierarchy
        self.page.insert_text(
            (MARGIN_X, self.y + fontsize),
            text,
            fontname="u8",
            fontsize=fontsize,
            color=(0.1, 0.12, 0.18),
        )
        if record_toc:
            self.toc.append([level, text, self.doc.page_count])
        self.y += line_height + 2.0

    def add_paragraph(self, text: str, *, indent: float = 0.0, space_after: float = 7.0) -> None:
        lines = self._wrap_text(text, BODY_SIZE, CONTENT_WIDTH - indent)
        line_height = BODY_SIZE * 1.48
        for line in lines:
            self._ensure_space(line_height)
            assert self.page is not None
            self.page.insert_text(
                (MARGIN_X + indent, self.y + BODY_SIZE),
                line,
                fontname="u8",
                fontsize=BODY_SIZE,
                color=(0.12, 0.12, 0.12),
            )
            self.y += line_height
        self.y += space_after

    def add_bullets(self, items: list[str]) -> None:
        line_height = BODY_SIZE * 1.45
        for item in items:
            wrapped = self._wrap_text(item, BODY_SIZE, CONTENT_WIDTH - 22.0)
            self._ensure_space(line_height * len(wrapped))
            assert self.page is not None
            for idx, line in enumerate(wrapped):
                prefix = "- " if idx == 0 else "  "
                self.page.insert_text(
                    (MARGIN_X + 10.0, self.y + BODY_SIZE),
                    f"{prefix}{line}",
                    fontname="u8",
                    fontsize=BODY_SIZE,
                    color=(0.12, 0.12, 0.12),
                )
                self.y += line_height
        self.y += 6.0

    def draw_table_rows(
        self,
        headers: list[str],
        rows: list[list[str]],
        col_widths: list[float],
        *,
        bordered: bool = True,
        subtle_rules: bool = False,
        right_align_cols: set[int] | None = None,
        repeat_header_on_split: bool = False,
    ) -> None:
        right_cols = right_align_cols or set()
        row_height = 22.0
        x_starts = [MARGIN_X]
        for width in col_widths[:-1]:
            x_starts.append(x_starts[-1] + width)
        total_w = sum(col_widths)

        def _draw_row(cells: list[str], *, is_header: bool) -> None:
            assert self.page is not None
            y0 = self.y
            y1 = y0 + row_height
            if bordered:
                if is_header:
                    self.page.draw_rect(
                        fitz.Rect(MARGIN_X, y0, MARGIN_X + total_w, y1),
                        color=(0.25, 0.25, 0.25),
                        fill=(0.91, 0.93, 0.96),
                        width=0.7,
                    )
                else:
                    self.page.draw_rect(
                        fitz.Rect(MARGIN_X, y0, MARGIN_X + total_w, y1),
                        color=(0.35, 0.35, 0.35),
                        width=0.6,
                    )
                for col_x in x_starts[1:]:
                    self.page.draw_line((col_x, y0), (col_x, y1), color=(0.35, 0.35, 0.35), width=0.6)
            elif subtle_rules:
                if is_header:
                    self.page.draw_line(
                        (MARGIN_X, y1), (MARGIN_X + total_w, y1), color=(0.55, 0.55, 0.55), width=0.8
                    )
                else:
                    self.page.draw_line(
                        (MARGIN_X, y1), (MARGIN_X + total_w, y1), color=(0.86, 0.86, 0.86), width=0.4
                    )

            text_y = y0 + 14.5
            for col_idx, cell_text in enumerate(cells):
                col_x = x_starts[col_idx]
                col_w = col_widths[col_idx]
                if col_idx in right_cols and not is_header:
                    text_w = self.font.text_length(cell_text, fontsize=TABLE_SIZE)
                    tx = col_x + col_w - 6.0 - text_w
                else:
                    tx = col_x + 6.0
                self.page.insert_text(
                    (tx, text_y),
                    cell_text,
                    fontname="u8",
                    fontsize=TABLE_SIZE,
                    color=(0.1, 0.1, 0.1),
                )
            self.y = y1

        self._ensure_space(row_height * 2)
        _draw_row(headers, is_header=True)
        for row in rows:
            if self.y + row_height > PAGE_HEIGHT - MARGIN_BOTTOM:
                self.new_page()
                if repeat_header_on_split:
                    _draw_row(headers, is_header=True)
            _draw_row(row, is_header=False)
        self.y += 10.0

    def save(self, path: Path, *, set_toc: bool = False) -> None:
        if set_toc and self.toc:
            self.doc.set_toc(self.toc)
        self.doc.subset_fonts()
        self.doc.save(str(path), garbage=4, deflate=True)
        self.doc.close()


def _build_01_nested_technical_spec(out_dir: Path, font_path: Path) -> dict[str, Any]:
    filename = "01_nested_technical_spec.pdf"
    headings = [
        (1, "1. System Architecture Specification"),
        (2, "1.1 Ingestion Pipeline"),
        (3, "1.1.1 Document Normalization"),
        (3, "1.1.2 Metadata Extraction"),
        (2, "1.2 Evaluation Contract"),
        (3, "1.2.1 Deterministic Scoring"),
        (1, "2. Deployment Requirements"),
        (2, "2.1 Runtime Constraints"),
    ]
    paragraphs = {
        "p1": (
            "The parsing workflow converts heterogeneous technical documents into structured "
            "Markdown while preserving reading order, section hierarchy, and tabular evidence."
        ),
        "p2": (
            "Each incoming file is validated by media signature, normalized to UTF-8 encoding, "
            "and indexed per page before entering the parser pool."
        ),
        "p3": (
            "Page dimensions, embedded bookmark outlines, and raster density diagnostics are "
            "recorded as immutable source metadata."
        ),
        "p4": (
            "Deterministic checks verify token coverage, heading continuity, and table cell "
            "alignment prior to any optional model-assisted repair step."
        ),
        "p5": (
            "Keyless deployments execute offline with zero external network calls and enforce "
            "strict rollback guarantees whenever a repair candidate degrades quality."
        ),
    }
    bullets_1 = [
        "Normalize Unicode whitespace and strip control bytes.",
        "Preserve page boundary markers for multi-page traceability.",
        "Reject malformed patches that omit source numeric tokens.",
    ]
    bullets_2 = [
        "Python 3.11 or newer runtime with PyMuPDF installed.",
        "Java 17 or newer for opendataloader-pdf subprocess execution.",
        "Deterministic execution ceiling under 10 seconds per short report.",
    ]

    canvas = _PdfCanvas(font_path)
    canvas.add_heading(1, headings[0][1], record_toc=True)
    canvas.add_paragraph(paragraphs["p1"])
    canvas.add_heading(2, headings[1][1], record_toc=True)
    canvas.add_heading(3, headings[2][1], record_toc=True)
    canvas.add_paragraph(paragraphs["p2"])
    canvas.add_bullets(bullets_1)
    canvas.add_heading(3, headings[3][1], record_toc=True)
    canvas.add_paragraph(paragraphs["p3"])
    canvas.add_heading(2, headings[4][1], record_toc=True)
    canvas.add_heading(3, headings[5][1], record_toc=True)
    canvas.add_paragraph(paragraphs["p4"])
    canvas.add_heading(1, headings[6][1], record_toc=True)
    canvas.add_heading(2, headings[7][1], record_toc=True)
    canvas.add_paragraph(paragraphs["p5"])
    canvas.add_bullets(bullets_2)
    canvas.save(out_dir / filename, set_toc=True)

    ref_parts = [
        headings[0][1],
        paragraphs["p1"],
        headings[1][1],
        headings[2][1],
        paragraphs["p2"],
        *bullets_1,
        headings[3][1],
        paragraphs["p3"],
        headings[4][1],
        headings[5][1],
        paragraphs["p4"],
        headings[6][1],
        headings[7][1],
        paragraphs["p5"],
        *bullets_2,
    ]
    return {
        "filename": filename,
        "category": "nested_headings",
        "reference_text": " ".join(ref_parts),
        "tables_html": [],
        "headings": [list(item) for item in headings],
    }


def _build_02_bilingual_report(out_dir: Path, font_path: Path) -> dict[str, Any]:
    filename = "02_bilingual_report.pdf"
    headings = [
        (1, "제1장 환경영향 모니터링 개요"),
        (2, "1.1 수질 및 대기 측정 기준"),
        (2, "1.2 데이터 검증 및 보고 절차"),
        (1, "제2장 현장 조사 결과"),
        (2, "2.1 주요 권고 사항"),
    ]
    p1 = (
        "본 보고서는 연안 개발 사업 구역의 2026년 2분기 수질 및 대기질 측정 결과를 요약한다. "
        "All field measurements follow KMOE QA/QC protocols with dual sensor calibration."
    )
    p2 = (
        "해양 수질 기준은 BOD 2.0 mg/L 이하, COD 2.5 mg/L 이하로 설정되었으며, "
        "대기질 미세먼지 PM10 일평균 농도는 45 ug/m3 이내에서 안정적으로 유지되었다."
    )
    p3 = (
        "Automated ingestion pipelines validate timestamp continuity, missing sensor flags, "
        "and unit consistency before publishing weekly compliance summaries."
    )
    p4 = (
        "총 12개 연안 정점에서 수집된 480건의 시료 중 기준치 초과 사례는 0건으로 확인되었다. "
        "Turbidity spikes during storm events returned to baseline within 18 hours."
    )
    p5 = (
        "향후 동계 계절풍 기간에는 부유사 확산 방지막의 고정 상태를 주 2회 점검하고 "
        "raw telemetry logs를 아카이브에 영구 보관할 것을 권고한다."
    )

    canvas = _PdfCanvas(font_path)
    canvas.add_heading(1, headings[0][1])
    canvas.add_paragraph(p1)
    canvas.add_heading(2, headings[1][1])
    canvas.add_paragraph(p2)
    canvas.add_heading(2, headings[2][1])
    canvas.add_paragraph(p3)
    canvas.add_heading(1, headings[3][1])
    canvas.add_paragraph(p4)
    canvas.add_heading(2, headings[4][1])
    canvas.add_paragraph(p5)
    canvas.save(out_dir / filename, set_toc=False)

    ref_parts = [headings[0][1], p1, headings[1][1], p2, headings[2][1], p3, headings[3][1], p4, headings[4][1], p5]
    return {
        "filename": filename,
        "category": "bilingual_prose",
        "reference_text": " ".join(ref_parts),
        "tables_html": [],
        "headings": [list(item) for item in headings],
    }


def _build_03_bordered_table(out_dir: Path, font_path: Path) -> dict[str, Any]:
    filename = "03_bordered_table.pdf"
    headings = [
        (1, "Quarterly Financial and Operational Metrics"),
        (2, "3.1 Regional Performance Summary"),
    ]
    intro = (
        "The following table summarizes audited quarterly revenue, operating margin, "
        "active deployments, and SLA compliance across five regional clusters."
    )
    headers = ["Region", "Revenue ($M)", "Margin (%)", "Nodes", "Latency (ms)", "SLA (%)"]
    rows = [
        ["Seoul-KR", "42.8", "24.5", "128", "14.2", "99.95"],
        ["Tokyo-JP", "38.1", "21.9", "112", "16.8", "99.92"],
        ["Singapore", "29.4", "26.1", "96", "19.4", "99.98"],
        ["Frankfurt", "51.0", "23.2", "164", "18.1", "99.94"],
        ["Virginia-US", "64.7", "27.8", "210", "12.6", "99.99"],
        ["Oregon-US", "33.5", "22.4", "104", "15.9", "99.91"],
        ["Total / Avg", "259.5", "24.3", "814", "16.2", "99.95"],
    ]
    closing = "All figures reflect GAAP-aligned quarterly closes verified prior to board distribution."

    canvas = _PdfCanvas(font_path)
    canvas.add_heading(1, headings[0][1])
    canvas.add_heading(2, headings[1][1])
    canvas.add_paragraph(intro)
    canvas.draw_table_rows(
        headers,
        rows,
        col_widths=[95.0, 88.0, 78.0, 68.0, 88.0, 70.0],
        bordered=True,
        right_align_cols={1, 2, 3, 4, 5},
    )
    canvas.add_paragraph(closing)
    canvas.save(out_dir / filename, set_toc=False)

    table_tokens = [*headers, *[cell for row in rows for cell in row]]
    ref_parts = [headings[0][1], headings[1][1], intro, *table_tokens, closing]
    return {
        "filename": filename,
        "category": "bordered_table",
        "reference_text": " ".join(ref_parts),
        "tables_html": [_table_to_html(headers, rows)],
        "headings": [list(item) for item in headings],
    }


def _build_04_borderless_table(out_dir: Path, font_path: Path) -> dict[str, Any]:
    filename = "04_borderless_table.pdf"
    headings = [
        (1, "Sensor Calibration Schedule"),
        (2, "4.1 Station Baseline Parameters"),
    ]
    intro = (
        "Field instrumentation listed below uses whitespace-aligned tabular formatting "
        "without vertical grid borders."
    )
    headers = ["Station ID", "Parameter", "Sensor Model", "Interval (d)", "Drift Limit"]
    rows = [
        ["ST-101", "Dissolved Oxygen", "Optode-4835", "30", "0.05 mg/L"],
        ["ST-102", "Turbidity", "OBS-501", "14", "1.20 NTU"],
        ["ST-103", "Salinity", "CTD-SBE37", "45", "0.02 PSU"],
        ["ST-104", "pH Value", "ProDSS-pH", "14", "0.04 pH"],
        ["ST-105", "Current Speed", "ADCP-600", "90", "0.50 cm/s"],
        ["ST-106", "Wave Height", "Waverider-D4", "60", "0.03 m"],
    ]
    closing = "Stations exceeding drift limits require immediate bench recalibration."

    canvas = _PdfCanvas(font_path)
    canvas.add_heading(1, headings[0][1])
    canvas.add_heading(2, headings[1][1])
    canvas.add_paragraph(intro)
    canvas.draw_table_rows(
        headers,
        rows,
        col_widths=[80.0, 118.0, 108.0, 88.0, 93.0],
        bordered=False,
        subtle_rules=False,
        right_align_cols={3},
    )
    canvas.add_paragraph(closing)
    canvas.save(out_dir / filename, set_toc=False)

    table_tokens = [*headers, *[cell for row in rows for cell in row]]
    ref_parts = [headings[0][1], headings[1][1], intro, *table_tokens, closing]
    return {
        "filename": filename,
        "category": "borderless_table",
        "reference_text": " ".join(ref_parts),
        "tables_html": [_table_to_html(headers, rows)],
        "headings": [list(item) for item in headings],
    }


def _build_05_multipage_split_table(out_dir: Path, font_path: Path) -> dict[str, Any]:
    filename = "05_multipage_split_table.pdf"
    headings = [
        (1, "Annual Hydrology Monitoring Log"),
        (2, "5.1 Station Measurement Series"),
    ]
    intro = (
        "The monthly discharge and suspended sediment series below spans two pages "
        "with a repeated column header on page two."
    )
    headers = ["Month", "Flow (m3/s)", "Sediment (mg/L)", "Temp (C)", "Status"]
    rows = [
        ["2026-01", "118.4", "12.1", "5.2", "Normal"],
        ["2026-02", "124.9", "13.8", "6.0", "Normal"],
        ["2026-03", "156.2", "18.4", "9.1", "Normal"],
        ["2026-04", "189.0", "22.7", "13.4", "Normal"],
        ["2026-05", "210.5", "24.9", "17.8", "Normal"],
        ["2026-06", "285.3", "39.2", "21.5", "Advisory"],
        ["2026-07", "412.6", "68.5", "24.9", "FloodWatch"],
        ["2026-08", "398.1", "61.0", "25.7", "FloodWatch"],
        ["2026-09", "244.8", "31.4", "21.3", "Normal"],
        ["2026-10", "167.3", "19.2", "15.6", "Normal"],
        ["2026-11", "139.0", "14.5", "10.4", "Normal"],
        ["2026-12", "121.7", "11.9", "6.3", "Normal"],
    ]
    closing = "Annual mean discharge was 214.0 m3/s with peak sediment load recorded in July."

    canvas = _PdfCanvas(font_path)
    canvas.add_heading(1, headings[0][1])
    canvas.add_heading(2, headings[1][1])
    canvas.add_paragraph(intro)
    # Advance close to bottom margin so the 12-row table splits cleanly after row 6.
    canvas.y = PAGE_HEIGHT - MARGIN_BOTTOM - (7 * 22.0 + 4.0)
    canvas.draw_table_rows(
        headers,
        rows,
        col_widths=[95.0, 95.0, 110.0, 90.0, 97.0],
        bordered=True,
        right_align_cols={1, 2, 3},
        repeat_header_on_split=True,
    )
    canvas.add_paragraph(closing)
    canvas.save(out_dir / filename, set_toc=False)

    table_tokens = [*headers, *[cell for row in rows for cell in row]]
    ref_parts = [headings[0][1], headings[1][1], intro, *table_tokens, closing]
    return {
        "filename": filename,
        "category": "multipage_split_table",
        "reference_text": " ".join(ref_parts),
        "tables_html": [_table_to_html(headers, rows)],
        "headings": [list(item) for item in headings],
    }


def _build_06_mixed_report(out_dir: Path, font_path: Path) -> dict[str, Any]:
    filename = "06_mixed_report.pdf"
    headings = [
        (1, "Environmental Baseline Assessment"),
        (2, "6.1 Marine Water Quality"),
        (2, "6.2 Acoustic Noise Monitoring"),
        (3, "6.2.1 Mitigation Summary"),
    ]
    p1 = (
        "Baseline coastal surveys were conducted prior to dredging operations along the southern "
        "berth corridor. Measurements cover water chemistry and daytime construction noise."
    )
    t1_headers = ["Zone", "BOD (mg/L)", "COD (mg/L)", "SS (mg/L)", "TN (mg/L)"]
    t1_rows = [
        ["North-A", "1.4", "1.9", "6.8", "0.28"],
        ["Center-B", "1.7", "2.1", "8.4", "0.34"],
        ["South-C", "1.2", "1.6", "5.5", "0.24"],
    ]
    p2 = (
        "Suspended solids stayed below the 15.0 mg/L threshold across all three sampling zones, "
        "confirming stable pre-construction dispersion conditions."
    )
    t2_headers = ["Receptor", "Baseline dB(A)", "Predicted dB(A)", "Limit dB(A)", "Margin"]
    t2_rows = [
        ["Village-1", "52.4", "58.1", "65.0", "6.9"],
        ["School-2", "49.8", "55.6", "60.0", "4.4"],
        ["Harbor-3", "57.2", "61.9", "70.0", "8.1"],
    ]
    p3 = (
        "Installing 3.0 m temporary acoustic barriers and restricting pile driving to 08:00-17:00 "
        "maintains at least 4.4 dB(A) compliance margin at sensitive receptors."
    )

    canvas = _PdfCanvas(font_path)
    canvas.add_heading(1, headings[0][1])
    canvas.add_paragraph(p1)
    canvas.add_heading(2, headings[1][1])
    canvas.draw_table_rows(
        t1_headers,
        t1_rows,
        col_widths=[100.0, 95.0, 95.0, 95.0, 102.0],
        bordered=True,
        right_align_cols={1, 2, 3, 4},
    )
    canvas.add_paragraph(p2)
    canvas.add_heading(2, headings[2][1])
    canvas.draw_table_rows(
        t2_headers,
        t2_rows,
        col_widths=[100.0, 102.0, 105.0, 95.0, 85.0],
        bordered=True,
        right_align_cols={1, 2, 3, 4},
    )
    canvas.add_heading(3, headings[3][1])
    canvas.add_paragraph(p3)
    canvas.save(out_dir / filename, set_toc=False)

    t1_tokens = [*t1_headers, *[cell for row in t1_rows for cell in row]]
    t2_tokens = [*t2_headers, *[cell for row in t2_rows for cell in row]]
    ref_parts = [
        headings[0][1],
        p1,
        headings[1][1],
        *t1_tokens,
        p2,
        headings[2][1],
        *t2_tokens,
        headings[3][1],
        p3,
    ]
    return {
        "filename": filename,
        "category": "mixed_report",
        "reference_text": " ".join(ref_parts),
        "tables_html": [_table_to_html(t1_headers, t1_rows), _table_to_html(t2_headers, t2_rows)],
        "headings": [list(item) for item in headings],
    }


def build_all(output_dir: Path = DEFAULT_OUTPUT_DIR) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    font_path = resolve_unicode_font()
    builders = [
        _build_01_nested_technical_spec,
        _build_02_bilingual_report,
        _build_03_bordered_table,
        _build_04_borderless_table,
        _build_05_multipage_split_table,
        _build_06_mixed_report,
    ]
    documents = [builder(output_dir, font_path) for builder in builders]
    spec = {
        "suite": "Parse-Everything External Ground-Truth PDF Suite (v1)",
        "font_used": font_path.name,
        "documents": documents,
    }
    spec_path = output_dir / "gt_spec.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    return spec


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args()
    spec = build_all(args.output_dir)
    total_bytes = sum((args.output_dir / doc["filename"]).stat().st_size for doc in spec["documents"])
    print(f"Generated {len(spec['documents'])} GT PDFs in {args.output_dir} ({total_bytes / 1024:.1f} KB total)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
