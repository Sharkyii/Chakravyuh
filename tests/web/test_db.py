"""Integration tests for web/db.py and the Postgres-backed FeedbackStore.

Run against a throwaway database:

    docker run -d --rm --name chakravyuh-test-pg -p 55432:5432 \\
        -e POSTGRES_PASSWORD=test postgres:17
    TEST_DATABASE_URL=postgresql://postgres:test@localhost:55432/postgres uv run pytest tests/web/test_db.py

Skipped when TEST_DATABASE_URL isn't set. Every test starts from empty tables.
"""

import json
import os
import re
import uuid
from datetime import datetime, timezone

import pytest

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set")


class FakeRdsData:
    """Stands in for the boto3 rds-data client, running each call against the
    test Postgres. Parameters are typed the way the Data API types them (a
    stringValue arrives as text, not as an untyped literal), so a query that
    needs an explicit cast fails here as it would on AWS. Results come back in
    the Data API's shape: typed fields, JSON and timestamps as strings."""

    _CASTS = {
        "stringValue": "text",
        "longValue": "int8",
        "doubleValue": "float8",
        "booleanValue": "bool",
    }

    def __init__(self, url):
        import psycopg

        self._psycopg = psycopg
        self._url = url
        self._autocommit = psycopg.connect(url, autocommit=True)
        self._transactions = {}
        self.resuming_errors = 0
        self.calls = []

    def close(self):
        self._autocommit.close()
        for conn in self._transactions.values():
            conn.close()

    def _check_resuming(self):
        if self.resuming_errors:
            from botocore.exceptions import ClientError

            self.resuming_errors -= 1
            raise ClientError(
                {"Error": {"Code": "DatabaseResumingException", "Message": "resuming"}},
                "ExecuteStatement",
            )

    def begin_transaction(self, resourceArn, secretArn, database):
        self.calls.append("begin")
        self._check_resuming()
        tid = uuid.uuid4().hex
        self._transactions[tid] = self._psycopg.connect(self._url)
        return {"transactionId": tid}

    def commit_transaction(self, resourceArn, secretArn, transactionId):
        self.calls.append("commit")
        conn = self._transactions.pop(transactionId)
        conn.commit()
        conn.close()
        return {"transactionStatus": "Transaction Committed"}

    def rollback_transaction(self, resourceArn, secretArn, transactionId):
        self.calls.append("rollback")
        conn = self._transactions.pop(transactionId)
        conn.rollback()
        conn.close()
        return {"transactionStatus": "Rollback Complete"}

    def execute_statement(
        self,
        resourceArn,
        secretArn,
        database,
        sql,
        parameters=(),
        includeResultMetadata=False,
        transactionId=None,
    ):
        self.calls.append("execute")
        self._check_resuming()
        assert "%s" not in sql, "placeholders must be translated to :name"
        typed = {p["name"]: p["value"] for p in parameters}

        def placeholder(match):
            name = match.group(1)
            (kind,) = typed[name].keys()
            return f"%({name})s" if kind == "isNull" else f"%({name})s::{self._CASTS[kind]}"

        pg_sql = re.sub(r"(?<!:):(p\d+)\b", placeholder, sql)
        values = {n: None if "isNull" in v else next(iter(v.values())) for n, v in typed.items()}
        conn = self._transactions[transactionId] if transactionId else self._autocommit
        with conn.cursor() as cur:
            cur.execute(pg_sql, values)
            if cur.description is None:
                return {"numberOfRecordsUpdated": cur.rowcount}
            columns = []
            for d in cur.description:
                info = conn.adapters.types.get(d.type_code)
                columns.append(
                    {"name": d.name, "label": d.name, "typeName": info.name if info else ""}
                )
            records = [[self._field(v) for v in row] for row in cur.fetchall()]
        return {"columnMetadata": columns, "records": records}

    @staticmethod
    def _field(value):
        if value is None:
            return {"isNull": True}
        if isinstance(value, bool):
            return {"booleanValue": value}
        if isinstance(value, int):
            return {"longValue": value}
        if isinstance(value, float):
            return {"doubleValue": value}
        if isinstance(value, (dict, list)):
            return {"stringValue": json.dumps(value)}
        if isinstance(value, datetime):
            utc = value.astimezone(timezone.utc)
            return {"stringValue": utc.strftime("%Y-%m-%d %H:%M:%S.%f")}
        return {"stringValue": str(value)}


