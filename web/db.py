"""PostgreSQL storage for transactions, analyst verdicts, retrain jobs and
model versions.

Enabled when DATABASE_URL is set (the AWS deployment sets it to the RDS
instance). Without it the app keeps its original local behaviour (in-memory
session graphs, parquet feedback file), so local dev and the test suite need
no database.

One connection per process, reused across requests and reconnected on
failure: on Lambda each execution environment handles one request at a time,
so a pool would only hold idle connections against RDS's connection limit.
"""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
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
_conn = None
_schema_ready = False


def enabled() -> bool:
    return bool(os.environ.get("DATABASE_URL"))


def _connect():
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(
        os.environ["DATABASE_URL"],
        autocommit=True,
        row_factory=dict_row,
        connect_timeout=5,
        application_name=os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "chakravyuh"),
    )


def _get_conn():
    global _conn, _schema_ready
    if _conn is None or _conn.closed or _conn.broken:
        _conn = _connect()
    if not _schema_ready:
        with _conn.cursor() as cur:
            # Serialise concurrent cold starts creating the schema.
            cur.execute("SELECT pg_advisory_lock(727001)")
            try:
                cur.execute(SCHEMA_SQL)
            finally:
                cur.execute("SELECT pg_advisory_unlock(727001)")
        _schema_ready = True
    return _conn


@contextmanager
def cursor() -> Iterator[Any]:
    """Cursor on the shared connection (autocommit). Retries the connect once
    if the cached connection was dropped (RDS restart, idle timeout)."""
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
        except psycopg.OperationalError:
            _reset()
            raise
        finally:
            cur.close()


@contextmanager
def transaction() -> Iterator[Any]:
    """Cursor inside an explicit transaction block."""
    with cursor() as cur:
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
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", (f"txn-seq:{session_id}",)
        )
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
            "UPDATE verdicts SET consumed_at = now(), consumed_by_job = %s WHERE id = ANY(%s)",
            (job_id, verdict_ids),
        )


# --- retrain jobs ---------------------------------------------------------


def create_retrain_job(job_id: str) -> None:
    with cursor() as cur:
        cur.execute(
            "INSERT INTO retrain_jobs (id, status) VALUES (%s, 'queued')", (job_id,)
        )


def start_retrain_job(job_id: str) -> dict | None:
    """Mark a job running and count the attempt. Returns None if the job is
    already finished (a duplicate SQS delivery), so the worker can skip it."""
    with cursor() as cur:
        cur.execute(
            """
            UPDATE retrain_jobs
            SET status = 'running', attempts = attempts + 1, started_at = now(), message = NULL
            WHERE id = %s AND status NOT IN ('succeeded', 'rejected')
            RETURNING id, attempts
            """,
            (job_id,),
        )
        return cur.fetchone()


def finish_retrain_job(job_id: str, status: str, message: str, model_version: str | None = None) -> None:
    with cursor() as cur:
        cur.execute(
            """
            UPDATE retrain_jobs
            SET status = %s, message = %s, model_version = %s, finished_at = now()
            WHERE id = %s
            """,
            (status, message, model_version, job_id),
        )


def get_retrain_job(job_id: str) -> dict | None:
    with cursor() as cur:
        cur.execute(
            """
            SELECT id::text AS id, status, attempts, message, model_version,
                   requested_at, started_at, finished_at
            FROM retrain_jobs WHERE id = %s
            """,
            (job_id,),
        )
        return cur.fetchone()


# --- model versions -------------------------------------------------------


def current_model_version() -> dict | None:
    with cursor() as cur:
        cur.execute(
            "SELECT version, s3_prefix FROM model_versions WHERE is_current"
        )
        return cur.fetchone()


def promote_model_version(version: str, s3_prefix: str, metadata: dict, job_id: str | None) -> None:
    with transaction() as cur:
        cur.execute("UPDATE model_versions SET is_current = FALSE WHERE is_current")
        cur.execute(
            """
            INSERT INTO model_versions (version, s3_prefix, metadata, retrain_job, is_current)
            VALUES (%s, %s, %s::jsonb, %s, TRUE)
            ON CONFLICT (version) DO UPDATE
                SET s3_prefix = EXCLUDED.s3_prefix, metadata = EXCLUDED.metadata,
                    retrain_job = EXCLUDED.retrain_job, is_current = TRUE
            """,
            (version, s3_prefix, to_json(metadata), job_id),
        )
