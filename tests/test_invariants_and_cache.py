from __future__ import annotations

from pathlib import Path
from time import perf_counter

import fitz

from parsing_agent.config import WorkflowConfig
from parsing_agent.invariants import (
    check_prescription_invariants,
    check_table_arithmetic_invariants,
    evaluate_domain_invariants,
)
from parsing_agent.ocr import OcrResult, run_ocr
from parsing_agent.workflow import WorkflowRunner


def test_table_arithmetic_invariant_passes_valid_totals_and_ignores_percentages() -> None:
    md = """
| 항목 | 건수 | 금액 | 비율(%) |
| --- | --- | --- | --- |
| A구역 | 10 | 1,000 | 25.0% |
| B구역 | 20 | 2,000 | 50.0% |
| C구역 | 10 | 1,000 | 25.0% |
| 합계 | 40 | 4,000 | 100.0% |
"""
    res = check_table_arithmetic_invariants(md)
    assert res["checked_sums"] == 2
    assert res["passed_sums"] == 2
    assert res["violations"] == []


def test_table_arithmetic_invariant_catches_sum_mismatch_and_routes_to_human_review(tmp_path: Path) -> None:
    # Build a synthetic text file with a broken sum (100 + 200 + 300 != 900)
    md_path = tmp_path / "financial.md"
    md_path.write_text(
        "# 분기 실적\n\n"
        "| 항목 | 매출 |\n"
        "| --- | --- |\n"
        "| 1월 | 100 |\n"
        "| 2월 | 200 |\n"
        "| 3월 | 300 |\n"
        "| 합계 | 900 |\n",
        encoding="utf-8",
    )
    runner = WorkflowRunner(config=WorkflowConfig(judge_api_key=None))
    result, _ = runner.run(md_path, output_dir=tmp_path / "out")

    hitl = result.report["human_review_decision"]
    assert hitl["decision"] == "human_review"
    assert hitl["review_priority"] == "high"
    assert "table_arithmetic_invariant_violation" in hitl["review_reasons"]
    inv = result.report["verification"]["invariants"]
    assert inv["violation_count"] == 1
    assert inv["violations"][0]["code"] == "table_sum_mismatch"


def test_prescription_invariant_catches_dosage_unit_corruption_even_with_high_ocr_conf(
    tmp_path: Path, monkeypatch
) -> None:
    img_path = tmp_path / "rx.png"
    img_path.write_bytes(b"\x89PNG-fake")

    # Simulates Tesseract reporting 90.5% mean confidence while misreading "30mg" -> "30078"!
    monkeypatch.setattr(
        "parsing_agent.ingestion.run_ocr",
        lambda **kwargs: OcrResult(
            applied=True,
            provider="tesseract",
            text=(
                "처방전 (MEDICAL PRESCRIPTION)\n"
                "1. Amoxicillin 500mg Capsule | 1회 1캡슐 | 1일 3회 | 7일분\n"
                "3. Ambroxol 30078 Tablet | 18/19 | 1일 3회 | 5일분\n"
                "복약지도: 식후 30분 복용"
            ),
            metadata={
                "applied": True,
                "provider": "tesseract",
                "ocr_word_count": 28,
                "ocr_block_count": 4,
                "ocr_mean_confidence": 0.905,
                "ocr_low_confidence_word_ratio": 0.03,
            },
        ),
    )

    runner = WorkflowRunner(config=WorkflowConfig(ocr_enabled=True, judge_api_key=None))
    result, _ = runner.run(img_path, output_dir=tmp_path / "out")

    hitl = result.report["human_review_decision"]
    assert hitl["decision"] == "human_review"
    assert hitl["review_priority"] == "high"
    assert "clinical_dosage_invariant_violation" in hitl["review_reasons"]
    codes = {v["code"] for v in result.report["verification"]["invariants"]["violations"]}
    assert "corrupted_dosage_unit" in codes
    assert "garbled_regimen_token" in codes


def test_prescription_invariant_passes_clean_prescription() -> None:
    clean_rx = (
        "처방전 (MEDICAL PRESCRIPTION)\n"
        "발행기관: 서울중앙내과의원 (Seoul Central Clinic)\n"
        "1. Amoxicillin 500mg Capsule | 1회 1캡슐 | 1일 3회 | 7일분\n"
        "2. Acetaminophen 650mg Tablet | 1회 1정 | 1일 3회 | 5일분\n"
        "3. Ambroxol 30mg Tablet | 1회 1정 | 1일 3회 | 5일분\n"
        "복약지도: 식후 30분 복용"
    )
    res = check_prescription_invariants(clean_rx)
    assert res["detected_clinical"] is True
    assert res["violations"] == []
    assert evaluate_domain_invariants(clean_rx)["passed"] is True