def _use_backend(monkeypatch, backend):
    from web import db as db_module

    fake = None
    if backend == "psycopg":
        monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
        monkeypatch.delenv("DB_CLUSTER_ARN", raising=False)
        monkeypatch.delenv("DB_SECRET_ARN", raising=False)
    else:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.setenv("DB_CLUSTER_ARN", "arn:aws:rds:ap-south-1:000000000000:cluster:test")
        monkeypatch.setenv(
            "DB_SECRET_ARN", "arn:aws:secretsmanager:ap-south-1:000000000000:secret:test"
        )
        fake = FakeRdsData(TEST_DATABASE_URL)
        monkeypatch.setattr(db_module, "_rds_data_client", fake)
    db_module._reset()
    db_module._schema_ready = False
    with db_module.cursor() as cur:
        cur.execute(
            "TRUNCATE transactions, verdicts, model_versions, retrain_jobs RESTART IDENTITY CASCADE"
        )
    return db_module, fake


@pytest.fixture(params=["psycopg", "data_api"])
def db(request, monkeypatch):
    db_module, fake = _use_backend(monkeypatch, request.param)
    yield db_module
    db_module._reset()
    if fake:
        fake.close()


@pytest.fixture
def pg_db(monkeypatch):
    db_module, _ = _use_backend(monkeypatch, "psycopg")
    yield db_module
    db_module._reset()


@pytest.fixture
def data_api(monkeypatch):
    db_module, fake = _use_backend(monkeypatch, "data_api")
    monkeypatch.setattr("time.sleep", lambda _s: None)
    yield db_module, fake
    fake.close()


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


def test_idle_connection_is_replaced_before_use(pg_db, monkeypatch):
    # The server dropped the session while it sat idle (idle_session_timeout
    # on Aurora); the next query must reconnect rather than fail.
    with pg_db.cursor() as cur:
        cur.execute("SELECT pg_backend_pid() AS pid")
        old_pid = cur.fetchone()["pid"]
    with psycopg_admin() as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", (old_pid,))
    monkeypatch.setattr(pg_db, "_MAX_IDLE_S", 0.0)

    with pg_db.cursor() as cur:
        cur.execute("SELECT pg_backend_pid() AS pid")
        assert cur.fetchone()["pid"] != old_pid


def test_recent_connection_is_reused(pg_db):
    with pg_db.cursor() as cur:
        cur.execute("SELECT pg_backend_pid() AS pid")
        first = cur.fetchone()["pid"]
    with pg_db.cursor() as cur:
        cur.execute("SELECT pg_backend_pid() AS pid")
        assert cur.fetchone()["pid"] == first


def psycopg_admin():
    import psycopg

    return psycopg.connect(TEST_DATABASE_URL, autocommit=True)


def test_data_api_waits_for_a_paused_cluster_to_resume(data_api):
    db, fake = data_api
    fake.resuming_errors = 2

    db.create_retrain_job(str(uuid.uuid4()))

    assert fake.resuming_errors == 0
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM retrain_jobs")
        assert cur.fetchone()["n"] == 1


def test_data_api_gives_up_when_resume_takes_too_long(data_api, monkeypatch):
    db, fake = data_api
    monkeypatch.setattr(db, "_RESUME_WAIT_S", 2.0)
    fake.resuming_errors = 100

    with pytest.raises(Exception, match="resuming"):
        db.create_retrain_job(str(uuid.uuid4()))


def test_data_api_transaction_rolls_back_on_error(data_api):
    db, fake = data_api
    with pytest.raises(RuntimeError):
        with db.transaction() as cur:
            cur.execute(
                "INSERT INTO retrain_jobs (id, status) VALUES (%s::uuid, 'queued')",
                (str(uuid.uuid4()),),
            )
            raise RuntimeError("boom")

    assert fake.calls[-1] == "rollback"
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM retrain_jobs")
        assert cur.fetchone()["n"] == 0


def test_data_api_decodes_types(data_api):
    db, _ = data_api
    with db.cursor() as cur:
        cur.execute(
            "SELECT %s::jsonb AS j, now() AS t, %s::float8 AS f, %s::int8 AS i, %s AS n, TRUE AS b",
            ('{"a": [1, 2]}', 1.5, 7, None),
        )
        row = cur.fetchone()
    assert row["j"] == {"a": [1, 2]}
    assert row["t"].tzinfo is not None
    assert (row["f"], row["i"], row["n"], row["b"]) == (1.5, 7, None, True)


def test_data_api_rejects_mismatched_placeholders():
    from web import db

    with pytest.raises(ValueError):
        db._to_data_api("SELECT %s, %s", (1,))
    with pytest.raises(TypeError):
        db._encode_param(["a", "b"])
