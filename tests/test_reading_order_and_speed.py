from __future__ import annotations

import fitz
import pytest

from parsing_agent import cell_ocr, english_cells as en
from parsing_agent.parsers import _dehyphenate_join, _find_column_gutters, _order_page_elements
from parsing_agent.reading_text import _normalize_reading_text, blocks_in_order, read_page


def test_order_page_elements_handles_three_column_layout_with_spanning_header() -> None:
    page_w = 600.0
    elems = [
        (10.0, 40.0, 40.0, 560.0, "text", "TITLE"),
        (60.0, 40.0, 90.0, 180.0, "text", "C1-A"),
        (100.0, 40.0, 130.0, 180.0, "text", "C1-B"),
        (60.0, 220.0, 90.0, 360.0, "text", "C2-A"),
        (100.0, 220.0, 130.0, 360.0, "text", "C2-B"),
        (60.0, 400.0, 90.0, 550.0, "text", "C3-A"),
        (100.0, 400.0, 130.0, 550.0, "text", "C3-B"),
        (160.0, 40.0, 190.0, 560.0, "text", "FOOTER"),
    ]
    gutters = _find_column_gutters(elems, page_w)
    assert len(gutters) == 2
    ordered = _order_page_elements(elems, page_width=page_w, is_multicolumn=True)
    assert [e[5] for e in ordered] == [
        "TITLE",
        "C1-A",
        "C1-B",
        "C2-A",
        "C2-B",
        "C3-A",
        "C3-B",
        "FOOTER",
    ]


def test_order_page_elements_handles_asymmetric_two_column_layout() -> None:
    page_w = 600.0
    # Left sidebar (x=30..180), main right column (x=230..560) -> gutter ~205 (0.34*W)
    elems = [
        (50.0, 30.0, 80.0, 180.0, "text", "L1"),
        (110.0, 30.0, 140.0, 180.0, "text", "L2"),
        (50.0, 230.0, 80.0, 560.0, "text", "R1"),
        (110.0, 230.0, 140.0, 560.0, "text", "R2"),
    ]
    gutters = _find_column_gutters(elems, page_w)
    assert len(gutters) == 1
    assert 180.0 <= gutters[0] <= 230.0
    ordered = _order_page_elements(elems, page_width=page_w, is_multicolumn=True)
    assert [e[5] for e in ordered] == ["L1", "L2", "R1", "R2"]


def test_reading_text_three_columns_dehyphenation_and_quotes() -> None:
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=700)
        # 3 columns
        for x, y, s in [
            (30, 80, "Col1 exam-"),
            (30, 100, "ple word"),
            (30, 140, "Col1 next"),
            (220, 80, "Col2 alpha"),
            (220, 140, "Col2 beta"),
            (410, 80, "Col3 gamma"),
            (410, 140, "Col3 end"),
        ]:
            page.insert_text((x, y), s)
        out = blocks_in_order(page)
        assert "example word" in out
        assert out.index("Col1 next") < out.index("Col2 alpha") < out.index("Col3 gamma")

    norm = _normalize_reading_text("It\u2019s \u201cquoted\u201d soft\u00adhyphen Paleogene\u2013\nEocene")
    assert norm == 'It\'s "quoted" softhyphen Paleogene\u2013Eocene'


def test_dehyphenate_join_handles_unicode_and_soft_hyphen() -> None:
    assert _dehyphenate_join(["Übung-", "saufgabe"]) == "Übungsaufgabe"
    assert _dehyphenate_join(["Reihen\u00adsaat"]) == "Reihensaat"


