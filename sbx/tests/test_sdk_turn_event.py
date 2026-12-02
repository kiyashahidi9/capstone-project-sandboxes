"""Sandbox.record_turn_event tells the API where an outside agent's turn is."""

import httpx

from sdk.sandbox import Sandbox


SANDBOX_ID = "sbx_" + "a" * 32


def capture_requests(monkeypatch, seq: int) -> list[dict]:
    """Swaps httpx.request for a fake that remembers each call and answers with seq."""
    calls: list[dict] = []

    def fake_request(method: str, url: str, **kwargs) -> httpx.Response:
        calls.append({"method": method, "url": url, **kwargs})
        return httpx.Response(201, json={"seq": seq})

    monkeypatch.setattr(httpx, "request", fake_request)
    return calls


def test_record_turn_event_posts_the_type_and_text(monkeypatch) -> None:
    calls = capture_requests(monkeypatch, seq=7)
    sandbox = Sandbox(SANDBOX_ID, api="http://api", token="key")

    seq = sandbox.record_turn_event("question", "Allow npm install?")

    assert seq == 7
    assert calls[0]["method"] == "POST"
    assert calls[0]["url"] == f"http://api/sandboxes/{SANDBOX_ID}/events"
    assert calls[0]["json"] == {"type": "question", "text": "Allow npm install?"}
    assert calls[0]["headers"] == {"Authorization": "Bearer key"}
