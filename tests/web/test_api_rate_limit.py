"""Unit tests for the /api/analyze rate limiter (web.api.enforce_rate_limit).

Calls the limiter function directly rather than going through FastAPI's
TestClient -- httpx (TestClient's transport dependency) isn't in this
project's dependency set, and adding it isn't worth the risk this close to
the submission deadline for what a direct function call already proves.
"""

import json
import sys
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from web.api import (
    enforce_rate_limit,
    _client_ip,
    _RATE_LIMIT_BUCKETS,
    RATE_LIMIT_MAX_REQUESTS,
    RATE_LIMIT_WINDOW_S,
)


def make_request(ip: str = "1.2.3.4", cf_header: str | None = None) -> Mock:
    request = Mock()
    request.client.host = ip
    request.headers = {"cf-connecting-ip": cf_header} if cf_header else {}
    return request


@pytest.fixture(autouse=True)
def clean_buckets():
    _RATE_LIMIT_BUCKETS.clear()
    yield
    _RATE_LIMIT_BUCKETS.clear()


def test_requests_within_budget_pass():
    request = make_request("10.0.0.1")
    for i in range(RATE_LIMIT_MAX_REQUESTS):
        enforce_rate_limit(request, now=float(i))  # no exception


def test_request_over_budget_raises_429():
    request = make_request("10.0.0.2")
    for i in range(RATE_LIMIT_MAX_REQUESTS):
        enforce_rate_limit(request, now=0.0)

    with pytest.raises(HTTPException) as exc_info:
        enforce_rate_limit(request, now=0.0)

    assert exc_info.value.status_code == 429
    assert "Retry-After" in exc_info.value.headers


def test_window_slides_and_recovers():
    request = make_request("10.0.0.3")
    for i in range(RATE_LIMIT_MAX_REQUESTS):
        enforce_rate_limit(request, now=0.0)

    with pytest.raises(HTTPException):
        enforce_rate_limit(request, now=0.0)

    # Past the window: old entries expire, request succeeds again.
    enforce_rate_limit(request, now=RATE_LIMIT_WINDOW_S + 1.0)


def test_clients_are_isolated():
    request_a = make_request("10.0.0.4")
    request_b = make_request("10.0.0.5")

    for i in range(RATE_LIMIT_MAX_REQUESTS):
        enforce_rate_limit(request_a, now=0.0)

    with pytest.raises(HTTPException):
        enforce_rate_limit(request_a, now=0.0)

    # Different client, same instant: unaffected.
    enforce_rate_limit(request_b, now=0.0)


def test_client_supplied_cf_header_is_ignored():
    # Off Cloudflare, CF-Connecting-IP is just a header any caller can set:
    # trusting it would let one client rotate through unlimited budgets.
    request = make_request(ip="10.0.0.6", cf_header="203.0.113.9")
    assert _client_ip(request) == "10.0.0.6"


def test_lambda_request_context_source_ip_used_on_lambda(monkeypatch):
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "chakravyuh-api")
    request = make_request(ip="127.0.0.1")
    request.headers = {"x-amzn-request-context": json.dumps({"http": {"sourceIp": "198.51.100.4"}})}
    assert _client_ip(request) == "198.51.100.4"


def test_lambda_request_context_ignored_off_lambda(monkeypatch):
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
    request = make_request(ip="10.0.0.9")
    request.headers = {"x-amzn-request-context": json.dumps({"http": {"sourceIp": "198.51.100.4"}})}
    assert _client_ip(request) == "10.0.0.9"


class _FakeUpstashResponse:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode()

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def upstash(monkeypatch):
    monkeypatch.setenv("UPSTASH_REDIS_REST_URL", "https://example.upstash.io")
    monkeypatch.setenv("UPSTASH_REDIS_REST_TOKEN", "test-token")
    calls = []

    def install(payload=None, error=None):
        def fake_urlopen(req, timeout):
            calls.append(json.loads(req.data))
            if error is not None:
                raise error
            return _FakeUpstashResponse(payload)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        return calls

    return install


def test_upstash_allows_and_sends_sliding_window_script(upstash):
    calls = upstash({"result": [1, "0"]})
    enforce_rate_limit(make_request("10.1.0.1"), now=1000.0)

    command = calls[0]
    assert command[0] == "EVAL"
    assert command[3] == "chakravyuh:ratelimit:analyze:10.1.0.1"
    assert command[6] == str(RATE_LIMIT_MAX_REQUESTS)
    assert not _RATE_LIMIT_BUCKETS  # the in-process window isn't used


def test_upstash_denial_raises_429_with_retry_after(upstash):
    # Oldest request in the window was 10s ago -> wait the rest of the window.
    upstash({"result": [0, "990.0"]})
    with pytest.raises(HTTPException) as exc_info:
        enforce_rate_limit(make_request("10.1.0.2"), now=1000.0)

    assert exc_info.value.status_code == 429
    assert exc_info.value.headers["Retry-After"] == str(int(RATE_LIMIT_WINDOW_S - 10))


def test_upstash_outage_fails_open(upstash):
    upstash(error=OSError("connection refused"))
    enforce_rate_limit(make_request("10.1.0.3"), now=1000.0)  # no exception


def test_upstash_error_reply_fails_open(upstash):
    upstash({"error": "WRONGPASS invalid password"})
    enforce_rate_limit(make_request("10.1.0.4"), now=1000.0)  # no exception


def test_falls_back_to_client_host_without_cf_header():
    request = make_request(ip="10.0.0.7")
    assert _client_ip(request) == "10.0.0.7"


def test_retry_after_matches_actual_wait_needed():
    """A client that waits exactly Retry-After seconds must be let back in --
    catches the truncate-vs-round-up mismatch between the eviction check
    (>=) and the reported Retry-After (must be a ceiling, not a floor)."""
    request = make_request("10.0.0.8")
    start = 100.0
    for i in range(RATE_LIMIT_MAX_REQUESTS):
        enforce_rate_limit(request, now=start + i * 0.01)  # fills the window fast

    with pytest.raises(HTTPException) as exc_info:
        enforce_rate_limit(request, now=start + 0.2)

    retry_after = float(exc_info.value.headers["Retry-After"])
    enforce_rate_limit(request, now=start + 0.2 + retry_after)  # no exception
