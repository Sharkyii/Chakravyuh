"""The retrain worker's SQS handling (web/worker.py), with the database,
model store and orchestrator stubbed out."""

import json

import pytest

from web import worker


class MockRequest:
    def __init__(self, data):
        self._data = data

    async def json(self):
        return self._data


def sqs_event(*bodies):
    return {"Records": [{"body": b if isinstance(b, str) else json.dumps(b)} for b in bodies]}


@pytest.fixture
def env(monkeypatch):
    calls = {"finished": [], "published": []}
    state = {"start": {"id": "j", "attempts": 1}, "outcome": None, "raise": None}

    monkeypatch.setattr(worker.db, "start_retrain_job", lambda job_id: state["start"])
    monkeypatch.setattr(
        worker.db,
        "finish_retrain_job",
        lambda job_id, status, message, model_version=None: calls["finished"].append(
            (job_id, status, model_version)
        ),
    )
    monkeypatch.setattr(worker.model_store, "ensure_current", lambda force=False: None)
    monkeypatch.setattr(
        worker.model_store,
        "publish",
        lambda version, metadata, job_id: calls["published"].append((version, job_id)),
    )

    import stage5.training.feedback_retrain_orchestrator as orch

    def fake_retrain(job_id=None, publish=None):
        if state["raise"]:
            raise state["raise"]
        if state["outcome"]["status"] == "succeeded":
            publish(state["outcome"]["model_version"], {})
        return state["outcome"]

    monkeypatch.setattr(orch, "run_retrain_detailed", fake_retrain)
    return state, calls


@pytest.mark.anyio
async def test_success_publishes_and_finishes_job(env):
    state, calls = env
    state["outcome"] = {"status": "succeeded", "message": "ok", "model_version": "v4"}

    resp = await worker.handle_events(MockRequest(sqs_event({"job_id": "j1"})))

    assert resp == {"results": [{"job_id": "j1", "status": "succeeded"}]}
    assert calls["published"] == [("v4", "j1")]
    assert calls["finished"] == [("j1", "succeeded", "v4")]


@pytest.mark.anyio
async def test_quality_gate_rejection_is_final_not_retried(env):
    state, calls = env
    state["outcome"] = {"status": "rejected", "message": "worse", "model_version": None}

    resp = await worker.handle_events(MockRequest(sqs_event({"job_id": "j2"})))

    assert resp["results"][0]["status"] == "rejected"
    assert calls["finished"] == [("j2", "rejected", None)]


@pytest.mark.anyio
async def test_exception_returns_500_so_sqs_retries(env):
    state, calls = env
    state["raise"] = RuntimeError("training crashed")

    resp = await worker.handle_events(MockRequest(sqs_event({"job_id": "j3"})))

    assert resp.status_code == 500
    assert calls["finished"] == [("j3", "failed", None)]


@pytest.mark.anyio
async def test_duplicate_delivery_skipped(env):
    state, calls = env
    state["start"] = None  # job already finished

    resp = await worker.handle_events(MockRequest(sqs_event({"job_id": "j4"})))

    assert resp["results"] == [{"job_id": "j4", "status": "duplicate"}]
    assert calls["finished"] == []


@pytest.mark.anyio
async def test_malformed_message_dropped_not_retried(env):
    resp = await worker.handle_events(MockRequest(sqs_event("not json", {"no_job": 1})))
    assert resp == {"results": []}
