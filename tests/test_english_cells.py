import fitz
import pytest

from parsing_agent import english_cells as en
from parsing_agent import image_tables as tables
from parsing_agent.reading_text import read_page


def test_keep_ambiguous_values():
    assert en.choose("-12", [("12", 0.999)] * 2) == "-12"
    assert en.choose("75", [("7.5", 0.99)] * 2) == "75"
    assert en.choose("75", [("7.5", 0.99)] * 2, decimal=True) == "7.5"
    assert en.choose("75", [("7.5", 0.99), ("75", 0.97)], decimal=True) == "75"
    assert en.choose("—92", [("92", 0.99)]) == "-92"
    assert en.choose("ABC", [("2009ABC", 0.99)]) == "ABC"


def test_shaded_form():
    np = pytest.importorskip("numpy")
    im = pytest.importorskip("PIL.Image")
    z = np.full((120, 160), 255, dtype=np.uint8)
    z[10:31, 5:156] = 70
    z[50:100:20, 5:156] = 0
    z[31:91, [5, 80, 155]] = 0
    ((box, axes),) = en.ruled_forms(im.fromarray(z))
    assert box == [5, 10, 155, 90]
    t = tables.grid(en.form_grid(axes, 5, 10))
    assert t["rows"] == 4 and t["columns"] == 2
    assert t["cells"][1]["header"]
    z[31:90, 80] = 255
    assert not list(en.ruled_forms(im.fromarray(z)))


def test_baseline_split_requires_both_columns():
    def sample():
        return tables.grid(
            [("table column", 1, [x, 0, x + 50, 90]) for x in (0, 50)]
            + [("table row", 1, [0, y, 100, y + 10]) for y in range(20, 90, 10)]
            + [("table row", 1, [0, 0, 100, 20])]
        )

    t = sample()
    words = [(10, 5, "one"), (10, 15, "two"), (70, 5, "three")]
    en.split_double_rows(t, words)
    assert t["rows"] == 8
    en.split_double_rows(t, [*words, (70, 15, "four")])
    assert t["rows"] == 9
    assert [c["text"] for c in t["cells"][:4]] == ["one", "three", "two", "four"]


def test_rotated_boxes(tmp_path, monkeypatch):
    image = pytest.importorskip("PIL.Image")
    path = tmp_path / "page.png"
    image.new("RGB", (100, 200), "white").save(path)
    folder = tmp_path / "languages/english"
    folder.mkdir(parents=True)
    (folder / "rec.onnx").touch()
    monkeypatch.setattr(
        en,
        "regions",
        lambda im, *args: [("table rotated", 0.99, [0, 0, *im.size], None)],
    )

    def predict(im, *args):
        w, h = im.size
        return [("table column", 1, [x, 0, x + w / 2, h]) for x in (0, w / 2)] + [
            ("table row", 1, [0, y, w, y + h / 2]) for y in (0, h / 2)
        ]

    monkeypatch.setattr(tables, "_predict", predict)
    monkeypatch.setattr(tables, "_ocr", lambda *args: [(5, 5, "a")])
    monkeypatch.setattr(en, "enrich", lambda *args: None)
    t = tables.analyze(path, tmp_path, ocr_lang="eng")["tables"][0]
    w, h = t["page_size"]
    assert t["rotation_clockwise"] == 90
    assert t["cells"][0]["bbox"] == pytest.approx([0, h / 2, w / 2, h], abs=0.01)
    assert t["cells"][0]["text"] == "a"


def test_native_first(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Unexpected OCR")

    monkeypatch.setattr("parsing_agent.reading_text.subprocess.run", fail)
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=700)
        for x, y, s in [(40, 70, "A"), (340, 70, "C"), (40, 250, "B"), (340, 250, "D")]:
            page.insert_text((x, y), s)
        assert read_page(page, ocr_lang="eng").split() == ["A", "B", "C", "D"]


def test_disputed_letter_with_intact_words():
    assert en.choose("Open File", [("Open Fite", 0.99)] * 2) == "Open File"


def test_header_crop_noise():
    assert en.choose("Value", [("]Value", 0.98)] * 2) == "Value"
    assert en.choose("Order Ref", [("Order IRef", 0.98)] * 2) == "Order Ref"


def test_wrapped_text_and_numeric_guards():
    np = pytest.importorskip("numpy")
    z = np.full((25, 40), 255, dtype=np.uint8)
    z[:10, 2:30] = 0
    z[15:, 8:30] = 0
    assert [a.shape for a in en._wrapped_lines(z)] == [(10, 28), (10, 22)]
    assert not en._wrapped_lines(z[:10])
    reads = [("Inspection", 0.97), ("date", 0.98)]
    assert en._wrapped_choice("date", reads) == "Inspection date"
    assert en._wrapped_choice("other", reads) == "other"
    assert en._wrapped_choice("date", [("Inspection", 0.7), reads[1]]) == "date"
    assert en._wrapped_choice("12", [("12", 0.99), ("34", 0.99)]) == "12"
    assert en.choose("063", [(".063", 0.98)] * 2, decimal=True) == ".063"
    assert en.choose("063", [(".063", 0.98)] * 2) == "063"
    assert en.choose("063", [(".063", 0.98), ("063", 0.98)], decimal=True) == "063"
