import pytest

from parsing_agent.cell_ocr import _choose, _decode, _ordinal, _validate
from parsing_agent.image_tables import _rules


def test_amount_context():
    assert _choose("", [("115.764.287", 0.96)], True)[0] == "115,764,287"
    assert _choose("", [("115.764.287", 0.96)], False)[0] == "115.764.287"
    assert _choose("", [("1.234", 0.96)], True)[0] == "1.234"
    assert _choose("", [("(1.234.567)", 0.96)], True)[0] == "(1,234,567)"


def test_conflicts():
    assert _choose("(123)", [("123", 0.99)] * 2, True) == ("(123)", "conflict")
    assert _choose("123", [("124", 0.99), ("128", 0.90)], True) == ("123", "conflict")
    assert _choose("123", [("124", 0.99)] * 2, True) == ("124", "recognizer")
    assert _choose("123", [("abc", 0.99)], True) == ("123", "fallback")
    assert _choose("과목", [("과복", 0.2)], False) == ("과목", "fallback")


def test_list_marker():
    assert _ordinal("|1. 매출") == "II. 매출"
    assert _ordinal("1. 매출") == "1. 매출"
    assert _ordinal("A|B") == "A|B"


def test_hash(tmp_path):
    (tmp_path / "rec.onnx").write_bytes(b"bad")
    with pytest.raises(ValueError):
        _validate(tmp_path)


def test_ctc():
    np = pytest.importorskip("numpy")
    assert _decode(np.eye(3)[[0, 1, 1, 0, 1, 2]], ["", "가", "나"]) == ("가가나", 1.0)
    assert _decode(np.eye(3)[[0, 0]], ["", "가", "나"]) == ("", 0.0)


def test_closed_axis():
    np = pytest.importorskip("numpy")
    mask = np.zeros((50, 60), bool)
    mask[:, [1, 30, 58]] = True
    tracks = [(1, 0, 30, 50), (30, 0, 58, 50)]
    assert _rules(mask, 0, tracks, closed=True) == [1, 30, 58]
    mask[:, 23:35] = True
    assert _rules(mask, 0, tracks, closed=True) is None
