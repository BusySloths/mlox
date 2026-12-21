"""Keep startup retries separate from authentication outcomes."""
import pytest
import requests

from tests.integration.test_service_catalog_apps import _jitsi_bosh_session


def response(status, content):
    result = requests.Response()
    result.status_code = status
    result._content = content.encode()
    return result


def test_bosh_waits_for_signaling_even_when_web_is_already_available(monkeypatch):
    replies = iter([
        response(502, "Bad Gateway"),
        response(200, "<body xmlns='http://jabber.org/protocol/httpbind' sid='ready'/>"),
    ])
    calls = []
    monkeypatch.setattr("tests.integration.test_service_catalog_apps.time.sleep", lambda _: None)

    def post(url, **kwargs):
        calls.append(kwargs["data"])
        return next(replies)

    monkeypatch.setattr(requests, "post", post)
    sid, _ = _jitsi_bosh_session("https://example.org/http-bind", "meet.jitsi")
    assert sid == "ready"
    assert len(calls) == 2
    assert calls[0] == calls[1]


def test_bosh_does_not_retry_permanent_http_authorization_errors(monkeypatch):
    calls = []

    def post(*args, **kwargs):
        calls.append(True)
        return response(403, "Forbidden")

    monkeypatch.setattr(requests, "post", post)
    with pytest.raises(requests.HTTPError):
        _jitsi_bosh_session("https://example.org/http-bind", "meet.jitsi")
    assert len(calls) == 1