def test_local_vlm_base_url_uses_chat_completions_without_openai_key(tmp_path: Path, monkeypatch) -> None:
    doc = fitz.open()
    page = doc.new_page(width=200, height=100)
    page.insert_text((20, 50), "Rx", fontsize=16)
    img_path = tmp_path / "rx.png"
    page.get_pixmap(alpha=False).save(str(img_path))
    doc.close()

    captured: dict[str, object] = {}

    def fake_post(*, url: str, api_key: str, payload: dict, timeout_seconds: float) -> dict:
        captured["url"] = url
        captured["api_key"] = api_key
        captured["payload"] = payload
        return {
            "choices": [
                {
                    "message": {
                        "content": '{"markdown": "Rx: Azopt 8hly", "confidence": 0.94, "illegible_count": 0}'
                    }
                }
            ]
        }

    monkeypatch.setattr("parsing_agent.ocr._is_ocrmac_available", lambda: False)
    monkeypatch.setattr("parsing_agent.ocr.shutil.which", lambda cmd: None)
    monkeypatch.setattr("parsing_agent.ocr._post_vlm_response", fake_post)

    config = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider="auto",
        ocr_vlm_base_url="http://localhost:8000/v1",
        ocr_vlm_model="mlx-community/Qwen2.5-VL-7B-Instruct-4bit",
        judge_api_key=None,
    )
    res = run_ocr(input_path=img_path, output_dir=tmp_path / "ocr", config=config)

    assert res.applied is True
    assert res.provider == "vlm"
    assert captured["url"] == "http://localhost:8000/v1/chat/completions"
    assert captured["api_key"] == "local"
    assert "Azopt 8hly" in (res.text or "")


def test_content_hash_cache_returns_instant_hit_on_repeat_run(tmp_path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 70), "Quarterly Revenue Report 2026\nTotal: 4000", fontsize=14)
    pdf_path = tmp_path / "sample.pdf"
    doc.save(str(pdf_path))
    doc.close()

    cache_dir = tmp_path / "cache"
    config = WorkflowConfig(
        judge_api_key=None,
        result_cache_enabled=True,
        result_cache_dir=str(cache_dir),
    )
    runner = WorkflowRunner(config=config)

    res1, art1 = runner.run(pdf_path, output_dir=tmp_path / "out1")
    assert res1.report["monitoring"]["cache_hit"] is False
    assert art1["parsed_output"].exists()
    assert art1["document_ir"].exists()

    t0 = perf_counter()
    res2, art2 = runner.run(pdf_path, output_dir=tmp_path / "out2")
    elapsed_ms = (perf_counter() - t0) * 1000.0

    assert res2.report["monitoring"]["cache_hit"] is True
    assert res2.best_candidate.content == res1.best_candidate.content
    assert art2["parsed_output"].exists()
    assert art2["document_ir"].exists()
    assert elapsed_ms < 200.0


def test_table_arithmetic_invariant_catches_ocr_plain_pipe_invoice_without_separator() -> None:
    ocr_invoice = (
        "세금계산서 요약 (INVOICE)\n"
        "품목 | 수량 | 금액 (KRW)\n"
        "서버 호스팅 | 1 | 100,000\n"
        "문서 파싱 라이선스 | 2 | 200,000\n"
        "기술 지원 | 1 | 300,000\n"
        "합계 | 4 | 900,000\n"
    )
    res = check_table_arithmetic_invariants(ocr_invoice)
    assert res["checked_sums"] == 2  # 수량 (passed) + 금액 (failed)
    assert res["passed_sums"] == 1
    assert len(res["violations"]) == 1
    assert res["violations"][0].code == "table_sum_mismatch"


def test_csv_reading_order_consistency_handles_comma_to_table_conversion() -> None:
    from parsing_agent.verification import calculate_reading_order_consistency

    src_csv = "해역,연도,사고건수\n서해,2023,120\n남해,2023,95\n동해,2023,60\n"
    cand_md = (
        "| 해역 | 연도 | 사고건수 |\n"
        "| --- | --- | --- |\n"
        "| 서해 | 2023 | 120 |\n"
        "| 남해 | 2023 | 95 |\n"
        "| 동해 | 2023 | 60 |\n"
    )
    assert calculate_reading_order_consistency(src_csv, cand_md) == 1.0
