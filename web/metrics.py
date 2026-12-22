"""Custom CloudWatch metrics via the Embedded Metric Format.

Each call prints one JSON line to stdout. On Lambda, stdout goes to
CloudWatch Logs, which turns lines with an `_aws` block into metrics in the
`Chakravyuh` namespace -- no agent or SDK call needed. Off Lambda (local dev,
tests) nothing is printed unless CHAKRAVYUH_EMF=1.
"""

from __future__ import annotations

import json
import os
import time

NAMESPACE = "Chakravyuh"


def _enabled() -> bool:
    return bool(os.environ.get("AWS_LAMBDA_FUNCTION_NAME")) or os.environ.get("CHAKRAVYUH_EMF") == "1"


def emit(name: str, value: float = 1.0, unit: str = "Count", dimensions: dict | None = None) -> None:
    if not _enabled():
        return
    dimensions = {k: str(v) for k, v in (dimensions or {}).items()}
    record = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": NAMESPACE,
                    "Dimensions": [list(dimensions)] if dimensions else [[]],
                    "Metrics": [{"Name": name, "Unit": unit}],
                }
            ],
        },
        name: value,
        **dimensions,
    }
    print(json.dumps(record), flush=True)
