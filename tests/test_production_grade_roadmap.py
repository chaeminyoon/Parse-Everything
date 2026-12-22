"""End-to-end tests for Phases 1-4 of the Production-Grade Parsing Roadmap:

- Phase 1: Independent GriTS (GriTS_Top, GriTS_Con), 2D KV F1, and STP-FAR calibration
- Phase 2: Scan preprocessing (projection deskew, red official stamp suppression, Hangul spacing)
           & symmetric Korean/English cell vision (borderless Korean cell_ocr + deskew unrotate)
- Phase 3: System-One JevDecisionAdapter (calibrated-local, minicpm-ocr-jev, typesafe-jev,
           hard-invariant safety lock, Stage 2 targeted crop VLM escalation) & Box-Form KV extraction
- Phase 4: Native lossless .hwpx (OWPML) & .hwp (OLE2 v5) 2D TableIR parsers + .docx/.xlsx 2D merges
"""
from __future__ import annotations

import json
from pathlib import Path
import struct
import zipfile
import zlib

import fitz
import pytest

from benchmarks.grits_metrics import (
    compute_2d_kv_f1,
    compute_grits,
    compute_stp_calibration,
)
from parsing_agent import cell_ocr, image_tables
from parsing_agent.config import WorkflowConfig
from parsing_agent.jev_router import JevDecisionAdapter, apply_jev_rescue_to_hitl
from parsing_agent.models import (
    DocumentSource,
    EvaluationMetrics,
    ParseCandidate,
)
from parsing_agent.verification import HumanReviewDecision
from parsing_agent.panel_layout import normalize_box_form_rows
from parsing_agent.pdf_context import clear_pdf_context_cache
from parsing_agent.vision_preprocess import (
    deskew_image,
    normalize_spaced_hangul_label,
    suppress_red_stamps,
    unrotate_bbox,
)
from parsing_agent.workflow import WorkflowRunner


def _base_cfg(tmp_path: Path, **overrides) -> WorkflowConfig:
    return WorkflowConfig(
        judge_api_key=None,
        judge_weight=0.0,
        langsmith_tracing=False,
        ocr_enabled=False,
        result_cache_enabled=False,
        judge_feedback_log_path=str(tmp_path / "jf.jsonl"),
        **overrides,
    )


def test_phase1_grits_2d_kv_and_stp_calibration() -> None:
    ref_html = [
        "<table>"
        '<tr><th rowspan="2" colspan="2">구분</th><th colspan="2">2024년 실적</th></tr>'
        "<tr><th>물량</th><th>금액</th></tr>"
        '<tr><td rowspan="2">수역시설</td><td>준설공</td><td>120</td><td>4,500</td></tr>'
        "<tr><td>매립공</td><td>85</td><td>3,200</td></tr>"
        "</table>"
    ]
    exact_cells_2d = [
        {"row": 0, "col": 0, "rowspan": 2, "colspan": 2, "text": "구분"},
        {"row": 0, "col": 2, "rowspan": 1, "colspan": 2, "text": "2024년 실적"},
        {"row": 1, "col": 2, "rowspan": 1, "colspan": 1, "text": "물량"},
        {"row": 1, "col": 3, "rowspan": 1, "colspan": 1, "text": "금액"},
        {"row": 2, "col": 0, "rowspan": 2, "colspan": 1, "text": "수역시설"},
        {"row": 2, "col": 1, "rowspan": 1, "colspan": 1, "text": "준설공"},
        {"row": 2, "col": 2, "rowspan": 1, "colspan": 1, "text": "120"},
        {"row": 2, "col": 3, "rowspan": 1, "colspan": 1, "text": "4,500"},
        {"row": 3, "col": 1, "rowspan": 1, "colspan": 1, "text": "매립공"},
        {"row": 3, "col": 2, "rowspan": 1, "colspan": 1, "text": "85"},
        {"row": 3, "col": 3, "rowspan": 1, "colspan": 1, "text": "3,200"},
    ]
    perfect = compute_grits(ref_html, "", hyp_ir_tables=[{"cells_2d": exact_cells_2d}])
    assert perfect["grits_top"] == 1.0
    assert perfect["grits_con"] == 1.0

    # Flattened 1D pipe table loses multi-row span topology (< 1.0)
    flat_md = (
        "| 구분 | | 2024년 실적 / 물량 | 2024년 실적 / 금액 |\n"
        "| --- | --- | --- | --- |\n"
        "| 수역시설 | 준설공 | 120 | 4,500 |\n"
        "| 수역시설 | 매립공 | 85 | 3,200 |\n"
    )
    flat_scores = compute_grits(ref_html, flat_md)
    assert flat_scores["grits_top"] < 0.90

    kv = compute_2d_kv_f1(
        [("수역시설 / 준설공", "2024년 실적 / 금액", "4,500")],
        [{"row_label": "수역시설 / 준설공", "header": "2024년 실적 / 금액", "value": "4,500"}],
    )
    assert kv["f1"] == 1.0

    cal = compute_stp_calibration(
        [
            {"decision": "auto_accept", "confidence": 0.95, "true_quality": 0.98, "invariant_ok": True},
            {"decision": "auto_accept", "confidence": 0.91, "true_quality": 0.94, "invariant_ok": True},
            {"decision": "human_review", "confidence": 0.89, "true_quality": 0.93, "invariant_ok": True},
            {"decision": "human_review", "confidence": 0.62, "true_quality": 0.50, "invariant_ok": False},
        ],
        max_target_far=0.01,
    )
    assert cal["false_accept_rate"] == 0.0
    assert cal["calibrated_stp_rate"] == 0.75


