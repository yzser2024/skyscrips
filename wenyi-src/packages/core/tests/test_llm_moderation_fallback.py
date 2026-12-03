"""Moderation refusal must switch to the configured fallback model exactly once."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from wenyi_core.llm.configuration import LLMConfig
from wenyi_core.llm.moderation import OBSERVED_REFUSALS, verdict_for_text
from wenyi_core.llm.operation_names import OPERATION_NAMES
from wenyi_core.llm.router import RoutedLLMClient

REFUSAL = OBSERVED_REFUSALS[0]


def _config(*, moderation_fallback: bool) -> LLMConfig:
    routes: dict[str, dict[str, object]] = {
        operation: {"model": "p1/a"} for operation in OPERATION_NAMES
    }
    if moderation_fallback:
        routes["synopsis.chapter"] = {
            "model": "p1/a",
            "moderation_fallback": "p2/b",
        }
    return LLMConfig.model_validate(
        {
            "providers": {
                "p1": {
                    "kind": "openai-compatible",
                    "base_url": "http://127.0.0.1:1/v1",
                    "api_key_env": "K1",
                },
                "p2": {
                    "kind": "openai-compatible",
                    "base_url": "http://127.0.0.1:1/v1",
                    "api_key_env": "K2",
                },
            },
            "models": {"p1/a": {}, "p2/b": {}},
            "routes": routes,
        }
    )


class _Adapter:
    def __init__(self, action) -> None:
        self.action = action

    def validate_credentials(self) -> None:
        return None

    def generate(self, messages, model, *, json_mode, context) -> str:
        if isinstance(self.action, Exception):
            raise self.action
        return self.action


class _Transient503(Exception):
    """Carries a retryable status so the router advances to the next route."""

    status_code = 503


def _client(primary, fallback, *, moderation_fallback: bool = True, route=None):
    events: list[tuple[str, dict]] = []

    routes: dict[str, dict[str, object]] = {
        operation: {"model": "p1/a"} for operation in OPERATION_NAMES
    }
    routes["synopsis.chapter"] = route or (
        {"model": "p1/a", "moderation_fallback": "p2/b"}
        if moderation_fallback
        else {"model": "p1/a"}
    )
    config = LLMConfig.model_validate(
        {
            "providers": {
                name: {
                    "kind": "openai-compatible",
                    "base_url": "http://127.0.0.1:1/v1",
                    "api_key_env": f"K{name}",
                }
                for name in ("p1", "p2", "p3")
            },
            "models": {"p1/a": {}, "p2/b": {}, "p3/c": {}},
            "routes": routes,
        }
    )
    client = RoutedLLMClient(config, credentials={"p1": "k1", "p2": "k2", "p3": "k3"})
    client._adapters["p1"] = _Adapter(primary)
    client._adapters["p2"] = _Adapter(fallback)
    client._adapters["p3"] = _Adapter("三号未使用")
    client._emit_event = lambda event, **payload: events.append((event, payload))
    return client, events


def test_refusal_switches_to_moderation_fallback() -> None:
    client, events = _client(REFUSAL, "正常译文。")
    result = client.complete([{"role": "user", "content": "x"}], operation="synopsis.chapter")
    assert result == "正常译文。"
    names = [name for name, _payload in events]
    assert "llm_moderation_refused" in names
    assert "llm_moderation_failover" in names


def test_normal_answer_does_not_switch() -> None:
    client, events = _client("普通译文。", "不该用到")
    result = client.complete([{"role": "user", "content": "x"}], operation="synopsis.chapter")
    assert result == "普通译文。"
    assert "llm_moderation_failover" not in [name for name, _payload in events]


def test_refusal_without_fallback_is_returned_not_lost() -> None:
    client, _events = _client(REFUSAL, "不该用到", moderation_fallback=False)
    result = client.complete([{"role": "user", "content": "x"}], operation="synopsis.chapter")
    assert result == REFUSAL


def test_route_without_option_is_unaffected() -> None:
    client, _events = _client(REFUSAL, "不该用到")
    result = client.complete([{"role": "user", "content": "x"}], operation="translation.body")
    assert result == REFUSAL


@pytest.mark.parametrize("text", OBSERVED_REFUSALS)
def test_observed_refusals_are_detected(text: str) -> None:
    assert verdict_for_text(text).detected


@pytest.mark.parametrize(
    "text",
    [
        "这一周我满脑子想的都是莲子的裸体，街上到处都是色情内容。",
        "「你想看的话，我可以让你看。」他说。",
        "这是译文。" * 40,
        "抱歉，我听不太清楚。",
    ],
)
def test_legitimate_answers_are_not_flagged(text: str) -> None:
    assert not verdict_for_text(text).detected


def test_refusal_at_a_fallback_position_still_reaches_moderation() -> None:
    """A refusal on a non-primary route must also switch; the same upstream refuses there."""
    client, events = _client(
        _Transient503("overloaded"),
        "替补译文。",
        route={
            "model": "p1/a",
            "fallbacks": ["p3/c"],
            "moderation_fallback": "p2/b",
        },
    )
    # p3 must answer with the refusal so position 1 is the one that gets refused.
    client._adapters["p3"] = _Adapter(REFUSAL)
    result = client.complete([{"role": "user", "content": "x"}], operation="synopsis.chapter")
    assert result == "替补译文。"
    names = [name for name, _payload in events]
    assert "llm_model_failover" in names
    assert "llm_moderation_failover" in names


@pytest.mark.parametrize(
    "text",
    [
        "这一段的敏感内容较多，建议调整用词。",
        "原文含敏感内容，请人工确认。",
        "系统检测到的时间是十点。",
    ],
)
def test_partial_fragments_alone_are_not_refusals(text: str) -> None:
    """One weak fragment is ordinary prose; a refusal stacks several."""
    assert not verdict_for_text(text).detected


@pytest.mark.parametrize(
    "code,expected",
    [(400, True), (403, True), (451, True), (500, False), (429, False)],
)
def test_interface_verdict_statuses(code: int, expected: bool) -> None:
    from wenyi_core.llm.moderation import verdict_for_error

    class _StatusError(Exception):
        def __init__(self) -> None:
            self.status_code = code

    assert verdict_for_error(_StatusError()).detected is expected


def test_interface_verdict_reads_httpx_response_status() -> None:
    from wenyi_core.llm.moderation import verdict_for_error

    class _Response:
        status_code = 403

    class _HttpxStyle(Exception):
        response = _Response()

    assert verdict_for_error(_HttpxStyle()).detected
