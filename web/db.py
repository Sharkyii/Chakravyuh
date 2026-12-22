"""PostgreSQL storage for transactions, analyst verdicts, retrain jobs and
model versions.

Two ways to reach the database, chosen from the environment:

- DB_CLUSTER_ARN + DB_SECRET_ARN (the AWS deployment): the RDS Data API, an
  HTTPS endpoint for the private Aurora cluster. The Lambdas need no VPC, NAT
  gateway or public database address, and a request to a paused (0 ACU)
  cluster resumes it; we retry while it does.
- DATABASE_URL (docker compose, CI, local dev): one psycopg connection per
  process, reused across requests and reconnected on failure.

With neither set the app keeps its original local behaviour (in-memory session
graphs, parquet feedback file), so the test suite needs no database.

The query functions below are written once against a small cursor interface
(execute / fetchone / fetchall returning dict rows) that both backends provide.
"""

from __future__ import annotations

import json
import numbers
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS transactions (
    id            BIGSERIAL PRIMARY KEY,
    session_id    TEXT        NOT NULL,
    seq           INTEGER     NOT NULL,
    txn_id        TEXT        NOT NULL,
    channel       TEXT,
    amount        DOUBLE PRECISION,
    payload       JSONB       NOT NULL,
    risk_score    DOUBLE PRECISION,
    risk_level    TEXT,
    result        JSONB       NOT NULL,
    model_version TEXT,
    in_graph      BOOLEAN     NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, seq)
);
CREATE INDEX IF NOT EXISTS transactions_session_graph_idx
    ON transactions (session_id, seq) WHERE in_graph;
CREATE INDEX IF NOT EXISTS transactions_channel_idx ON transactions (channel);

