"""Retrain worker: the Lambda that consumes the SQS retrain queue.

Runs from the same image as the API, with a different command
(`uvicorn web.worker:app`). The Lambda Web Adapter turns each SQS invocation
into `POST /events` with the raw event as the body. A 500 response is
configured (AWS_LWA_ERROR_STATUS_CODES) to fail the invocation, so SQS makes
the message visible again and retries it; after the queue's maxReceiveCount
it moves to the dead-letter queue, which has a CloudWatch alarm.

The queue is FIFO with one message group and the event source mapping uses
batch size 1, so retrains run one at a time.
"""

from __future__ import annotations

import json
import time
import traceback

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from web import db, metrics, model_store

app = FastAPI(title="Chakravyuh retrain worker")

model_store.seed_local_dir()


def run_job(job_id: str) -> str:
    """Run one retrain job. Returns its final status; raises to request a retry."""
    from stage5.training.feedback_retrain_orchestrator import run_retrain_detailed

    started = db.start_retrain_job(job_id)
    if started is None:
        print(f"[worker] job {job_id} already finished; skipping duplicate delivery")
        return "duplicate"

    print(f"[worker] job {job_id} attempt {started['attempts']}")
    t0 = time.perf_counter()
    try:
        # Compare against, and build on, the model that's live right now.
        model_store.ensure_current(force=True)
        outcome = run_retrain_detailed(
            job_id=job_id,
            publish=lambda version, metadata: model_store.publish(version, metadata, job_id),
        )
    except Exception as e:
        db.finish_retrain_job(job_id, "failed", f"{type(e).__name__}: {e}")
        metrics.emit("RetrainJobs", dimensions={"Outcome": "failed"})
        raise

    status = {"succeeded": "succeeded", "rejected": "rejected", "no_feedback": "rejected"}[outcome["status"]]
    db.finish_retrain_job(job_id, status, outcome["message"], outcome["model_version"])
    metrics.emit("RetrainJobs", dimensions={"Outcome": outcome["status"]})
    metrics.emit("RetrainDuration", time.perf_counter() - t0, "Seconds")
    print(f"[worker] job {job_id} {status}: {outcome['message']}")
    return status


@app.post("/events")
async def handle_events(request: Request):
    event = await request.json()
    results = []
    for record in event.get("Records", []):
        try:
            job_id = json.loads(record["body"])["job_id"]
        except (KeyError, TypeError, ValueError):
            # Unparseable message: retrying can't fix it, so drop it (logged).
            print(f"[worker] dropping malformed message: {record.get('body')!r}")
            continue
        try:
            results.append({"job_id": job_id, "status": run_job(job_id)})
        except Exception:
            traceback.print_exc()
            return JSONResponse(status_code=500, content={"job_id": job_id, "status": "failed"})
    return {"results": results}


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