def test_phase2_red_stamp_suppression_deskew_and_korean_borderless_cell_ocr(tmp_path: Path, monkeypatch) -> None:
    Image = pytest.importorskip("PIL.Image")
    ImageDraw = pytest.importorskip("PIL.ImageDraw")

    # 1. Spaced Hangul normalization
    assert normalize_spaced_hangul_label("공 유 수 면") == "공유수면"
    assert normalize_spaced_hangul_label("사 업 규 모 (백 만 원)") == "사업규모 (백만원)"
    assert normalize_spaced_hangul_label("부산 북항 1단계") == "부산 북항 1단계"

    # 2. Red official stamp overlapping dark ink strokes
    im = Image.new("RGB", (160, 80), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle((30, 25, 130, 55), fill=(25, 25, 25))  # black ink bar
    draw.ellipse((60, 10, 120, 70), outline=(220, 35, 35), width=6)  # red official stamp ring
    # Overlap pixel where dark ink meets red stamp stays dark
    im.putpixel((63, 40), (40, 20, 20))
    cleaned, masked_cnt = suppress_red_stamps(im)
    assert masked_cnt > 100
    assert cleaned.getpixel((90, 12)) == (255, 255, 255)  # pure red stamp rim -> white
    assert cleaned.getpixel((63, 40))[0] < 90  # dark ink overlap preserved!

    # 3. Projection deskew + inverse bbox mapping
    straight = Image.new("RGB", (360, 260), (255, 255, 255))
    d2 = ImageDraw.Draw(straight)
    for y in range(45, 220, 26):
        d2.rectangle((40, y, 320, y + 6), fill=(20, 20, 20))
    # Tilt CW by 6 degrees (rotate(-6)) -> deskew should rotate CCW by ~+6 degrees
    tilted = straight.rotate(-6.0, resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
    deskewed, est_angle = deskew_image(tilted)
    assert 4.2 <= est_angle <= 7.8
    restored_box = unrotate_bbox([40, 45, 320, 210], est_angle, tilted.size)
    assert len(restored_box) == 4 and restored_box[2] > restored_box[0]

    # 4. Korean borderless/partial-rule image table invokes cell_ocr.enrich (no longer blocked by all(rules.values()))
    img_path = tmp_path / "kor_borderless.png"
    straight.save(img_path)
    kor_dir = tmp_path / "languages/korean"
    kor_dir.mkdir(parents=True)
    (kor_dir / "rec.onnx").touch()

    enrich_called = []

    def fake_predict(im_obj, root, stage):
        if stage == "detector":
            return [("table", 0.96, [20, 20, 340, 240])]
        return [
            ("table row", 0.99, [0, 0, 320, 110]),
            ("table row", 0.99, [0, 110, 320, 220]),
            ("table column", 0.99, [0, 0, 160, 220]),
            ("table column", 0.99, [160, 0, 320, 220]),
        ]

    monkeypatch.setattr(image_tables, "_predict", fake_predict)
    monkeypatch.setattr(
        image_tables,
        "refine",
        lambda crop, preds: (preds, {"rows": False, "columns": False}),
    )
    monkeypatch.setattr(image_tables, "_ocr", lambda *a: [(40, 40, "구 분"), (200, 150, "1,250")])

    def fake_kor_enrich(tbl, crop, folder):
        enrich_called.append(folder)
        tbl["cells"][0]["text"] = "구분"

    monkeypatch.setattr(cell_ocr, "enrich", fake_kor_enrich)
    rep = image_tables.analyze(img_path, tmp_path, ocr_lang="kor+eng")
    assert len(enrich_called) == 1
    assert rep["tables"][0]["text_source"] == "tesseract+ppocr"
    assert rep["tables"][0]["cells"][0]["text"] == "구분"


def test_phase3_jev_decision_cascade_safety_lock_and_box_form(tmp_path: Path) -> None:
    # 1. Box-Form alternating Key-Value normalization prevents data row 0 from becoming headers
    raw_form = [
        ["신청인 성명", "홍길동", "점용허가 면적(㎡)", "1,250.5"],
        ["사업장 소재지", "부산광역시 중구", "연간 점용료(원)", "4,820,000"],
    ]
    norm_form = normalize_box_form_rows(raw_form)
    assert norm_form is not None
    assert norm_form[0] == ["항목 1", "내용 1", "항목 2", "내용 2"]
    assert norm_form[1] == raw_form[0]

    # 2. Jev Stage 1 rescues soft-flagged valid documents across local, minicpm-ocr-jev, and typesafe-jev
    src = DocumentSource(
        path=tmp_path / "doc.pdf",
        media_type="application/pdf",
        size_bytes=500,
        run_id="jev-test",
        extracted_text="Valid report 100 200",
        page_count=2,
    )
    cand = ParseCandidate(
        parser_name="fast-pdf",
        content="| A | B |\n| --- | --- |\n| 100 | 200 |",
        format_name="md",
        metadata={
            "ir_elements": [
                {
                    "kind": "table",
                    "table_id": "p1-t1",
                    "page": 1,
                    "pages": [1],
                    "bbox": [40.0, 80.0, 500.0, 220.0],
                    "row_count": 2,
                    "col_count": 2,
                    "text": "| A | B |\n| --- | --- |\n| 100 | 200 |",
                }
            ]
        },
    )
    metrics = EvaluationMetrics(
        text_coverage=0.98,
        normalized_similarity=0.72,
        structure_retention=0.74,
        table_preservation=0.96,
        empty_block_penalty=0.0,
        repetition_penalty=0.0,
        total_score=0.84,
        table_cell_similarity=0.98,
    )
    soft_hitl = HumanReviewDecision(
        decision="human_review",
        auto_processable=False,
        confidence=0.79,
        review_priority="low",
        review_reasons=["reading_order_error", "quality_gate_failed"],
        numeric_retention=1.0,
        header_numeric_binding=1.0,
        reading_order_consistency=0.78,
        table_column_consistency=1.0,
    )

    local_jev = JevDecisionAdapter(_base_cfg(tmp_path, jev_provider="calibrated-local"))
    v_local = local_jev.evaluate(src, cand, metrics, soft_hitl)
    assert v_local.action == "auto_accept" and v_local.rescued is True
    promoted = apply_jev_rescue_to_hitl(soft_hitl, v_local)
    assert promoted.auto_processable is True and promoted.decision == "auto_accept"

    # TypeSafe Jev /decide typed-question protocol
    captured_payloads = []

    def fake_typesafe_transport(url, payload, api_key, timeout):
        captured_payloads.append((url, payload))
        return {"answers": {"parse_valid": {"value": 0.95, "confidence": 0.98}}}

    ts_cfg = _base_cfg(
        tmp_path,
        jev_provider="typesafe-jev",
        jev_base_url="https://api.jev.example/v1/decide",
    )
    v_ts = JevDecisionAdapter(ts_cfg, transport=fake_typesafe_transport).evaluate(
        src, cand, metrics, soft_hitl
    )
    assert "questions" in captured_payloads[0][1]
    assert v_ts.action == "auto_accept" and v_ts.score >= 0.90

    # 3. HARD SAFETY LOCK: Jev NEVER overrides arithmetic invariant violations even if remote returns 0.99!
    hard_hitl = HumanReviewDecision(
        decision="human_review",
        auto_processable=False,
        confidence=0.75,
        review_priority="high",
        review_reasons=["table_arithmetic_invariant_violation"],
        numeric_retention=1.0,
        header_numeric_binding=1.0,
        reading_order_consistency=1.0,
        table_column_consistency=1.0,
    )
    v_blocked = JevDecisionAdapter(ts_cfg, transport=fake_typesafe_transport).evaluate(
        src, cand, metrics, hard_hitl
    )
    assert v_blocked.action != "auto_accept"
    assert "table_arithmetic_invariant_violation" in v_blocked.blocked_hard_reasons
    assert apply_jev_rescue_to_hitl(hard_hitl, v_blocked).auto_processable is False

    # 4. MiniCPM-OCR-Jev low crop score routes to Stage 2 repair_crop with exact table bbox
    pdf_path = tmp_path / "crop_jev.pdf"
    with fitz.open() as doc:
        pg = doc.new_page()
        pg.insert_text((50, 100), "Table crop test")
        doc.save(pdf_path)
    src_pdf = DocumentSource(pdf_path, "application/pdf", pdf_path.stat().st_size, "c1", page_count=1)
    mc_cfg = _base_cfg(
        tmp_path,
        jev_provider="minicpm-ocr-jev",
        jev_base_url="http://localhost:8001/v1",
    )
    v_mc = JevDecisionAdapter(
        mc_cfg,
        transport=lambda u, p, k, t: {"choices": [{"message": {"content": '{"score": 0.61}'}}]},
    ).evaluate(src_pdf, cand, metrics, soft_hitl)
    assert v_mc.action == "repair_crop"
    assert len(v_mc.repair_targets) == 1
    assert v_mc.repair_targets[0]["bbox"] == [40.0, 80.0, 500.0, 220.0]


def _build_synthetic_hwpx(dest: Path) -> None:
    """Create a realistic KS X 6101 OWPML .hwpx archive with outline heading + 2D merged table."""
    section_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"
        xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">
  <hp:p><hp:run><hp:t>1. 항만 정비사업 연차별 투자계획</hp:t></hp:run></hp:p>
  <hp:p><hp:run><hp:t>본 사업의 공종별 물량 및 소요 예산은 아래 표와 같다.</hp:t></hp:run></hp:p>
  <hp:p>
    <hp:run>
      <hp:tbl rowCnt="4" colCnt="4">
        <hp:tr>
          <hp:tc>
            <hp:subList><hp:p><hp:run><hp:t>구분</hp:t></hp:run></hp:p></hp:subList>
            <hp:cellAddr colAddr="0" rowAddr="0"/>
            <hp:cellSpan colSpan="2" rowSpan="2"/>
          </hp:tc>
          <hp:tc>
            <hp:subList><hp:p><hp:run><hp:t>2025년 계획</hp:t></hp:run></hp:p></hp:subList>
            <hp:cellAddr colAddr="2" rowAddr="0"/>
            <hp:cellSpan colSpan="2" rowSpan="1"/>
          </hp:tc>
        </hp:tr>
        <hp:tr>
          <hp:tc>
            <hp:subList><hp:p><hp:run><hp:t>물량</hp:t></hp:run></hp:p></hp:subList>
            <hp:cellAddr colAddr="2" rowAddr="1"/>
            <hp:cellSpan colSpan="1" rowSpan="1"/>
          </hp:tc>
          <hp:tc>
            <hp:subList><hp:p><hp:run><hp:t>금액</hp:t></hp:run></hp:p></hp:subList>
            <hp:cellAddr colAddr="3" rowAddr="1"/>
            <hp:cellSpan colSpan="1" rowSpan="1"/>
          </hp:tc>
        </hp:tr>
        <hp:tr>
          <hp:tc>
            <hp:subList><hp:p><hp:run><hp:t>수역시설</hp:t></hp:run></hp:p></hp:subList>
            <hp:cellAddr colAddr="0" rowAddr="2"/>
            <hp:cellSpan colSpan="1" rowSpan="2"/>
          </hp:tc>
          <hp:tc>
            <hp:subList><hp:p><hp:run><hp:t>준설공</hp:t></hp:run></hp:p></hp:subList>
            <hp:cellAddr colAddr="1" rowAddr="2"/>
            <hp:cellSpan colSpan="1" rowSpan="1"/>
          </hp:tc>
          <hp:tc>
            <hp:subList><hp:p><hp:run><hp:t>150</hp:t></hp:run></hp:p></hp:subList>
            <hp:cellAddr colAddr="2" rowAddr="2"/>
            <hp:cellSpan colSpan="1" rowSpan="1"/>
          </hp:tc>
          <hp:tc>
            <hp:subList><hp:p><hp:run><hp:t>5,800</hp:t></hp:run></hp:p></hp:subList>
            <hp:cellAddr colAddr="3" rowAddr="2"/>
            <hp:cellSpan colSpan="1" rowSpan="1"/>
          </hp:tc>
        </hp:tr>
        <hp:tr>
          <hp:tc>
            <hp:subList><hp:p><hp:run><hp:t>매립공</hp:t></hp:run></hp:p></hp:subList>
            <hp:cellAddr colAddr="1" rowAddr="3"/>
            <hp:cellSpan colSpan="1" rowSpan="1"/>
          </hp:tc>
          <hp:tc>
            <hp:subList><hp:p><hp:run><hp:t>95</hp:t></hp:run></hp:p></hp:subList>
            <hp:cellAddr colAddr="2" rowAddr="3"/>
            <hp:cellSpan colSpan="1" rowSpan="1"/>
          </hp:tc>
          <hp:tc>
            <hp:subList><hp:p><hp:run><hp:t>3,700</hp:t></hp:run></hp:p></hp:subList>
            <hp:cellAddr colAddr="3" rowAddr="3"/>
            <hp:cellSpan colSpan="1" rowSpan="1"/>
          </hp:tc>
        </hp:tr>
      </hp:tbl>
    </hp:run>
  </hp:p>
</hs:sec>"""
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/hwp+zip")
        zf.writestr("Contents/section0.xml", section_xml)


def _hwp5_rec(tag_id: int, level: int, payload: bytes) -> bytes:
    n = len(payload)
    if n < 0xFFF:
        hdr = (tag_id & 0x3FF) | ((level & 0x3FF) << 10) | (n << 20)
        return struct.pack("<I", hdr) + payload
    hdr = (tag_id & 0x3FF) | ((level & 0x3FF) << 10) | (0xFFF << 20)
    return struct.pack("<II", hdr, n) + payload


def _build_minimal_ole_hwp5(dest: Path) -> None:
    """Build a valid MS-CFB (OLE2) HWP 5.0 binary file with compressed BodyText/Section0."""
    file_header = bytearray(256)
    file_header[:17] = b"HWP Document File"
    struct.pack_into("<I", file_header, 32, 0x05000300)
    struct.pack_into("<I", file_header, 36, 0x01)  # bit 0 = compressed

    # Build Section0 tag records: 1 heading para + 1 2x2 table
    records = bytearray()
    records.extend(_hwp5_rec(66, 0, b"\x00" * 24))
    records.extend(_hwp5_rec(67, 0, "1. 공유수면 허가 개요".encode("utf-16le")))
    # Table paragraph + HWPTAG_TABLE (2x2) + 4 cells
    records.extend(_hwp5_rec(66, 0, b"\x00" * 24))
    tbl_payload = struct.pack("<IHH", 0, 2, 2) + b"\x00" * 12
    records.extend(_hwp5_rec(77, 1, tbl_payload))
    for (r, c, txt) in [(0, 0, "항목"), (0, 1, "면적"), (1, 0, "수역"), (1, 1, "850")]:
        lh = struct.pack("<HHHH", 1, 0, 0, 0) + struct.pack("<HHHH", c, r, 1, 1) + b"\x00" * 8
        records.extend(_hwp5_rec(72, 1, lh))
        records.extend(_hwp5_rec(66, 2, b"\x00" * 24))
        records.extend(_hwp5_rec(67, 2, txt.encode("utf-16le")))

    comp_obj = zlib.compressobj(level=6, wbits=-15)
    sec0_comp = comp_obj.compress(bytes(records)) + comp_obj.flush()

    # Force both streams >= 4096 bytes (padded safely) so standard 512B FAT sectors hold them cleanly without MiniFAT
    s_fh = bytes(file_header).ljust(4096, b"\x00")
    s_sec0 = sec0_comp.ljust(4096, b"\x00")  # trailing zeros after valid records stop cleanly

    # Layout:
    # Header (512B)
    # Sec 0: FAT (512B)
    # Sec 1: Directory (512B -> 4 entries * 128B)
    # Sec 2..9: FileHeader (8 sectors = 4096B)
    # Sec 10..17: Section0 (8 sectors = 4096B)
    en = 0xFFFFFFFE
    fr = 0xFFFFFFFF
    fat = [fr] * 128
    fat[0] = 0xFFFFFFFD  # FATSECT
    fat[1] = en          # Directory
    for s in range(2, 9):
        fat[s] = s + 1
    fat[9] = en
    for s in range(10, 17):
        fat[s] = s + 1
    fat[17] = en
    fat_bytes = struct.pack("<128I", *fat)

    def _dir_entry(name: str, obj_type: int, left: int, right: int, child: int, start: int, size: int) -> bytes:
        buf = bytearray(128)
        if name:
            enc = (name + "\x00").encode("utf-16le")
            buf[: len(enc)] = enc
            struct.pack_into("<H", buf, 64, len(enc))
        buf[66] = obj_type
        buf[67] = 1
        struct.pack_into("<iii", buf, 68, left, right, child)
        struct.pack_into("<I", buf, 116, start)
        struct.pack_into("<I", buf, 120, size)
        return bytes(buf)

    # Node 0: Root Entry (child=1)
    # Node 1: BodyText storage (left=2 FileHeader, right=-1, child=3 Section0)
    d0 = _dir_entry("Root Entry", 5, -1, -1, 1, en, 0)
    d1 = _dir_entry("BodyText", 1, 2, -1, 3, 0, 0)
    d2 = _dir_entry("FileHeader", 2, -1, -1, -1, 2, len(file_header))
    d3 = _dir_entry("Section0", 2, -1, -1, -1, 10, len(sec0_comp))
    # Ensure FileHeader & Section0 use regular FAT by setting mini_cutoff=64 in header
    dir_bytes = d0 + d1 + d2 + d3

    ole_hdr = bytearray(512)
    ole_hdr[:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HH", ole_hdr, 24, 0x003E, 0x0003)
    struct.pack_into("<H", ole_hdr, 28, 0xFFFE)
    struct.pack_into("<HH", ole_hdr, 30, 9, 6)  # 512B sector, 64B mini
    struct.pack_into("<I", ole_hdr, 44, 1)      # 1 FAT sector
    struct.pack_into("<I", ole_hdr, 48, 1)      # Dir at sector 1
    struct.pack_into("<I", ole_hdr, 56, 64)     # mini_cutoff = 64 bytes -> streams >= 64B use regular FAT!
    struct.pack_into("<II", ole_hdr, 60, en, 0)
    struct.pack_into("<II", ole_hdr, 68, en, 0)
    difat = [0] + [fr] * 108
    struct.pack_into("<109I", ole_hdr, 76, *difat)

    dest.write_bytes(bytes(ole_hdr) + fat_bytes + dir_bytes + s_fh + s_sec0)


def test_phase4_lossless_hwpx_hwp5_and_docx_2d_table_ir(tmp_path: Path) -> None:
    # 1. HWPX lossless 2D TableIR end-to-end workflow test
    hwpx_path = tmp_path / "port_plan.hwpx"
    _build_synthetic_hwpx(hwpx_path)
    res, paths = WorkflowRunner(_base_cfg(tmp_path)).run(hwpx_path, tmp_path / "hwpx_out")
    assert res.report["human_review_decision"]["decision"] == "auto_accept"
    assert "## 1. 항만 정비사업 연차별 투자계획" in res.best_candidate.content
    assert "2025년 계획 / 물량" in res.best_candidate.content
    assert "| 구분 | 구분 |" not in res.best_candidate.content

    ir_data = json.loads(paths["document_ir"].read_text(encoding="utf-8"))
    assert ir_data["stats"]["table_count"] == 1
    tbl = ir_data["tables"][0]
    assert tbl["has_spanning_cells"] is True
    assert len(tbl["cells_2d"]) == 11
    ref_html = [
        "<table>"
        '<tr><th rowspan="2" colspan="2">구분</th><th colspan="2">2025년 계획</th></tr>'
        "<tr><th>물량</th><th>금액</th></tr>"
        '<tr><td rowspan="2">수역시설</td><td>준설공</td><td>150</td><td>5,800</td></tr>'
        "<tr><td>매립공</td><td>95</td><td>3,700</td></tr>"
        "</table>"
    ]
    grits = compute_grits(ref_html, res.best_candidate.content, hyp_ir_tables=ir_data["tables"])
    assert grits["grits_top"] == 1.0 and grits["grits_con"] == 1.0
    kv = compute_2d_kv_f1(
        [
            ("수역시설 / 준설공", "2025년 계획 / 금액", "5,800"),
            ("수역시설 / 매립공", "2025년 계획 / 금액", "3,700"),
        ],
        tbl["header_numeric_pairs"],
    )
    assert kv["f1"] == 1.0

    # 2. Binary HWP 5.0 (OLE2 CFBF) end-to-end workflow test
    hwp_path = tmp_path / "permit_summary.hwp"
    _build_minimal_ole_hwp5(hwp_path)
    res_hwp, paths_hwp = WorkflowRunner(_base_cfg(tmp_path)).run(hwp_path, tmp_path / "hwp_out")
    assert "공유수면 허가 개요" in res_hwp.best_candidate.content
    assert "| 수역 | 850 |" in res_hwp.best_candidate.content
    ir_hwp = json.loads(paths_hwp["document_ir"].read_text(encoding="utf-8"))
    assert ir_hwp["stats"]["table_count"] == 1
    assert len(ir_hwp["tables"][0]["cells_2d"]) == 4

    # 3. DOCX merged table (w:gridSpan + w:vMerge) 2D TableIR preservation
    docx_path = tmp_path / "merged_spec.docx"
    doc_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:r><w:t>Environmental Spec Summary</w:t></w:r></w:p>
    <w:tbl>
      <w:tr>
        <w:tc><w:tcPr><w:vMerge w:val="restart"/></w:tcPr><w:p><w:r><w:t>Zone</w:t></w:r></w:p></w:tc>
        <w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p><w:r><w:t>Limit</w:t></w:r></w:p></w:tc>
      </w:tr>
      <w:tr>
        <w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc>
        <w:tc><w:p><w:r><w:t>Min</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>Max</w:t></w:r></w:p></w:tc>
      </w:tr>
      <w:tr>
        <w:tc><w:p><w:r><w:t>Coastal</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>2.5</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>9.8</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
  </w:body>
</w:document>"""
    with zipfile.ZipFile(docx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml)
    res_dx, paths_dx = WorkflowRunner(_base_cfg(tmp_path)).run(docx_path, tmp_path / "dx_out")
    assert "Limit / Min" in res_dx.best_candidate.content
    ir_dx = json.loads(paths_dx["document_ir"].read_text(encoding="utf-8"))
    assert ir_dx["tables"][0]["has_spanning_cells"] is True
    assert any(c["colspan"] == 2 and c["text"] == "Limit" for c in ir_dx["tables"][0]["cells_2d"])
