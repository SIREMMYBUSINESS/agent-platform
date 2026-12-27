from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.queue.service import QueueTaskService
from app.services.outreach_submission_gate import (
    OutreachSubmissionsPaused,
    is_outreach_producer_request,
)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/campaigns"),
        ("POST", "/campaigns/123/activate"),
        ("POST", "/campaigns/123/recipients/select"),
        ("POST", "/campaigns/123/messages"),
        ("POST", "/campaigns/messages/123/execute"),
        ("POST", "/campaigns/messages/123/retry"),
        ("POST", "/campaigns/messages/123/reconcile-not-sent"),
        ("POST", "/campaigns/123/enroll"),
        ("POST", "/campaigns/123/trigger"),
        ("POST", "/campaigns/123/replies"),
        ("POST", "/voice/calls"),
        ("POST", "/businesses/biz/conversations/conv/sms"),
        ("POST", "/businesses/biz/vertical-outreach/enroll-overdue"),
    ],
)
def test_known_outreach_producer_routes_are_gated(method, path):
    assert is_outreach_producer_request(method, path)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/campaigns"),
        ("POST", "/campaigns/123/pause"),
        ("POST", "/campaigns/123/archive"),
        ("POST", "/campaigns/messages/123/delivered"),
        ("POST", "/campaigns/messages/123/failed"),
        ("POST", "/voice/calls/turn"),
        ("GET", "/health"),
    ],
)
def test_reads_and_non_submission_callbacks_remain_available(method, path):
    assert not is_outreach_producer_request(method, path)


def test_http_producer_is_rejected_with_retryable_503_when_paused(monkeypatch):
    monkeypatch.setattr(settings, "outreach_submissions_enabled", False)
    response = TestClient(app).post("/campaigns")
    assert response.status_code == 503
    assert response.json() == {"detail": "Outreach submissions are temporarily paused"}
    assert response.headers["Retry-After"] == "300"
    assert response.headers["Cache-Control"] == "no-store"


def test_durable_outreach_enqueue_is_rejected_before_database_access(monkeypatch):
    monkeypatch.setattr(settings, "outreach_submissions_enabled", False)

    def unexpected_database_access():
        raise AssertionError("database must not be accessed while submissions are paused")

    service = QueueTaskService(uow_factory=unexpected_database_access)
    task = SimpleNamespace(domain=SimpleNamespace(value="outreach"))

    with pytest.raises(OutreachSubmissionsPaused):
        service.enqueue(None, task)
