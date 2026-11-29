"""Клієнт OpenRouter повторює запит на тимчасових збоях (у живому демо мережа не ідеальна)."""
from __future__ import annotations

import json

import httpx
import pytest

from verifier.llm import TIERS, ModelCallError, OpenRouterClient

OK = {"model": "deepseek", "usage": {"cost": 0.0001, "prompt_tokens": 10, "completion_tokens": 5},
      "choices": [{"message": {"content": '{"fields": {"a": 1}}'}, "logprobs": {"content": []}}]}


def client(responses):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        r = responses[min(len(calls) - 1, len(responses) - 1)]
        return r if isinstance(r, httpx.Response) else httpx.Response(200, json=r)

    c = OpenRouterClient(api_key="test", transport=httpx.MockTransport(handler), backoff=0)
    return c, calls


def test_retries_on_server_error_then_succeeds():
    c, calls = client([httpx.Response(502, text="bad gateway"), OK])
    r = c.complete(TIERS[0], "s", "u", [], {})
    assert r.data == {"fields": {"a": 1}} and len(calls) == 2


def test_retries_on_broken_json_from_model():
    broken = json.loads(json.dumps(OK))
    broken["choices"][0]["message"]["content"] = '{"fields": {"a": '
    c, _calls = client([broken, OK])
    assert c.complete(TIERS[0], "s", "u", [], {}).data["fields"]["a"] == 1


def test_gives_up_with_readable_error_after_retries():
    c, calls = client([httpx.Response(503, text="overloaded")])
    with pytest.raises(ModelCallError, match="503"):
        c.complete(TIERS[0], "s", "u", [], {})
    assert len(calls) == 3


def test_client_error_is_not_retried():
    c, calls = client([httpx.Response(401, text="bad key")])
    with pytest.raises(ModelCallError, match="401"):
        c.complete(TIERS[0], "s", "u", [], {})
    assert len(calls) == 1


def test_cost_of_failed_attempts_is_counted():
    broken = json.loads(json.dumps(OK))
    broken["choices"][0]["message"]["content"] = '{"fields": '
    broken["usage"]["cost"] = 0.0002
    c, _ = client([broken, OK])
    assert c.complete(TIERS[0], "s", "u", [], {}).cost_usd == pytest.approx(0.0003)
