"""Single-process, local PDF review API for trusted documents."""

import hashlib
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
from parsing_agent.routing import train_policy, paired_examples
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

        conn.execute(
            "CREATE TABLE IF NOT EXISTS features (run_id TEXT PRIMARY KEY, digest TEXT, profile TEXT, parser TEXT)"
        )

        conn.execute(
            "CREATE TABLE IF NOT EXISTS vectors (run_id TEXT PRIMARY KEY, vector TEXT)"
        )

    def examples(exclude=""):
        with closing(sqlite3.connect(db)) as conn:
            rows = conn.execute(
                """
                SELECT f.digest,f.profile,f.parser,r.decision,v.vector FROM features f
                JOIN reviews r ON f.run_id=r.run_id JOIN vectors v ON f.run_id=v.run_id
                WHERE f.digest != ? ORDER BY r.rowid
            """,
                (exclude,),
            )
            return paired_examples(
                (a, b, c, d, json.loads(e)) for a, b, c, d, e in rows
            )

    def evidence(exclude=None):
        # Exclude the current document even when submitted under another run ID.
        with closing(sqlite3.connect(db)) as conn:
            rows = conn.execute(
                """
                SELECT f.digest,f.profile,f.parser,r.decision FROM features f
                JOIN reviews r ON f.run_id=r.run_id
                WHERE f.digest != ? ORDER BY r.rowid
            """,
                (exclude or "",),
            )
            return train_policy(rows)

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

    @app.get("/policy")
    def policy():
        return {
            "counts": evidence(),
            "paired_documents": {k: len(v) for k, v in examples().items()},
            "labels": ["approve", "reject"],
            "enabled": os.getenv("PARSE_LEARN", "1") == "1",
        }

    def parse(path, run_id, parser):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        started = perf_counter()
        cfg = WorkflowConfig(
            dynamic_routing=parser == "auto",
            routing_examples=examples(digest)
            if parser == "auto" and os.getenv("PARSE_LEARN", "1") == "1"
            else {},
            routing_evidence=evidence(digest)
            if parser == "auto" and os.getenv("PARSE_LEARN", "1") == "1"
            else {},
            judge_api_key=None,
            langsmith_tracing=False,
            ocr_enabled=False,
            result_cache_enabled=False,
            judge_feedback_log_path=str(path.parent / "events.jsonl"),
        )
        if parser != "auto":
            cfg.parser_names = [parser]
        result, art = WorkflowRunner(cfg).run(path, path.parent / "out", run_id=run_id)
        decision = result.report["human_review_decision"]
        elapsed = round((perf_counter() - started) * 1000)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute(
                "INSERT INTO runs VALUES (?,?,?)",
                (run_id, decision["decision"], elapsed),
            )
            conn.execute(
                "INSERT INTO features VALUES (?,?,?,?)",
                (
                    run_id,
                    digest,
                    result.report["routing"]["profile"],
                    result.best_candidate.parser_name,
                ),
            )
            if result.report["routing"]["features"]:
                conn.execute(
                    "INSERT INTO vectors VALUES (?,?)",
                    (run_id, json.dumps(result.report["routing"]["features"])),
                )
        return {
            "routing": result.report["routing"],
            "id": run_id,
            "decision": decision,
            "elapsed_ms": elapsed,
            "verification": result.report["verification"],
            "markdown": result.best_candidate.content,
            "ir": json.loads(art["document_ir"].read_text(encoding="utf-8")),
        }

    @app.post("/documents")
    async def submit(
        request: Request,
        parser: Literal["auto", "fast-pdf", "layout-first-pdf"] = "auto",
    ):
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
                return await run_in_threadpool(parse, path, run_id, parser)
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