def test_english_cells_enrich_uses_read_batch_and_strips_edge_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    np = pytest.importorskip("numpy")
    pil_img = pytest.importorskip("PIL.Image")

    # White crop with a dark anti-aliased horizontal rule at the top of cell 0
    arr = np.full((60, 160), 255, dtype=np.uint8)
    arr[2:4, 4:76] = 100  # horizontal rule right near top edge of cell (0,0)
    arr[12:24, 20:50] = 20  # actual glyph ink
    arr[12:24, 100:130] = 20  # cell (0,1) glyph ink
    crop = pil_img.fromarray(arr)

    # Verify _ink strips the top horizontal rule so tight bbox starts near y=10 (not y=0)
    z = en._ink(arr[2:28, 2:78])
    assert z is not None
    assert z.shape[0] <= 16

    table = {
        "rows": 2,
        "columns": 2,
        "cells": [
            {"row": 0, "column": 0, "rowspan": 1, "colspan": 1, "header": True, "bbox": [0, 0, 80, 30], "text": "p"},
            {"row": 0, "column": 1, "rowspan": 1, "colspan": 1, "header": True, "bbox": [80, 0, 160, 30], "text": "z"},
            {"row": 1, "column": 0, "rowspan": 1, "colspan": 1, "header": False, "bbox": [0, 30, 80, 60], "text": "<.001"},
            {"row": 1, "column": 1, "rowspan": 1, "colspan": 1, "header": False, "bbox": [80, 30, 160, 60], "text": "635"},
        ],
    }

    batch_calls: list[int] = []

    def fake_batch(items, model, dictionary, **kw):
        batch_calls.append(len(items))
        return [(".635", 0.99) if i == 1 else ("p", 0.99) for i in range(len(items))]

    monkeypatch.setattr(en, "_session", lambda folder: (object(), []))
    monkeypatch.setattr(en, "_read_batch", fake_batch)
    en.enrich(table, crop, "dummy")
    assert len(batch_calls) >= 1


def test_clean_scan_cell_text_fixes_pipe_pronoun_and_range_paren() -> None:
    assert cell_ocr.clean_scan_cell_text("I thought | was infertile") == "I thought I was infertile"
    assert cell_ocr.clean_scan_cell_text("0.86 (0.81 0.90 )") == "0.86 (0.81 0.90)"
    assert cell_ocr.clean_scan_cell_text("|1") == "1"
    assert cell_ocr.clean_scan_cell_text("|") == ""
    assert cell_ocr.clean_scan_cell_text("|x|") == "|x|"
    # Decimal relaxation when decimal=True and both passes agree with max >= 0.94, min >= 0.80
    assert en.choose("635", [(".635", 0.8325), (".635", 0.9944)], decimal=True) == ".635"
    assert en.choose("635", [(".635", 0.8325), (".635", 0.9944)], decimal=False) == "635"


def test_apple_vision_rescue_rejects_multi_column_spanning_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pil_img = pytest.importorskip("PIL.Image")
    crop = pil_img.new("RGB", (400, 80), (255, 255, 255))
    table = {
        "rows": 1,
        "columns": 2,
        "cells": [
            {
                "row": 0,
                "column": 0,
                "rowspan": 1,
                "colspan": 1,
                "header": False,
                "bbox": [0, 0, 200, 40],
                "text": "",
            }
        ],
    }
    # Wide Vision line spanning x=0.05..0.95 (20px..380px) spills far past cell rx=200px
    fake_annotations = [("2009 NUEVA", 0.99, [0.05, 0.55, 0.90, 0.25])]
    monkeypatch.setattr(cell_ocr, "_run_apple_vision_on_crop", lambda *a, **kw: fake_annotations)
    assert cell_ocr.apple_vision_rescue(table, crop, is_korean=False) == 0
    assert table["cells"][0]["text"] == ""


def test_image_tables_disables_red_stamp_removal_for_english_only(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from parsing_agent import image_tables, vision_preprocess

    pil_img = pytest.importorskip("PIL.Image")
    png_path = tmp_path / "sample.png"
    pil_img.new("RGB", (120, 80), (255, 255, 255)).save(png_path)

    seen_flags: list[bool] = []

    def fake_prep(image, *, remove_red_stamps=True, deskew=True):
        seen_flags.append(bool(remove_red_stamps))
        return image, vision_preprocess.PreprocessMeta(original_size=image.size)

    monkeypatch.setattr(vision_preprocess, "preprocess_scan_image", fake_prep)
    monkeypatch.setattr(image_tables, "_predict", lambda *a, **kw: [])
    image_tables.analyze(png_path, tmp_path, ocr_lang="eng")
    image_tables.analyze(png_path, tmp_path, ocr_lang="kor+eng")
    assert seen_flags == [False, True]
