from pathlib import Path
from uuid import uuid4
from fastapi.testclient import TestClient
from service.api import create_app


def test_api(tmp_path, monkeypatch):
    token = uuid4().hex
    monkeypatch.setenv("PARSE_LOCAL_TOKEN", token)
    monkeypatch.setenv("PARSE_LOCAL_DIR", str(tmp_path))
    with TestClient(create_app()) as client:
        assert client.get("/metrics").status_code == 401
        client.headers["Authorization"] = "Bearer " + token
        assert client.post("/documents", content=b"not a PDF").status_code == 415
        headers = {"Content-Type": "application/pdf"}
        assert (
            client.post("/documents", headers=headers, content=b"bad").status_code
            == 422
        )
        pdf = (
            Path(__file__).resolve().parents[1]
            / "benchmarks/gt_pdfs/03_bordered_table.pdf"
        )
        run = client.post(
            "/documents", headers=headers, content=pdf.read_bytes()
        ).json()
        assert run["ir"]["stats"]["table_count"] and run["markdown"]
        assert not list(tmp_path.glob("*/input.pdf"))
        url = f"/documents/{run['id']}/feedback"
        assert client.post(
            url, json={"decision": "approve", "note": "verified"}
        ).json()["saved"]
        assert client.get("/metrics").json()["reviews"] == {"approve": 1}
