"""CRM client retry, paging and batching behaviour against scripted HTTP responses."""
import httpx
import pytest

from crmsync.crm_client import CRMClient, CRMError


def scripted(responses):
    calls = []

    def handler(request: httpx.Request):
        calls.append(request)
        status, body, headers = responses[min(len(calls) - 1, len(responses) - 1)]
        return httpx.Response(status, json=body, headers=headers or {})

    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://crm"), calls


def make_client(responses, **kwargs):
    http, calls = scripted(responses)
    sleeps = []
    return CRMClient(http, "k", backoff_seconds=0.5, sleep=sleeps.append, **kwargs), calls, sleeps


def test_retries_server_errors_then_succeeds():
    client, calls, sleeps = make_client([(503, {}, None), (502, {}, None), (200, {"data": []}, None)])
    assert client.request("GET", "/x") == {"data": []}
    assert len(calls) == 3 and len(sleeps) == 2
    assert sleeps[1] > sleeps[0]  # exponential backoff


def test_honours_retry_after_on_429():
    client, _, sleeps = make_client([(429, {}, {"Retry-After": "3"}), (200, {"ok": True}, None)])
    client.request("GET", "/x")
    assert sleeps == [3.0]


def test_client_errors_are_not_retried():
    client, calls, _ = make_client([(422, {"detail": "bad owner"}, None)])
    with pytest.raises(CRMError) as exc:
        client.request("POST", "/x", json={})
    assert exc.value.status == 422 and len(calls) == 1


def test_gives_up_after_max_retries():
    client, calls, _ = make_client([(503, {}, None)], max_retries=2)
    with pytest.raises(CRMError, match="after 2 retries"):
        client.request("GET", "/x")
    assert len(calls) == 3


def test_sends_api_key_and_pages_until_short_page():
    pages = [(200, {"data": [{"id": i} for i in range(100)]}, None), (200, {"data": [{"id": 100}]}, None)]
    client, calls, _ = make_client(pages)
    assert len(client.list_accounts()) == 101
    assert [c.url.params["skip"] for c in calls] == ["0", "100"]
    assert calls[0].headers["X-API-Key"] == "k"


def test_batch_limits_are_enforced_client_side():
    client, calls, _ = make_client([(200, {}, None)])
    with pytest.raises(ValueError):
        client.create_accounts([{}] * 101, idempotency_key="x")
    with pytest.raises(ValueError):
        client.update_accounts([{}] * 101)
    assert not calls
