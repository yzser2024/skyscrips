"""Moderation recovery: chunk first, then the replacement model, then give up honestly."""

from __future__ import annotations

import pytest

from wenyi_core.llm.configuration import LLMConfig
from wenyi_core.llm.moderation import (
    OBSERVED_REFUSALS,
    verdict_for_error,
    verdict_for_text,
)
from wenyi_core.llm.moderation_chunking import can_split, join_pieces, split_for_retry
from wenyi_core.llm.operation_names import OPERATION_NAMES
from wenyi_core.llm.router import RoutedLLMClient

REFUSAL = OBSERVED_REFUSALS[0]
LONG = "\u3042" * 5000


class _Provider:
    """Answers by rule and records the size of every request it received."""

    def __init__(self, rule) -> None:
        self.rule = rule
        self.calls: list[int] = []

    def validate_credentials(self) -> None:
        return None

    def generate(self, messages, model, *, json_mode, context) -> str:
        body = messages[-1]["content"]
        self.calls.append(len(body))
        return self.rule(body)


def _client(primary_rule, fallback_rule, *, fallback: bool = True, same_model: bool = False):
    routes: dict[str, dict[str, object]] = {
        op: {"model": "p1/a"} for op in OPERATION_NAMES
    }
    if fallback:
        routes["translation.body"] = {
            "model": "p1/a",
            "moderation_fallback": "p1/a" if same_model else "p2/b",
        }
    config = LLMConfig.model_validate(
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
    client = RoutedLLMClient(config, credentials={"p1": "k1", "p2": "k2"})
    primary = _Provider(primary_rule)
    replacement = _Provider(fallback_rule)
    client._adapters["p1"] = primary
    client._adapters["p2"] = replacement
    events: list[tuple[str, dict]] = []
    client._emit_event = lambda event, **payload: events.append((event, payload))
    return client, primary, replacement, events


def _names(events) -> list[str]:
    return [name for name, _payload in events]


def test_clean_call_uses_one_request() -> None:
    client, primary, replacement, events = _client(lambda b: f"[ok:{len(b)}]", lambda b: "fb")
    result = client.complete([{"role": "user", "content": "x" * 400}], operation="translation.body")
    assert result == "[ok:400]"
    assert len(primary.calls) == 1
    assert not replacement.calls
    assert "llm_moderation_chunking" not in _names(events)


def test_refusal_is_chunked_on_the_same_model() -> None:
    client, primary, replacement, events = _client(
        lambda b: REFUSAL if len(b) > 1500 else f"[p1:{len(b)}]",
        lambda b: f"[p2:{len(b)}]",
    )
    result = client.complete([{"role": "user", "content": LONG}], operation="translation.body")
    names = _names(events)
    assert "llm_moderation_chunking" in names
    assert "llm_moderation_chunked" in names
    assert "llm_moderation_downgraded" in names
    assert not replacement.calls, "chunking should recover without switching model"
    assert result.startswith("[p1:")


def test_downgrade_is_sticky_for_later_calls() -> None:
    client, primary, replacement, _events = _client(
        lambda b: REFUSAL if len(b) > 1500 else f"[p1:{len(b)}]",
        lambda b: f"[p2:{len(b)}]",
    )
    client.complete([{"role": "user", "content": LONG}], operation="translation.body")
    before = len(primary.calls)
    result = client.complete(
        [{"role": "user", "content": "x" * 400}], operation="translation.body"
    )
    assert result == "[p2:400]"
    assert len(primary.calls) == before, "a downgraded route must not retry the primary"
    assert replacement.calls


def test_periodic_probe_returns_to_primary() -> None:
    client, primary, _replacement, events = _client(
        lambda b: f"[p1:{len(b)}]", lambda b: f"[p2:{len(b)}]"
    )
    client._moderation_sticky.add("translation.body")
    client._moderation_since_probe["translation.body"] = 0
    for _ in range(client.MODERATION_PROBE_INTERVAL):
        client.complete([{"role": "user", "content": "x" * 300}], operation="translation.body")
    result = client.complete(
        [{"role": "user", "content": "x" * 300}], operation="translation.body"
    )
    assert result.startswith("[p1:")
    assert "llm_moderation_recovered" in _names(events)


def test_blocked_piece_is_rescued_individually() -> None:
    client, _primary, replacement, events = _client(
        lambda b: REFUSAL if (len(b) > 1500 or "BAD" in b) else f"[p1:{len(b)}]",
        lambda b: f"[p2:{len(b)}]",
    )
    body = "\u3042" * 1000 + "BAD" + "\u3044" * 2000
    result = client.complete([{"role": "user", "content": body}], operation="translation.body")
    names = _names(events)
    assert "llm_moderation_piece_rescued" in names
    assert "[p2:" in result
    assert replacement.calls


def test_exhausted_refusal_is_returned_not_lost() -> None:
    client, _primary, _replacement, events = _client(lambda b: REFUSAL, lambda b: REFUSAL)
    result = client.complete(
        [{"role": "user", "content": "x" * 300}], operation="translation.body"
    )
    assert result == REFUSAL
    assert "llm_moderation_exhausted" in _names(events)


def test_multi_turn_request_is_not_split() -> None:
    client, _primary, _replacement, events = _client(lambda b: REFUSAL, lambda b: REFUSAL)
    result = client.complete(
        [
            {"role": "user", "content": "x" * 3000},
            {"role": "assistant", "content": "y"},
            {"role": "user", "content": "x" * 3000},
        ],
        operation="translation.body",
    )
    assert result == REFUSAL
    assert "llm_moderation_chunking" not in _names(events)


@pytest.mark.parametrize("text", OBSERVED_REFUSALS)
def test_observed_refusals_are_detected(text: str) -> None:
    assert verdict_for_text(text).detected


@pytest.mark.parametrize(
    "text",
    [
        "\u8fd9\u4e00\u6bb5\u7684\u654f\u611f\u5185\u5bb9\u8f83\u591a\uff0c\u5efa\u8bae\u8c03\u6574\u7528\u8bcd\u3002",
        "\u7cfb\u7edf\u68c0\u6d4b\u5230\u7684\u65f6\u95f4\u662f\u5341\u70b9\u3002",
        "\u62b1\u6b49\uff0c\u6211\u542c\u4e0d\u592a\u6e05\u695a\u3002",
        "\u8bd1\u6587\u3002" * 60,
    ],
)
def test_legitimate_answers_are_not_flagged(text: str) -> None:
    assert not verdict_for_text(text).detected


@pytest.mark.parametrize(
    "code,expected", [(400, True), (403, True), (451, True), (500, False), (429, False)]
)
def test_interface_verdict_statuses(code: int, expected: bool) -> None:
    class _StatusError(Exception):
        def __init__(self) -> None:
            self.status_code = code

    assert verdict_for_error(_StatusError()).detected is expected


def test_chunking_is_lossless() -> None:
    text = "\u7b2c\u4e00\u53e5\u3002\u7b2c\u4e8c\u53e5\u3002" * 200
    pieces = split_for_retry(text, 800)
    assert len(pieces) > 1
    assert join_pieces(pieces) == text
    assert all(len(piece) <= 1600 for piece in pieces)


def test_can_split_respects_the_floor() -> None:
    assert not can_split("x" * 100)
    assert can_split("x" * 500)


def test_join_pieces_trims_only_the_outer_edges() -> None:
    """Inner spacing belongs to the text: two English sentences must keep their space."""
    assert join_pieces(["A. ", "B."]) == "A. B."
    assert join_pieces(["  A. ", " B. "]) == "A.  B."
    assert join_pieces(["single"]) == "single"
    assert join_pieces([]) == ""


def test_a_failed_piece_does_not_discard_the_others() -> None:
    """Every piece is attempted; the split is reported rather than abandoned silently."""
    body = "\u3042" * 1100 + "BAD" + "\u3044" * 2500
    client, _primary, _replacement, events = _client(
        lambda b: REFUSAL if (len(b) > 4000 or "BAD" in b) else f"[p1:{len(b)}]",
        lambda b: REFUSAL if "BAD" in b else f"[p2:{len(b)}]",
    )
    client.complete([{"role": "user", "content": body}], operation="translation.body")
    names = _names(events)
    assert "llm_moderation_chunk_partial" in names
    attempted = sum(1 for name in names if name == "llm_request_scheduled")
    assert attempted >= 4, f"only {attempted} requests were attempted"


def test_rescue_is_skipped_when_it_targets_the_same_model() -> None:
    """A replacement with the same inference identity would refuse identically."""
    client, _primary, _replacement, events = _client(
        lambda b: REFUSAL, lambda b: REFUSAL, same_model=True
    )
    client.complete([{"role": "user", "content": LONG}], operation="translation.body")
    assert "llm_moderation_piece_rescued" not in _names(events)
