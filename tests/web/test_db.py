"""Integration tests for web/db.py and the Postgres-backed FeedbackStore.

Run against a throwaway database:

    docker run -d --rm --name chakravyuh-test-pg -p 55432:5432 \\
        -e POSTGRES_PASSWORD=test postgres:17
    TEST_DATABASE_URL=postgresql://postgres:test@localhost:55432/postgres uv run pytest tests/web/test_db.py

Skipped when TEST_DATABASE_URL isn't set. Every test starts from empty tables.
"""

import os
import uuid

import pytest

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    from web import db as db_module

    db_module._reset()
    db_module._schema_ready = False
    with db_module.cursor() as cur:
        cur.execute(
            "TRUNCATE transactions, verdicts, model_versions, retrain_jobs RESTART IDENTITY CASCADE"
        )
    yield db_module
    db_module._reset()


def test_transactions_get_per_session_ids_and_graph_order(db):
    first = db.insert_transaction(
        "s1", {"amount": 10, "channel": "app"}, {"risk_score": 5.0, "risk_level": "LOW"}, "v1"
    )
    second = db.insert_transaction(
        "s1", {"amount": 20}, {"risk_score": 90.0, "risk_level": "HIGH"}, "v1"
    )
    other = db.insert_transaction(
        "s2", {"amount": 30}, {"risk_score": 1.0, "risk_level": "LOW"}, "v1"
    )

    assert (first, second, other) == ("TXN_001", "TXN_002", "TXN_001")

    graph = db.session_graph_transactions("s1", limit=50)
    assert [t["txn_id"] for t in graph] == ["TXN_001", "TXN_002"]
    assert graph[1]["transaction"] == {"amount": 20}
    assert graph[1]["result"]["risk_level"] == "HIGH"
    assert graph[1]["result"]["txn_id"] == "TXN_002"


def test_graph_limit_keeps_most_recent(db):
    for i in range(5):
        db.insert_transaction("s1", {"amount": i}, {"risk_level": "LOW"}, None)
    graph = db.session_graph_transactions("s1", limit=3)
    assert [t["txn_id"] for t in graph] == ["TXN_003", "TXN_004", "TXN_005"]


def test_clear_hides_from_graph_but_keeps_rows_and_numbering(db):
    db.insert_transaction("s1", {"amount": 1}, {"risk_level": "LOW"}, None)
    db.clear_session_graph("s1")
    assert db.session_graph_transactions("s1", limit=50) == []

    # The record is kept, and new transactions don't reuse ids.
    assert db.insert_transaction("s1", {"amount": 2}, {"risk_level": "LOW"}, None) == "TXN_002"
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM transactions WHERE session_id = 's1'")
        assert cur.fetchone()["n"] == 2


def test_numpy_values_are_stored(db):
    np = pytest.importorskip("numpy")
    db.insert_transaction(
        "s1",
        {"amount": np.float64(1.5)},
        {"risk_score": np.float32(2.5), "risk_level": "LOW"},
        None,
    )
    assert db.session_graph_transactions("s1", 1)[0]["transaction"]["amount"] == 1.5


def test_verdicts_pending_until_consumed(db):
    db.insert_verdict(
        "t1", {"analyst_verdict": "FRAUD", "analyst_confidence": 0.9, "key_signals": ["a"]}
    )
    db.insert_verdict("t2", {"analyst_verdict": "LEGITIMATE"})
    pending = db.pending_verdicts()
    assert [v["transaction_id"] for v in pending] == ["t1", "t2"]
    assert pending[0]["key_signals"] == ["a"]

    job = str(uuid.uuid4())
    db.create_retrain_job(job)
    db.mark_verdicts_consumed([pending[0]["id"]], job)
    assert [v["transaction_id"] for v in db.pending_verdicts()] == ["t2"]


def test_retrain_job_lifecycle_and_duplicate_delivery(db):
    job = str(uuid.uuid4())
    db.create_retrain_job(job)
    assert db.get_retrain_job(job)["status"] == "queued"

    assert db.start_retrain_job(job)["attempts"] == 1
    db.finish_retrain_job(job, "failed", "boom")
    # A failed job is retried by SQS: it can start again.
    assert db.start_retrain_job(job)["attempts"] == 2
    db.finish_retrain_job(job, "succeeded", "ok", "stage5_xgb_v4_retrained")

    got = db.get_retrain_job(job)
    assert (got["status"], got["model_version"], got["attempts"]) == (
        "succeeded",
        "stage5_xgb_v4_retrained",
        2,
    )
    # Redelivery of a finished job is skipped.
    assert db.start_retrain_job(job) is None


def test_only_one_current_model(db):
    assert db.current_model_version() is None
    db.promote_model_version("v1", "models/v1", {"a": 1}, None)
    db.promote_model_version("v2", "models/v2", {"a": 2}, None)
    assert db.current_model_version() == {"version": "v2", "s3_prefix": "models/v2"}
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM model_versions WHERE is_current")
        assert cur.fetchone()["n"] == 1


def test_feedback_store_db_backend(db, tmp_path):
    from stage5.human_loop.feedback_aggregator import FeedbackStore

    store = FeedbackStore(feedback_dir=tmp_path, use_db=True)
    assert store.get_summary()["total_feedback"] == 0

    for i in range(5):
        store.add_verdict(f"t{i}", {"analyst_verdict": "FRAUD", "analyst_confidence": 0.8})
    summary = store.get_summary()
    assert summary["total_feedback"] == 5
    assert summary["fraud_confirmed"] == 5
    assert summary["should_retrain"] is True

    pending = store.load_pending()
    store.archive(pending.iloc[:3], job_id=None)
    assert store.get_feedback_count() == 2
    assert not (tmp_path / "analyst_feedback.parquet").exists()  # nothing written locally
