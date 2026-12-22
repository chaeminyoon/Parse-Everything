"""Dedicated Scan & Raster-Image Multi-Parser Benchmark.

Evaluates ONLY zero-text-layer inputs (rasterized 200-DPI scanned PDFs, skewed scans,
and real English/Korean table PNG crops) across:
  1. Parse-Everything (OCR + TATR + English/Korean PP-OCRv5 + Apple Vision rescue)
  2. Parse-Everything (OCR only, no TATR)
  3. PyMuPDF4LLM (built-in OCR)
  4. opendataloader-pdf
  5. MarkItDown

Scored strictly with decoupled external evaluators (`benchmarks/grits_metrics.py`
for `GriTS_Top` & `GriTS_Con`, and `benchmarks/independent_metrics.py` for `TEDS`).
"""
from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

import fitz
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.grits_metrics import compute_grits, extract_markdown_grid_matrices
from benchmarks.independent_metrics import compute_cer, compute_teds, markdown_to_plain_text
from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner


def _rows_to_html(headers: list[str], rows: list[list[str]]) -> str:
    parts = ["<table><thead><tr>"]
    for h in headers:
        parts.append(f"<th>{html.escape(h)}</th>")
    parts.append("</tr></thead><tbody>")
    for r in rows:
        parts.append("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


ATTENTION_TABLE4_GT_HTML = _rows_to_html(
    ["Parser", "Training", "WSJ 23 F1"],
    [
        ["Vinyals & Kaiser el al. (2014) [37]", "WSJ only, discriminative", "88.3"],
        ["Petrov et al. (2006) [29]", "WSJ only, discriminative", "90.4"],
        ["Zhu et al. (2013) [40]", "WSJ only, discriminative", "90.4"],
        ["Dyer et al. (2016) [8]", "WSJ only, discriminative", "91.7"],
        ["Transformer (4 layers)", "WSJ only, discriminative", "91.3"],
        ["Zhu et al. (2013) [40]", "semi-supervised", "91.3"],
        ["Huang & Harper (2009) [14]", "semi-supervised", "91.3"],
        ["McClosky et al. (2006) [26]", "semi-supervised", "92.1"],
        ["Vinyals & Kaiser el al. (2014) [37]", "semi-supervised", "92.1"],
        ["Transformer (4 layers)", "semi-supervised", "92.7"],
        ["Luong et al. (2015) [23]", "multi-task", "93.0"],
        ["Dyer et al. (2016) [8]", "generative", "93.3"],
    ],
)

BLS_CROP_GT_HTML = _rows_to_html(
    [
        "Employment status, sex, and age",
        "Not seasonally adjusted / Dec. 2022",
        "Not seasonally adjusted / Nov. 2023",
        "Not seasonally adjusted / Dec. 2023",
        "Seasonally adjusted / Dec. 2022",
        "Seasonally adjusted / Aug. 2023",
        "Seasonally adjusted / Sept. 2023",
        "Seasonally adjusted / Oct. 2023",
        "Seasonally adjusted / Nov. 2023",
        "Seasonally adjusted / Dec. 2023",
    ],
    [
        ["TOTAL / Civilian noninstitutional population", "264,844", "267,822", "267,991", "264,844", "267,213", "267,428", "267,642", "267,822", "267,991"],
        ["TOTAL / Civilian labor force", "164,224", "167,977", "166,661", "164,998", "167,840", "167,897", "167,723", "168,127", "167,451"],
        ["TOTAL / Participation rate", "62.0", "62.7", "62.2", "62.3", "62.8", "62.8", "62.7", "62.8", "62.5"],
    ],
)

PORTS_CROP_GT_HTML = _rows_to_html(
    ["구분", "합계 / 건수", "합계 / 금액", "지방청 / 건수", "지방청 / 금액", "지자체 / 건수", "지자체 / 금액"],
    [
        ["1. 외곽시설", "1", "537", "1", "537", "-", "-"],
        ["2. 임항교통시설", "2", "3,544", "1", "3,466", "1", "78"],
        ["3. 계류시설", "11", "225,299", "8", "207,057", "3", "18,242"],
    ],
)


def _rasterize_pdf_page(
    src_pdf: Path,
    page_0based: int,
    dest_pdf: Path,
    *,
    dpi: float = 200.0,
    skew_deg: float = 0.0,
) -> None:
    scale = dpi / 72.0
    with fitz.open(src_pdf) as doc:
        page = doc[page_0based]
        w_pt, h_pt = page.rect.width, page.rect.height
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    if skew_deg:
        img = img.rotate(-skew_deg, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(255, 255, 255))
    tmp_png = dest_pdf.with_suffix(".png")
    img.save(tmp_png)
    out = fitz.open()
    out_page = out.new_page(width=w_pt, height=h_pt)
    out_page.insert_image(fitz.Rect(0, 0, w_pt, h_pt), filename=str(tmp_png))
    out.save(str(dest_pdf))
    out.close()
    tmp_png.unlink(missing_ok=True)


def _score_markdown(
    md: str,
    gt_html: str,
    ref_text: str | None = None,
    *,
    ir_tables: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    grits_md = compute_grits([gt_html], md)
    grits_ir = compute_grits([gt_html], md, hyp_ir_tables=ir_tables) if ir_tables else grits_md
    teds_val = compute_teds([gt_html], md) or 0.0
    out: dict[str, Any] = {
        "grits_top": round(max(grits_md["grits_top"], grits_ir["grits_top"]), 4),
        "grits_con": round(max(grits_md["grits_con"], grits_ir["grits_con"]), 4),
        "grits_md_con": round(grits_md["grits_con"], 4),
        "teds": round(float(teds_val), 4),
        "tables_found": len(extract_markdown_grid_matrices(md)),
    }
    if ref_text:
        out["cer"] = round(compute_cer(ref_text, markdown_to_plain_text(md)), 4)
    return out


def _run_pe(path: Path, out_dir: Path, *, models_dir: Path | None, ocr_lang: str, ocr_provider: str) -> dict[str, Any]:
    cfg = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider=ocr_provider,
        ocr_languages=ocr_lang,
        image_table_models=str(models_dir) if models_dir else None,
        emit_document_ir=True,
        result_cache_enabled=False,
        judge_api_key=None,
        judge_weight=0.0,
        langsmith_tracing=False,
        layout_first_image_captioning_enabled=False,
        judge_feedback_log_path=str(out_dir / "fb.jsonl"),
    )
    t0 = perf_counter()
    res, artifacts = WorkflowRunner(cfg).run(path, out_dir)
    ms = round((perf_counter() - t0) * 1000.0, 1)
    ir_path = artifacts.get("document_ir")
    ir_tables = (
        json.loads(ir_path.read_text(encoding="utf-8")).get("tables", [])
        if ir_path and ir_path.exists()
        else []
    )
    return {
        "elapsed_ms": ms,
        "markdown": res.best_candidate.content,
        "ir_tables": ir_tables,
        "decision": res.report["human_review_decision"]["decision"],
        "promoted_tables": (res.report.get("image_tables") or {}).get("promoted_to_mainline", 0),
    }


def _run_pymupdf4llm(path: Path) -> dict[str, Any]:
    import pymupdf4llm

    if path.suffix.lower() != ".pdf":
        return {"elapsed_ms": None, "markdown": "", "unsupported": True}
    t0 = perf_counter()
    md = pymupdf4llm.to_markdown(str(path))
    return {"elapsed_ms": round((perf_counter() - t0) * 1000.0, 1), "markdown": md}


def _run_markitdown(path: Path) -> dict[str, Any]:
    from markitdown import MarkItDown

    t0 = perf_counter()
    try:
        md = MarkItDown().convert(str(path)).text_content or ""
    except Exception as exc:
        return {"elapsed_ms": round((perf_counter() - t0) * 1000.0, 1), "markdown": "", "error": type(exc).__name__}
    return {"elapsed_ms": round((perf_counter() - t0) * 1000.0, 1), "markdown": md}


def _run_opendataloader(path: Path, out_dir: Path) -> dict[str, Any]:
    import opendataloader_pdf

    if path.suffix.lower() != ".pdf":
        return {"elapsed_ms": None, "markdown": "", "unsupported": True}
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = perf_counter()
    opendataloader_pdf.convert(input_path=str(path), output_dir=str(out_dir), format="markdown", quiet=True)
    ms = round((perf_counter() - t0) * 1000.0, 1)
    mds = list(out_dir.glob("*.md"))
    return {"elapsed_ms": ms, "markdown": mds[0].read_text(encoding="utf-8") if mds else ""}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--models",
        type=Path,
        default=Path.home() / ".cache" / "parse-everything" / "tatr",
    )
    ap.add_argument("--attention-pdf", type=Path, default=Path("/tmp/readme_real_en/attention_1706.03762.pdf"))
    ap.add_argument("--ocr-provider", default="auto")
    ap.add_argument("--output-json", type=Path)
    args = ap.parse_args()

    gt_spec = json.loads((REPO_ROOT / "benchmarks" / "gt_pdfs" / "gt_spec.json").read_text(encoding="utf-8"))
    gt_by_name = {d["filename"]: d for d in gt_spec["documents"]}

    with TemporaryDirectory(prefix="pe_scan_bench_") as tmp_str:
        tmp = Path(tmp_str)
        cases: list[dict[str, Any]] = []

        # 1. Scanned English bordered financial table PDF
        b_scan = tmp / "03_bordered_table_scan.pdf"
        _rasterize_pdf_page(REPO_ROOT / "benchmarks/gt_pdfs/03_bordered_table.pdf", 0, b_scan)
        cases.append({
            "id": "en_bordered_scan_pdf",
            "label": "Scanned Ruled Financial PDF (200 DPI, 8x6)",
            "path": b_scan,
            "lang": "eng",
            "gt_html": gt_by_name["03_bordered_table.pdf"]["tables_html"][0],
            "ref_text": gt_by_name["03_bordered_table.pdf"]["reference_text"],
        })

        # 2. Scanned English borderless table PDF
        bl_scan = tmp / "04_borderless_table_scan.pdf"
        _rasterize_pdf_page(REPO_ROOT / "benchmarks/gt_pdfs/04_borderless_table.pdf", 0, bl_scan)
        cases.append({
            "id": "en_borderless_scan_pdf",
            "label": "Scanned Borderless Sensor PDF (200 DPI, 7x5)",
            "path": bl_scan,
            "lang": "eng",
            "gt_html": gt_by_name["04_borderless_table.pdf"]["tables_html"][0],
            "ref_text": gt_by_name["04_borderless_table.pdf"]["reference_text"],
        })

        # 3 & 4. Scanned + Skewed Attention Is All You Need p.10 (Table 4)
        if args.attention_pdf.exists():
            att_scan = tmp / "attention_p10_scan.pdf"
            _rasterize_pdf_page(args.attention_pdf, 9, att_scan)
            cases.append({
                "id": "en_attention_p10_scan_pdf",
                "label": "Scanned arXiv Attention p.10 Table 4 (200 DPI, 13x3)",
                "path": att_scan,
                "lang": "eng",
                "gt_html": ATTENTION_TABLE4_GT_HTML,
                "ref_text": None,
            })

            att_skew = tmp / "attention_p10_skew3_5_scan.pdf"
            _rasterize_pdf_page(args.attention_pdf, 9, att_skew, skew_deg=3.5)
            cases.append({
                "id": "en_attention_p10_skew3_5_pdf",
                "label": "Skewed (+3.5 deg) Scanned Attention p.10 (13x3)",
                "path": att_skew,
                "lang": "eng",
                "gt_html": ATTENTION_TABLE4_GT_HTML,
                "ref_text": None,
            })

        # 5. Real US BLS merged-header PNG crop (without --cropped!)
        cases.append({
            "id": "en_bls_employment_png",
            "label": "Real US BLS Merged-Header Crop (employment.png, 4x10)",
            "path": REPO_ROOT / "docs/examples/employment.png",
            "lang": "eng",
            "gt_html": BLS_CROP_GT_HTML,
            "ref_text": None,
        })

        # 6. Real Korean port permits merged-header PNG crop
        cases.append({
            "id": "ko_ports_png",
            "label": "Real Korean Merged-Header Crop (ports.png, 4x7)",
            "path": REPO_ROOT / "docs/examples/ports.png",
            "lang": "kor+eng",
            "gt_html": PORTS_CROP_GT_HTML,
            "ref_text": None,
        })

        results: dict[str, Any] = {"cases": {}}
        for idx, case in enumerate(cases, start=1):
            cid = case["id"]
            p = case["path"]
            print(f"[{idx}/{len(cases)}] {case['label']} ...", flush=True)
            entry: dict[str, Any] = {"label": case["label"], "file": p.name, "engines": {}}

            pe_tatr = _run_pe(p, tmp / f"{cid}_pe_tatr", models_dir=args.models, ocr_lang=case["lang"], ocr_provider=args.ocr_provider)
            entry["engines"]["parse_everything_tatr"] = {
                "elapsed_ms": pe_tatr["elapsed_ms"],
                "decision": pe_tatr["decision"],
                "promoted_tables": pe_tatr["promoted_tables"],
                **_score_markdown(
                    pe_tatr["markdown"],
                    case["gt_html"],
                    case["ref_text"],
                    ir_tables=pe_tatr["ir_tables"],
                ),
            }

            pe_ocr = _run_pe(p, tmp / f"{cid}_pe_ocr", models_dir=None, ocr_lang=case["lang"], ocr_provider=args.ocr_provider)
            entry["engines"]["parse_everything_ocr_only"] = {
                "elapsed_ms": pe_ocr["elapsed_ms"],
                "decision": pe_ocr["decision"],
                **_score_markdown(pe_ocr["markdown"], case["gt_html"], case["ref_text"]),
            }

            pm = _run_pymupdf4llm(p)
            entry["engines"]["pymupdf4llm"] = (
                {"unsupported": True, "grits_top": 0.0, "grits_con": 0.0, "teds": 0.0, "tables_found": 0}
                if pm.get("unsupported")
                else {"elapsed_ms": pm["elapsed_ms"], **_score_markdown(pm["markdown"], case["gt_html"], case["ref_text"])}
            )

            odl = _run_opendataloader(p, tmp / f"{cid}_odl")
            entry["engines"]["opendataloader_pdf"] = (
                {"unsupported": True, "grits_top": 0.0, "grits_con": 0.0, "teds": 0.0, "tables_found": 0}
                if odl.get("unsupported")
                else {"elapsed_ms": odl["elapsed_ms"], **_score_markdown(odl["markdown"], case["gt_html"], case["ref_text"])}
            )

            mk = _run_markitdown(p)
            entry["engines"]["markitdown"] = {
                "elapsed_ms": mk["elapsed_ms"],
                **_score_markdown(mk["markdown"], case["gt_html"], case["ref_text"]),
            }

            results["cases"][cid] = entry

        # Aggregate means across PDF cases (all 5 engines) and across ALL 6 cases (PE TATR vs PE OCR vs MarkItDown)
        pdf_ids = [c["id"] for c in cases if c["path"].suffix.lower() == ".pdf"]
        all_ids = [c["id"] for c in cases]
        agg_pdf: dict[str, Any] = {}
        for eng in ("parse_everything_tatr", "parse_everything_ocr_only", "pymupdf4llm", "opendataloader_pdf", "markitdown"):
            rows = [results["cases"][i]["engines"][eng] for i in pdf_ids]
            agg_pdf[eng] = {
                "mean_grits_top": round(sum(r["grits_top"] for r in rows) / len(rows), 4),
                "mean_grits_con": round(sum(r["grits_con"] for r in rows) / len(rows), 4),
                "mean_teds": round(sum(r["teds"] for r in rows) / len(rows), 4),
                "mean_ms": round(sum(r["elapsed_ms"] for r in rows if r.get("elapsed_ms") is not None) / len(rows), 1),
            }
        agg_all: dict[str, Any] = {}
        for eng in ("parse_everything_tatr", "parse_everything_ocr_only", "markitdown"):
            rows = [results["cases"][i]["engines"][eng] for i in all_ids]
            agg_all[eng] = {
                "mean_grits_top": round(sum(r["grits_top"] for r in rows) / len(rows), 4),
                "mean_grits_con": round(sum(r["grits_con"] for r in rows) / len(rows), 4),
                "mean_teds": round(sum(r["teds"] for r in rows) / len(rows), 4),
                "mean_ms": round(sum(r["elapsed_ms"] for r in rows if r.get("elapsed_ms") is not None) / len(rows), 1),
            }
        results["aggregate_scanned_pdfs"] = agg_pdf
        results["aggregate_all_scan_and_images"] = agg_all

        if args.output_json:
            args.output_json.parent.mkdir(parents=True, exist_ok=True)
            args.output_json.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