CREATE TABLE IF NOT EXISTS retrain_jobs (
    id            UUID        PRIMARY KEY,
    status        TEXT        NOT NULL,  -- queued | running | succeeded | rejected | failed
    attempts      INTEGER     NOT NULL DEFAULT 0,
    message       TEXT,
    model_version TEXT,
    requested_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at    TIMESTAMPTZ,
    finished_at   TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS verdicts (
    id                 BIGSERIAL PRIMARY KEY,
    transaction_id     TEXT        NOT NULL,
    analyst_verdict    TEXT        NOT NULL,
    analyst_confidence DOUBLE PRECISION,
    analyst_reasoning  TEXT,
    key_signals        JSONB       NOT NULL DEFAULT '[]',
    patterns           JSONB       NOT NULL DEFAULT '[]',
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- NULL while the verdict is waiting for a retrain; set once a retrain
    -- that used it is promoted (consumed_by_job = that job, if it was queued).
    consumed_at        TIMESTAMPTZ,
    consumed_by_job    UUID REFERENCES retrain_jobs (id)
);
CREATE INDEX IF NOT EXISTS verdicts_pending_idx ON verdicts (id) WHERE consumed_at IS NULL;

CREATE TABLE IF NOT EXISTS model_versions (
    version      TEXT        PRIMARY KEY,
    s3_prefix    TEXT        NOT NULL,
    metadata     JSONB       NOT NULL,
    retrain_job  UUID REFERENCES retrain_jobs (id),
    is_current   BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS model_versions_one_current
    ON model_versions (is_current) WHERE is_current;
"""

_lock = threading.Lock()
_schema_lock = threading.Lock()
_conn = None
_schema_ready = False
_last_used = 0.0
# Reconnect instead of reusing a psycopg connection idle this long, so a
# request never fails on a socket the server already dropped.
_MAX_IDLE_S = float(os.environ.get("CHAKRAVYUH_DB_MAX_IDLE_S", "50"))
# How long a Data API call keeps retrying while a paused cluster resumes.
_RESUME_WAIT_S = float(os.environ.get("CHAKRAVYUH_DB_RESUME_WAIT_S", "45"))
_rds_data_client = None


def _data_api_config() -> tuple[str, str, str] | None:
    arn = os.environ.get("DB_CLUSTER_ARN")
    secret = os.environ.get("DB_SECRET_ARN")
    if arn and secret:
        return arn, secret, os.environ.get("DB_NAME", "chakravyuh")
    return None


def enabled() -> bool:
    return bool(_data_api_config() or os.environ.get("DATABASE_URL"))


@contextmanager
def cursor() -> Iterator[Any]:
    """Cursor in autocommit mode: each statement commits on its own."""
    _ensure_schema()
    with _raw_cursor() as cur:
        yield cur


@contextmanager
def transaction() -> Iterator[Any]:
    """Cursor inside one transaction: committed on exit, rolled back on error."""
    _ensure_schema()
    with _raw_transaction() as cur:
        yield cur


def _raw_cursor():
    return _data_api_cursor(None) if _data_api_config() else _pg_cursor()


def _raw_transaction():
    return _data_api_transaction() if _data_api_config() else _pg_transaction()


def _schema_statements() -> list[str]:
    """SCHEMA_SQL split into single statements (comments dropped first, since
    they may contain semicolons)."""
    without_comments = re.sub(r"--[^\n]*", "", SCHEMA_SQL)
    return [s.strip() for s in without_comments.split(";") if s.strip()]


def _ensure_schema() -> None:
    """Create the tables once per process. The transaction-scoped advisory lock
    serialises concurrent cold starts; statements run one by one because the
    Data API takes a single statement per call."""
    global _schema_ready
    if _schema_ready:
        return
    with _schema_lock:
        if _schema_ready:
            return
        with _raw_transaction() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(727001)")
            for statement in _schema_statements():
                cur.execute(statement)
        _schema_ready = True


# --- psycopg backend (DATABASE_URL) ----------------------------------------


def _connect():
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(
        os.environ["DATABASE_URL"],
        autocommit=True,
        row_factory=dict_row,
        connect_timeout=30,
        application_name=os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "chakravyuh"),
    )


def _get_conn():
    global _conn, _last_used
    if _conn is not None and time.monotonic() - _last_used > _MAX_IDLE_S:
        _reset()
    if _conn is None or _conn.closed or _conn.broken:
        _conn = _connect()
    _last_used = time.monotonic()
    return _conn


@contextmanager
def _pg_cursor() -> Iterator[Any]:
    """Cursor on the shared connection. Retries the connect once if the cached
    connection was dropped (server restart, idle timeout)."""
    global _last_used
    import psycopg

    with _lock:
        try:
            conn = _get_conn()
            cur = conn.cursor()
        except psycopg.OperationalError:
            _reset()
            conn = _get_conn()
            cur = conn.cursor()
        try:
            yield cur
            _last_used = time.monotonic()
        except psycopg.OperationalError:
            _reset()
            raise
        finally:
            cur.close()


@contextmanager
def _pg_transaction() -> Iterator[Any]:
    with _pg_cursor() as cur:
        with cur.connection.transaction():
            yield cur


def _reset() -> None:
    global _conn
    try:
        if _conn is not None:
            _conn.close()
    except Exception:
        pass
    _conn = None


# --- RDS Data API backend (DB_CLUSTER_ARN + DB_SECRET_ARN) ------------------


def _rds_data():
    global _rds_data_client
    if _rds_data_client is None:
        import boto3

        _rds_data_client = boto3.client("rds-data")
    return _rds_data_client


def _data_api_call(method: str, **kwargs: Any) -> dict:
    """Call the Data API, waiting out DatabaseResumingException (a paused
    cluster takes ~15 s to resume; the failed request is what wakes it)."""
    arn, secret, _ = _data_api_config()
    deadline = time.monotonic() + _RESUME_WAIT_S
    delay = 1.0
    while True:
        try:
            return getattr(_rds_data(), method)(resourceArn=arn, secretArn=secret, **kwargs)
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code")
            if code != "DatabaseResumingException" or time.monotonic() + delay > deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 5.0)


def _encode_param(value: Any) -> dict:
    if value is None:
        return {"isNull": True}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, numbers.Integral):
        return {"longValue": int(value)}
    if isinstance(value, numbers.Real):
        return {"doubleValue": float(value)}
    if isinstance(value, (list, tuple)):
        # The Data API takes no array parameters: send a Postgres array
        # literal, and cast it in SQL (e.g. ANY(%s::bigint[])).
        if not all(isinstance(v, numbers.Integral) and not isinstance(v, bool) for v in value):
            raise TypeError("only integer lists are supported as parameters")
        return {"stringValue": "{" + ",".join(str(int(v)) for v in value) + "}"}
    return {"stringValue": str(value)}


def _to_data_api(sql: str, params: tuple | list = ()) -> tuple[str, list[dict]]:
    """psycopg-style %s placeholders -> named :pN Data API parameters."""
    parts = sql.split("%s")
    if len(parts) - 1 != len(params):
        raise ValueError(f"{len(parts) - 1} placeholders but {len(params)} parameters")
    out = parts[0]
    for i, part in enumerate(parts[1:]):
        out += f":p{i}" + part
    return out, [{"name": f"p{i}", "value": _encode_param(v)} for i, v in enumerate(params)]


def _decode_field(field: dict, type_name: str) -> Any:
    if field.get("isNull"):
        return None
    if "stringValue" in field:
        value = field["stringValue"]
        t = type_name.lower()
        if t in ("json", "jsonb"):
            return json.loads(value)
        if t in ("timestamptz", "timestamp"):
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed
        return value
    for key in ("longValue", "doubleValue", "booleanValue"):
        if key in field:
            return field[key]
    return next(iter(field.values()), None)


class _DataApiCursor:
    """The slice of the psycopg cursor API that the queries below use."""

    def __init__(self, transaction_id: str | None):
        self._transaction_id = transaction_id
        self._rows: list[dict] = []

    def execute(self, sql: str, params: tuple | list = ()) -> None:
        statement, parameters = _to_data_api(sql, params)
        kwargs: dict[str, Any] = {
            "database": _data_api_config()[2],
            "sql": statement,
            "parameters": parameters,
            "includeResultMetadata": True,
        }
        if self._transaction_id:
            kwargs["transactionId"] = self._transaction_id
        resp = _data_api_call("execute_statement", **kwargs)
        columns = resp.get("columnMetadata") or []
        self._rows = [
            {
                (col.get("label") or col["name"]): _decode_field(field, col.get("typeName", ""))
                for col, field in zip(columns, record)
            }
            for record in resp.get("records") or []
        ]

    def fetchone(self) -> dict | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[dict]:
        return list(self._rows)


@contextmanager
def _data_api_cursor(transaction_id: str | None) -> Iterator[Any]:
    yield _DataApiCursor(transaction_id)


@contextmanager
def _data_api_transaction() -> Iterator[Any]:
    tid = _data_api_call("begin_transaction", database=_data_api_config()[2])["transactionId"]
    try:
        yield _DataApiCursor(tid)
    except BaseException:
        try:
            _data_api_call("rollback_transaction", transactionId=tid)
        except Exception:
            pass  # the original error matters more; the transaction times out anyway
        raise
    _data_api_call("commit_transaction", transactionId=tid)


def to_json(value: Any) -> str:
    """JSON for JSONB columns; numpy scalars and other odd types fall back to str/float."""

    def default(o):
        try:
            return float(o)
        except (TypeError, ValueError):
            return str(o)

    return json.dumps(value, default=default)


# --- transactions ---------------------------------------------------------


def insert_transaction(session_id: str, txn: dict, result: dict, model_version: str | None) -> str:
    """Store a scored transaction and return its per-session id (TXN_001, ...)."""
    with transaction() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"txn-seq:{session_id}",))
        cur.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS next FROM transactions WHERE session_id = %s",
            (session_id,),
        )
        seq = cur.fetchone()["next"]
        txn_id = f"TXN_{seq:03d}"
        try:
            amount = float(txn.get("amount")) if txn.get("amount") is not None else None
        except (TypeError, ValueError):
            amount = None
        cur.execute(
            """
            INSERT INTO transactions
                (session_id, seq, txn_id, channel, amount, payload,
                 risk_score, risk_level, result, model_version)
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s)
            """,
            (
                session_id,
                seq,
                txn_id,
                txn.get("channel"),
                amount,
                to_json(txn),
                result.get("risk_score"),
                result.get("risk_level"),
                to_json({**result, "txn_id": txn_id}),
                model_version,
            ),
        )
    return txn_id


def session_graph_transactions(session_id: str, limit: int) -> list[dict]:
    """The session's most recent graph transactions, oldest first, in the
    same {"txn_id", "transaction", "result"} shape the in-memory store used."""
    with cursor() as cur:
        cur.execute(
            """
            SELECT txn_id, payload, result FROM (
                SELECT seq, txn_id, payload, result FROM transactions
                WHERE session_id = %s AND in_graph
                ORDER BY seq DESC LIMIT %s
            ) recent ORDER BY seq
            """,
            (session_id, limit),
        )
        return [
            {"txn_id": r["txn_id"], "transaction": r["payload"], "result": r["result"]}
            for r in cur.fetchall()
        ]


def clear_session_graph(session_id: str) -> None:
    """Hide the session's transactions from the graph. Rows are kept: the
    transactions table is the record of what was scored."""
    with cursor() as cur:
        cur.execute(
            "UPDATE transactions SET in_graph = FALSE WHERE session_id = %s AND in_graph",
            (session_id,),
        )


# --- verdicts -------------------------------------------------------------

VERDICT_COLUMNS = (
    "transaction_id",
    "analyst_verdict",
    "analyst_confidence",
    "analyst_reasoning",
    "key_signals",
    "patterns",
)


def insert_verdict(transaction_id: str, verdict: dict) -> None:
    with cursor() as cur:
        cur.execute(
            """
            INSERT INTO verdicts (transaction_id, analyst_verdict, analyst_confidence,
                                  analyst_reasoning, key_signals, patterns)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb)
            """,
            (
                transaction_id,
                verdict.get("analyst_verdict", "UNSURE"),
                verdict.get("analyst_confidence"),
                verdict.get("analyst_reasoning"),
                to_json(verdict.get("key_signals") or []),
                to_json(verdict.get("patterns") or []),
            ),
        )


def pending_verdicts() -> list[dict]:
    """Verdicts not yet consumed by a promoted retrain, oldest first."""
    with cursor() as cur:
        cur.execute(
            """
            SELECT id, transaction_id, analyst_verdict, analyst_confidence,
                   analyst_reasoning, key_signals, patterns, created_at
            FROM verdicts WHERE consumed_at IS NULL ORDER BY id
            """
        )
        return cur.fetchall()


def mark_verdicts_consumed(verdict_ids: list[int], job_id: str | None) -> None:
    if not verdict_ids:
        return
    with cursor() as cur:
        cur.execute(
            "UPDATE verdicts SET consumed_at = now(), consumed_by_job = %s::uuid"
            " WHERE id = ANY(%s::bigint[])",
            (job_id, verdict_ids),
        )


# --- retrain jobs ---------------------------------------------------------


def create_retrain_job(job_id: str) -> None:
    with cursor() as cur:
        cur.execute("INSERT INTO retrain_jobs (id, status) VALUES (%s::uuid, 'queued')", (job_id,))


def start_retrain_job(job_id: str) -> dict | None:
    """Mark a job running and count the attempt. Returns None if the job is
    already finished (a duplicate SQS delivery), so the worker can skip it."""
    with cursor() as cur:
        cur.execute(
            """
            UPDATE retrain_jobs
            SET status = 'running', attempts = attempts + 1, started_at = now(), message = NULL
            WHERE id = %s::uuid AND status NOT IN ('succeeded', 'rejected')
            RETURNING id::text AS id, attempts
            """,
            (job_id,),
        )
        return cur.fetchone()


def finish_retrain_job(
    job_id: str, status: str, message: str, model_version: str | None = None
) -> None:
    with cursor() as cur:
        cur.execute(
            """
            UPDATE retrain_jobs
            SET status = %s, message = %s, model_version = %s, finished_at = now()
            WHERE id = %s::uuid
            """,
            (status, message, model_version, job_id),
        )


def get_retrain_job(job_id: str) -> dict | None:
    with cursor() as cur:
        cur.execute(
            """
            SELECT id::text AS id, status, attempts, message, model_version,
                   requested_at, started_at, finished_at
            FROM retrain_jobs WHERE id = %s::uuid
            """,
            (job_id,),
        )
        return cur.fetchone()


# --- model versions -------------------------------------------------------


def current_model_version() -> dict | None:
    with cursor() as cur:
        cur.execute("SELECT version, s3_prefix FROM model_versions WHERE is_current")
        return cur.fetchone()


def promote_model_version(version: str, s3_prefix: str, metadata: dict, job_id: str | None) -> None:
    with transaction() as cur:
        cur.execute("UPDATE model_versions SET is_current = FALSE WHERE is_current")
        cur.execute(
            """
            INSERT INTO model_versions (version, s3_prefix, metadata, retrain_job, is_current)
            VALUES (%s, %s, %s::jsonb, %s::uuid, TRUE)
            ON CONFLICT (version) DO UPDATE
                SET s3_prefix = EXCLUDED.s3_prefix, metadata = EXCLUDED.metadata,
                    retrain_job = EXCLUDED.retrain_job, is_current = TRUE
            """,
            (version, s3_prefix, to_json(metadata), job_id),
        )
