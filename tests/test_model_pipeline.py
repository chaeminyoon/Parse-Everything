import json
from types import SimpleNamespace

import fitz
import pytest

from benchmarks.fit_scan_gate import examples, fit
from parsing_agent import (
    english_cells,
    ocr,
)
from parsing_agent import learned_layout as layout
from parsing_agent import region_routing as region
from parsing_agent.config import WorkflowConfig
from parsing_agent.scan_recognition import apply_predictions, load_gate


def test_scan_protects_numbers_and_punctuation():
    words = [{"text": w, "conf": 0.27} for w in ["Summry", "-73", "ok", "cost"]]
    stats = {"words": words, "text": "Summry\n-73  ok cost"}
    out = apply_predictions(
        stats, {0: ("Summary", 0.99), 1: ("73", 1), 2: ("K", 0.99), 3: ("cast", 0.84)}
    )
    assert out["text"] == "Summary\n-73  ok cost"
    assert out["words"][0]["original"] == "Summry"
    assert words[0]["text"] == "Summry"
    assert out["word_changes"] == 1
    assert (
        apply_predictions({**stats, "text": "unchanged"}, {0: ("oops", 0.99)})["text"]
        == "unchanged"
    )


def test_gate_train_and_read(tmp_path):
    st = {"words": [{"text": w, "conf": 0.55} for w in ["My", "namc", "is", "John"]]}
    tests = [
        {"type": "present", "text": "My name is John"},
        {"type": "absent", "text": "My namc"},
    ]
    rows = list(examples(st, {1: ("name", 0.95), 3: ("Johns", 0.98)}, tests))
    assert [v for _, v in rows] == [1, 0]
    path = tmp_path / "gate.json"
    data = fit(rows)
    path.write_text(json.dumps(data))
    assert load_gate(path) == data["weights"]
    path.write_text('{"version":1,"weights":[1]}')
    with pytest.raises(ValueError):
        load_gate(path)


def test_layout_binding_and_invalid_geometry(tmp_path):
    p = tmp_path / "sample.pdf"
    p.write_bytes(b"one")
    key = layout.digest(p)
    data = tmp_path / (key + ".json")
    blocks = [[1, 2, 80, 20, "page-header"]]
    payload = {"version": 1, "sha256": key, "pages": {"1": blocks}}
    data.write_text(json.dumps(payload))
    assert layout.load(p, tmp_path) == payload["pages"]
    p.write_bytes(b"two")
    assert layout.load(p, tmp_path) == {}
    p.write_bytes(b"one")
    blocks[0][2] = 0
    data.write_text(json.dumps(payload))
    assert layout.load(p, tmp_path) == {}


def test_rank_preserves_tables_and_uncertain_order():
    a = (20, 0, 30, 80, "text", "A")
    b = (10, 120, 20, 185, "text", "B")
    blocks = [[0, 0, 90, 80, "text"], [100, 0, 190, 80, "text"]]
    assert layout.rank([b, a], blocks) == [a, b]
    assert layout.rank([b, a], blocks + blocks) == [b, a]
    table = (*b[:4], "table", {})
    assert layout.rank([table, a], blocks) == [table, a]
    assert layout.inside_paragraph((10, 10, 40, 20), blocks)
    lines = [
        SimpleNamespace(bbox=(10, y, 45, y + 10), max_font_size=10)
        for y in (10, 100, 200, 300)
    ]
    assert layout.furniture(lines, [[0, 0, 50, 22, "page-header"]], 500, 11) == {
        id(lines[0])
    }


def test_second_detection_pass_is_bounded_and_deduplicated(tmp_path):
    image = pytest.importorskip("PIL.Image").new("RGB", (300, 400), "white")
    calls = []

    def predict(im, *_):
        calls.append(im)
        found = [("table", 0.99, [10, 10, 120, 100])]
        if len(calls) == 2:
            found.append(("table", 0.97, [10, 150, 120, 230]))
        return found

    assert len(english_cells.regions(image, tmp_path, predict, recover=True)) == 2
    assert len(calls) == 2


def test_upright():
    image = pytest.importorskip("PIL.Image").new("RGB", (180, 330), "white")
    for y in range(10, 310, 20):
        image.paste("black", (20, y, 155, y + 8))
    assert english_cells.upright_evidence(image, [0, 0, 180, 330])
    assert not english_cells.upright_evidence(image.transpose(2), [0, 0, 330, 180])


@pytest.mark.parametrize(
    "text,status",
    [
        ("Shipment 42 kg", "accepted"),
        ("Shipment 43 kg", "rejected"),
        ("Shipment -42 kg", "rejected"),
        ("Shipment 42 kg <!-- page 1 -->", "rejected"),
    ],
)
def test_vision_only_on_uncertain_crops(text, status, tmp_path, monkeypatch):
    path = tmp_path / "sample.png"
    pix = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 120, 60), False)
    pix.clear_with(255)
    pix.save(path)
    calls = []

    def respond(**kwargs):
        calls.append(kwargs)
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps({"markdown": text, "confidence": 0.98})
                    }
                }
            ]
        }

    monkeypatch.setattr(ocr, "_post_vlm_response", respond)
    cfg = WorkflowConfig(
        region_vision=True,
        ocr_vlm_base_url="http://localhost:9999/v1",
        judge_api_key="must-not-leak",
    )
    stats = {
        "text": "Shiprnent 42 kg",
        "mean_confidence": 0.95,
        "low_confidence_word_ratio": 0,
    }
    assert region.retry_crop(path, tmp_path, stats, cfg) == stats
    assert not calls
    stats["mean_confidence"] = 0.4
    result = region.retry_crop(path, tmp_path, stats, cfg)
    assert result["vision"] == status
    assert result["text"] == (text if status == "accepted" else stats["text"])
    assert len(calls) == 1 and calls[0]["api_key"] == "local"
    cfg.ocr_vlm_base_url = None
    assert region.retry_crop(path, tmp_path, stats, cfg)["vision"] == "not_configured"
    assert len(calls) == 1
