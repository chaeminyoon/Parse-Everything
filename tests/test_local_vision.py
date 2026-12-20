import json

import pytest

from parsing_agent import ocr
from scripts.local_vision import run


@pytest.mark.parametrize("number", ["128", "182"])
def test_mac_probe(monkeypatch, number, capsys):
    def fake(**kw):
        assert kw["url"] == "http://127.0.0.1:11434/v1/chat/completions"
        assert kw["api_key"] == "local"
        assert kw["payload"]["messages"][1]["content"][1]["image_url"][
            "url"
        ].startswith("data:image/png;base64,")
        text = json.dumps(
            {"markdown": f"Approved volume {number} units", "confidence": 0.98}
        )
        return {"choices": [{"message": {"content": text}}]}

    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    monkeypatch.setattr(ocr, "_post_vlm_response", fake)
    if number == "128":
        run("local")
        assert "PASS" in capsys.readouterr().out
    else:
        with pytest.raises(SystemExit, match="mismatch"):
            run("local")
