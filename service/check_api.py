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
        counts = client.get("/policy").json()["counts"]
        assert counts[run["routing"]["profile"]][run["routing"]["selected"]] == [1, 0]
        assert client.post(url, json={"decision": "reject"}).status_code == 200
        counts = client.get("/policy").json()["counts"]
        assert counts[run["routing"]["profile"]][run["routing"]["selected"]] == [0, 1]
        again = client.post(
            "/documents?parser=fast-pdf", headers=headers, content=pdf.read_bytes()
        ).json()
        assert again["routing"]["selected"] == "fast-pdf"
        assert client.get("/policy").json()["counts"] == counts


def test_policy_excludes_current_document_and_can_be_disabled(tmp_path, monkeypatch):
    import hashlib
    import sqlite3

    token = uuid4().hex
    monkeypatch.setenv("PARSE_LOCAL_TOKEN", token)
    monkeypatch.setenv("PARSE_LOCAL_DIR", str(tmp_path))
    monkeypatch.setenv("PARSE_LEARN", "1")
    pdf = (
        Path(__file__).resolve().parents[1] / "benchmarks/gt_pdfs/03_bordered_table.pdf"
    ).read_bytes()
    with TestClient(create_app()) as client:
        client.headers.update(
            {"Authorization": "Bearer " + token, "Content-Type": "application/pdf"}
        )

        def route():
            return client.post("/documents", content=pdf).json()["routing"]

        initial = route()

        def add_vote(digest):
            with sqlite3.connect(tmp_path / "reviews.sqlite3") as db:
                for parser, vote in [
                    ("layout-first-pdf", "approve"),
                    ("fast-pdf", "reject"),
                ]:
                    key = str(uuid4())
                    db.execute(
                        "INSERT INTO runs VALUES (?,?,?)", (key, "human_review", 0)
                    )
                    db.execute(
                        "INSERT INTO features VALUES (?,?,?,?)",
                        (key, digest, initial["profile"], parser),
                    )
                    db.execute(
                        "INSERT INTO reviews(run_id,decision,note) VALUES (?,?,?)",
                        (key, vote, ""),
                    )

        add_vote(hashlib.sha256(pdf).hexdigest())
        for i in range(4):
            add_vote(str(i))
        assert route()["reason"] == initial["reason"]
        add_vote("other")
        learned = route()
        assert learned["reason"] == "review_posterior"
        assert set(learned["comparisons"]) == {"fast-pdf", "layout-first-pdf"}
        monkeypatch.setenv("PARSE_LEARN", "0")
        assert route()["reason"] == initial["reason"]
