"""Keeps the model a process scores with in step with the current version.

On AWS the API and the retrain worker are separate Lambda functions with
read-only images, so a retrained model can't be written where the API reads
it. Instead:

- the worker uploads a promoted model to s3://$MODEL_BUCKET/models/<version>/
  and marks that version current in Postgres (`publish`);
- every process copies the image's bundled models into CHAKRAVYUH_MODELS_DIR
  (/tmp/models) once, then downloads the current version from S3 whenever
  Postgres says it changed (`ensure_current`, checked at most every
  MODEL_SYNC_INTERVAL_S seconds).

stage5.inference.pipeline reloads artifacts when their mtimes change, so
replacing the files is enough to switch models.

Locally (no MODEL_BUCKET / DATABASE_URL) all of this is a no-op.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

from stage5.config.settings import BUNDLED_MODELS_DIR, MODELS_DIR
from web import db

# Files a retrain produces. attack_classifier.pkl and its mapping aren't
# retrained by the feedback loop, so they stay as bundled in the image.
PUBLISHED_FILES = (
    "fraud_model.pkl",
    "preprocessor.pkl",
    "model_metadata.json",
    "previous_metadata.json",
)

SYNC_INTERVAL_S = float(os.environ.get("MODEL_SYNC_INTERVAL_S", 30))

_lock = threading.Lock()
_seeded = False
_local_version: str | None = None
_last_check = 0.0


def bucket() -> str | None:
    return os.environ.get("MODEL_BUCKET") or None


def enabled() -> bool:
    return bool(bucket()) and db.enabled()


def _s3():
    import boto3

    return boto3.client("s3")


def seed_local_dir() -> None:
    """Copy the image's bundled models into MODELS_DIR if they differ."""
    global _seeded
    if _seeded:
        return
    if Path(MODELS_DIR).resolve() != BUNDLED_MODELS_DIR.resolve():
        Path(MODELS_DIR).mkdir(parents=True, exist_ok=True)
        for src in BUNDLED_MODELS_DIR.iterdir():
            dst = Path(MODELS_DIR) / src.name
            if src.is_file() and not dst.exists():
                shutil.copy2(src, dst)
    _seeded = True


def local_version() -> str | None:
    return _local_version


def ensure_current(force: bool = False) -> str | None:
    """Make MODELS_DIR hold the current model version. Returns the version
    in use (None = the bundled model). Never raises: if Postgres or S3 is
    unreachable, keeps scoring with whatever model is already local."""
    global _local_version, _last_check
    with _lock:
        seed_local_dir()
        if not enabled():
            return None
        now = time.monotonic()
        if not force and now - _last_check < SYNC_INTERVAL_S:
            return _local_version
        _last_check = now
        try:
            row = db.current_model_version()
            if row and row["version"] != _local_version:
                _download(row["s3_prefix"])
                _local_version = row["version"]
                print(f"[model_store] now serving model {_local_version}")
        except Exception as e:  # keep serving the local model
            print(f"[model_store] model sync failed, keeping {_local_version or 'bundled'} model: {e}")
        return _local_version


def _download(prefix: str) -> None:
    s3 = _s3()
    listed = s3.list_objects_v2(Bucket=bucket(), Prefix=prefix.rstrip("/") + "/")
    keys = {Path(o["Key"]).name: o["Key"] for o in listed.get("Contents", [])}
    missing = {"fraud_model.pkl", "preprocessor.pkl"} - keys.keys()
    if missing:
        raise RuntimeError(f"s3://{bucket()}/{prefix} is missing {sorted(missing)}")

    # Download everything first, then swap it in, so a failed download never
    # leaves a mismatched model/preprocessor pair in MODELS_DIR.
    staging = Path(tempfile.mkdtemp(dir=MODELS_DIR, prefix=".incoming-"))
    try:
        for name, key in keys.items():
            if name in PUBLISHED_FILES:
                s3.download_file(bucket(), key, str(staging / name))
        for f in staging.iterdir():
            os.replace(f, Path(MODELS_DIR) / f.name)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def publish(version: str, metadata: dict, job_id: str | None) -> None:
    """Upload the model in MODELS_DIR and make it the current version."""
    global _local_version
    prefix = f"models/{version}"
    s3 = _s3()
    for name in PUBLISHED_FILES:
        path = Path(MODELS_DIR) / name
        if path.exists():
            s3.upload_file(str(path), bucket(), f"{prefix}/{name}")
    db.promote_model_version(version, prefix, metadata, job_id)
    _local_version = version
