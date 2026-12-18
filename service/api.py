"""Single-process, local PDF review API for trusted documents."""

import json
import os
import secrets
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from time import perf_counter
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner


class Review(BaseModel):
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=2000)


def create_app():
    token = os.environ["PARSE_LOCAL_TOKEN"]
    if len(token) < 24 or not token.isascii():
        raise ValueError(
            "Set PARSE_LOCAL_TOKEN to a random ASCII token of at least 24 characters"
        )
    root = Path(
        os.environ.get("PARSE_LOCAL_DIR", str(Path.home() / ".parse-everything"))
    ).resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = root / "reviews.sqlite3"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, decision TEXT, elapsed_ms INTEGER)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS reviews (run_id TEXT, decision TEXT, note TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)"
        )

    def authorize(authorization: str = Header(default="")):
        if not secrets.compare_digest(
            authorization.encode(), ("Bearer " + token).encode()
        ):
            raise HTTPException(401, "Missing or invalid token")

    app = FastAPI(
        dependencies=[Depends(authorize)],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    slot = threading.Lock()

    def parse(path, run_id):
        started = perf_counter()
        cfg = WorkflowConfig(
            judge_api_key=None,
            langsmith_tracing=False,
            ocr_enabled=False,
            result_cache_enabled=False,
            judge_feedback_log_path=str(path.parent / "events.jsonl"),
        )
        result, art = WorkflowRunner(cfg).run(path, path.parent / "out", run_id=run_id)
        decision = result.report["human_review_decision"]
        elapsed = round((perf_counter() - started) * 1000)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute(
                "INSERT INTO runs VALUES (?,?,?)",
                (run_id, decision["decision"], elapsed),
            )
        return {
            "id": run_id,
            "decision": decision,
            "elapsed_ms": elapsed,
            "verification": result.report["verification"],
            "markdown": result.best_candidate.content,
            "ir": json.loads(art["document_ir"].read_text(encoding="utf-8")),
        }

    @app.post("/documents")
    async def submit(request: Request):
        if request.headers.get("content-type", "").split(";")[0] != "application/pdf":
            raise HTTPException(415, "Send application/pdf")
        if not slot.acquire(blocking=False):
            raise HTTPException(429, "Processing another PDF")
        try:
            body = bytearray()
            async for block in request.stream():
                if len(body) + len(block) > 20 * 1024 * 1024:
                    raise HTTPException(413, "Maximum upload is 20 MiB")
                body.extend(block)
            if not body.startswith(b"%PDF-"):
                raise HTTPException(422, "Invalid PDF header")
            run_id = str(uuid4())
            folder = root / run_id
            folder.mkdir(mode=0o700)
            path = folder / "input.pdf"
            path.write_bytes(body)
            try:
                return await run_in_threadpool(parse, path, run_id)
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(422, "PDF processing failed") from exc
            finally:
                path.unlink(missing_ok=True)
        finally:
            slot.release()

    @app.post("/documents/{run_id}/feedback")
    def feedback(run_id: UUID, review: Review):
        with closing(sqlite3.connect(db)) as conn, conn:
            if not conn.execute(
                "SELECT 1 FROM runs WHERE id=?", (str(run_id),)
            ).fetchone():
                raise HTTPException(404, "Unknown run")
            conn.execute(
                "INSERT INTO reviews(run_id,decision,note) VALUES (?,?,?)",
                (str(run_id), review.decision, review.note),
            )
        return {"saved": True}

    @app.get("/metrics")
    def metrics():
        with closing(sqlite3.connect(db)) as conn:
            return {
                "runs": dict(
                    conn.execute("SELECT decision,count(*) FROM runs GROUP BY decision")
                ),
                "reviews": dict(
                    conn.execute(
                        "SELECT decision,count(*) FROM reviews GROUP BY decision"
                    )
                ),
                "mean_ms": conn.execute("SELECT avg(elapsed_ms) FROM runs").fetchone()[
                    0
                ],
            }

    return app
