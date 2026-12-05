"""Route registered operations through reusable adapters and one usage ledger."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import asdict, replace
from threading import Lock
from typing import Any
from uuid import uuid4

from .base import LLMClient, Messages
from .configuration import LLMConfig
from .credentials import CredentialRedactor, validate_credential
from .errors import describe_provider_failure
from .limits import RequestLimits, RequestStopped
from .moderation import status_of, verdict_for_error, verdict_for_text
from .moderation_chunking import can_split, join_pieces, split_for_retry
from .throttle import AdaptiveConcurrency
from .operations import require_operation
from .registry import provider_spec
from .retrying import is_retryable_provider_error, safe_provider_error
from .routing import ResolvedRoute, model_route, operation_route, resolve_routes
from .transport import ProviderAdapter, RequestContext
from .usage import UsageSample


def verdict_status(error: BaseException) -> int | None:
    """The HTTP status behind a refusal, for the event log only."""
    return status_of(error)


class _ModerationRefused(Exception):
    """Carries a refusal from _complete() back to complete() as control flow.

    Not a failure: the caller has a recovery path. It stays an Exception subclass so the
    BaseException used by the request limiter keeps propagating untouched.
    """

    def __init__(self, status: int | None, stage: str) -> None:
        super().__init__("moderation refused")
        self.status = status
        self.stage = stage


class RoutedLLMClient(LLMClient):
    """Freeze one routing plan per invocation; adapters never own cumulative usage."""

    def __init__(
        self,
        config: LLMConfig,
        *,
        credentials: Mapping[str, str | None] | None = None,
        adapters: Mapping[str, ProviderAdapter] | None = None,
        custom_steps_like: str | None = None,
        pipeline_config: Any | None = None,) -> None:
        """Route registered operations; unregistered ones are errors unless
        ``custom_steps_like`` names the operation whose model serves a caller's own steps.
        ``adapters`` supplies connections that configuration alone cannot construct.
        """
        super().__init__()
        self._custom_steps_like = custom_steps_like
        self.config = LLMConfig.model_validate(config.model_dump())
        self._credentials = dict(credentials) if credentials is not None else None
        self._redact = None
        if self._credentials is not None:
            for secret in self._credentials.values():
                validate_credential(secret)
            self._redact = CredentialRedactor(self._credentials.values())
        self.routes = resolve_routes(self.config)
        self.limits = RequestLimits(self.config)
        # Shared width across every concurrent caller of this client: the relay throttles
        # by total in-flight requests, not by operation.
        # The widths live on PipelineConfig, which LLMConfig does not carry: reading them off
        # self.config silently yielded None and pinned the gate to the defaults. A missing field
        # must fall back to its default too, not become None, or the first request raises
        # TypeError when the controller compares an int with None.
        def gate_value(name, default):
            if pipeline_config is None:
                return default
            value = getattr(pipeline_config, name, None)
            return default if value is None else value

        self.throttle = AdaptiveConcurrency(
            normal=gate_value("concurrency_limit", 3),
            throttled=gate_value("concurrency_throttled", 2),
            hold_seconds=float(gate_value("throttle_hold_seconds", 300)),
        )
        self._moderation_lock = Lock()
        self._moderation_sticky: set[str] = set()
        self._moderation_since_probe: dict[str, int] = {}
        self._adapters: dict[str, ProviderAdapter] = dict(adapters or {})
        self._adapter_lock = Lock()

    def _log_event_sink_error(self, event: str) -> None:
        if self._redact is None:
            super()._log_event_sink_error(event)
        else:
            # The active exception context may still hold the raw provider failure.
            logging.getLogger(__name__).error("Failed to write LLM event: %s", event)

    def adapter(self, connection: str) -> ProviderAdapter:
        with self._adapter_lock:
            if connection not in self._adapters:
                cfg = self.config.providers[connection]
                adapter_type = provider_spec(cfg.kind).adapter_type()
                self._adapters[connection] = (
                    adapter_type(cfg)
                    if self._credentials is None
                    else adapter_type(cfg, credentials=(self._credentials.get(connection),))
                )
            return self._adapters[connection]

    def validate_credentials(self, operations: Iterable[str] | None = None) -> None:
        connections: set[str] = set()
        for operation in self.routes if operations is None else operations:
            require_operation(operation)
            route = self.routes[operation]
            connections.add(route.provider)
            self._validate_token_reservation(route)
            for profile in route.fallbacks:
                fallback = model_route(self.config, operation, profile, origin="fallback")
                connections.add(fallback.provider)
                self._validate_token_reservation(fallback)
        for connection in sorted(connections):
            self.adapter(connection).validate_credentials()

    def cancel(self) -> None:
        self.limits.cancel()

    def model_names(self) -> dict[str, str]:
        """Return the ``connection/model`` behind each identity in the usage summary."""
        operation = next(iter(self.routes))
        return {
            model_route(self.config, operation, name, origin="name").model_identity: name
            for name in self.config.models
        }

    def probe_profiles(
        self, profiles: Iterable[str] | None = None, *, timeout: float | None = None
    ) -> list:
        """Send live probes using this invocation's frozen configuration and credentials."""
        from .connectivity import DEFAULT_PROBE_TIMEOUT, probe_profiles

        return probe_profiles(
            self.config,
            profiles,
            credentials=self._credentials,
            timeout=DEFAULT_PROBE_TIMEOUT if timeout is None else timeout,
        )

    def request_snapshot(self, operation: str) -> dict[str, Any]:
        """Describe this client's effective routes without reading credentials or emitting events."""
        require_operation(operation)
        primary = self.routes[operation]
        routes = [
            primary,
            *(
                model_route(self.config, operation, profile, origin="explicit fallback")
                for profile in primary.fallbacks
            ),
        ]
        connections = {}
        protocols = {}
        for route in routes:
            connection = self.config.providers[route.provider]
            adapter = provider_spec(route.provider_kind).adapter_type()
            metadata = connection.model_dump(mode="json")
            metadata["base_url"] = route.endpoint
            metadata["api_key_env"] = connection.api_key_env or adapter.default_api_key_env
            connections[route.provider] = metadata
            protocols[route.provider] = adapter.protocol_version
        return {
            "operation": operation,
            "primary": primary.describe(),
            "fallbacks": [route.describe() for route in routes[1:]],
            "connections": connections,
            "adapter_protocols": protocols,
        }

    def complete(
        self,
        messages: Messages,
        *,
        operation: str,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> str:
        if self._custom_steps_like is not None and operation not in self.routes:
            # A caller's own label: same model, its own line in the usage report.
            route = (
                self.routes[self._custom_steps_like]
                if max_tokens is None
                else operation_route(self.config, self._custom_steps_like, output_hint=max_tokens)
            )
            primary = replace(route, operation=operation, origin="custom step", fallbacks=())
            # A custom label has no route configuration of its own, so borrow the source
            # operation's moderation setting; otherwise a refusal here would surface as a
            # private exception instead of being recovered.
            try:
                result = self._complete(
                    messages, primary, json_mode=json_mode, max_tokens=max_tokens
                )
            except _ModerationRefused:
                recovered = self._chunked(
                    messages, primary, json_mode=json_mode, max_tokens=max_tokens
                )
                if recovered is not None:
                    return recovered
                borrowed = self._custom_steps_like or "translation.body"
                try:
                    answer = self._on_moderation(
                        messages, borrowed, json_mode=json_mode, max_tokens=max_tokens
                    )
                except _ModerationRefused as refusal:
                    raise self._public_refusal(refusal, primary) from None
                if not verdict_for_text(answer).detected:
                    return answer
                raise self._public_refusal(None, primary)
            if not verdict_for_text(result).detected:
                return result
            recovered = self._chunked(
                messages, primary, json_mode=json_mode, max_tokens=max_tokens
            )
            if recovered is not None:
                return recovered
            borrowed = self._custom_steps_like or "translation.body"
            answer = self._on_moderation(
                messages, borrowed, json_mode=json_mode, max_tokens=max_tokens
            )
            if not verdict_for_text(answer).detected:
                return answer
            self._emit_event("llm_moderation_exhausted", operation=operation)
            raise self._public_refusal(None, primary)
        require_operation(operation)
        primary = self.routes[operation]
        route_config = self.config.routes[operation]

        # A refusal earlier in this run means this book will be refused again, so start on
        # the moderation route instead of spending a request per paragraph to find out.
        if route_config.moderation_fallback and self._is_downgraded(operation):
            if self._claim_probe_slot(operation):
                answer = self._complete(
                    messages, primary, json_mode=json_mode, max_tokens=max_tokens
                )
                if not verdict_for_text(answer).detected:
                    self._clear_downgrade(operation)
                    self._emit_event("llm_moderation_recovered", operation=operation)
                    return answer
                return self._on_moderation(
                    messages, operation, json_mode=json_mode, max_tokens=max_tokens
                )
            return self._on_moderation(
                messages, operation, json_mode=json_mode, max_tokens=max_tokens
            )

        try:
            result = self._complete(
                messages, primary, json_mode=json_mode, max_tokens=max_tokens
            )
        except _ModerationRefused:
            recovered = self._chunked(
                messages, primary, json_mode=json_mode, max_tokens=max_tokens
            )
            if recovered is not None:
                self._downgrade(operation, route_config)
                return recovered
            try:
                answer = self._on_moderation(
                    messages, operation, json_mode=json_mode, max_tokens=max_tokens
                )
            except _ModerationRefused as refusal:
                self._emit_event("llm_moderation_exhausted", operation=operation)
                raise self._public_refusal(refusal, primary) from None
            if not verdict_for_text(answer).detected:
                self._downgrade(operation, route_config)
                return answer
            self._emit_event("llm_moderation_exhausted", operation=operation)
            raise self._public_refusal(None, primary)

        if not verdict_for_text(result).detected:
            return result

        # Layer 1: resend in sentence-aligned pieces on the same model.
        recovered = self._chunked(
            messages, primary, json_mode=json_mode, max_tokens=max_tokens
        )
        if recovered is not None:
            self._downgrade(operation, route_config)
            return recovered

        # Layer 2: the same request on the moderation model.
        answer = self._on_moderation(
            messages, operation, json_mode=json_mode, max_tokens=max_tokens
        )
        if not verdict_for_text(answer).detected:
            self._downgrade(operation, route_config)
            return answer

        # Layer 3: nothing worked. Raise rather than return the refusal: the caller stores
        # whatever it receives as the paragraph's translation, and a refusal saved as text
        # would be far worse than a paragraph left untranslated and resumed later.
        self._emit_event("llm_moderation_exhausted", operation=operation)
        raise self._public_refusal(None, primary)

    def _is_downgraded(self, operation: str) -> bool:
        with self._moderation_lock:
            return operation in self._moderation_sticky

    def _claim_probe_slot(self, operation: str) -> bool:
        """True when this call should probe the primary instead of the replacement."""
        with self._moderation_lock:
            count = self._moderation_since_probe.get(operation, 0) + 1
            if count < self.MODERATION_PROBE_INTERVAL:
                self._moderation_since_probe[operation] = count
                return False
            self._moderation_since_probe[operation] = 0
            return True

    def _clear_downgrade(self, operation: str) -> None:
        with self._moderation_lock:
            self._moderation_sticky.discard(operation)
            self._moderation_since_probe.pop(operation, None)

    def _downgrade(self, operation: str, route_config) -> None:
        if not route_config.moderation_fallback:
            return
        with self._moderation_lock:
            already = operation in self._moderation_sticky
            self._moderation_sticky.add(operation)
            self._moderation_since_probe[operation] = 0
        if not already:
            self._emit_event("llm_moderation_downgraded", operation=operation)

    def _throttle_hint(self, status: int | None) -> None:
        """Note a capacity failure from the retry layer.

        The adapter retries 429/5xx internally, so without this the controller would only see the
        failure after the budget was spent, which is precisely when reducing width no longer helps.
        """
        if status in (429, 502, 503, 504):
            changed = self.throttle.report_throttled()
            self._emit_event(
                "llm_throttled",
                status_code=status,
                width=self.throttle.width,
                reduced=changed,
                source="retry",
            )

    def _public_refusal(self, refusal, route: ResolvedRoute) -> Exception:
        """Convert the internal sentinel into the error a caller already handles."""
        from .retrying import ProviderRequestError

        return ProviderRequestError(
            provider=route.provider_kind,
            operation=route.operation,
            error_type="moderation_refused",
            status_code=getattr(refusal, "status", None),
            reason="the provider refused this request for content reasons",
            resumable=False,
        )

    def _on_moderation(
        self,
        messages: Messages,
        operation: str,
        *,
        json_mode: bool,
        max_tokens: int | None,
    ) -> str:
        """Run the call on the moderation model only, with chunking as a second chance."""
        route_config = self.config.routes[operation]
        if not route_config.moderation_fallback:
            return self._complete(
                messages, self.routes[operation], json_mode=json_mode, max_tokens=max_tokens
            )
        route = model_route(
            self.config,
            operation,
            route_config.moderation_fallback,
            origin="moderation fallback",
            output_hint=max_tokens,
        )
        try:
            answer = self._complete(
                messages, route, json_mode=json_mode, max_tokens=max_tokens
            )
        except _ModerationRefused:
            chunked = self._chunked(
                messages, route, json_mode=json_mode, max_tokens=max_tokens
            )
            if chunked is not None:
                return chunked
            raise
        if verdict_for_text(answer).detected:
            chunked = self._chunked(
                messages, route, json_mode=json_mode, max_tokens=max_tokens
            )
            if chunked is not None:
                return chunked
        return answer

    def _chunked(
        self,
        messages: Messages,
        route: ResolvedRoute,
        *,
        json_mode: bool,
        max_tokens: int | None,
    ) -> str | None:
        """Retry a refused call as sentence-aligned pieces, or None when not applicable."""
        if json_mode:
            return None
        positions = [
            index for index, message in enumerate(messages) if message.get("role") == "user"
        ]
        if len(positions) != 1:
            return None
        position = positions[0]
        body = str(messages[position].get("content") or "")
        if not can_split(body):
            return None
        pieces = split_for_retry(body, self.MODERATION_CHUNK_CHARS)
        if len(pieces) < 2:
            return None

        self._emit_event(
            "llm_moderation_chunking",
            operation=route.operation,
            pieces=len(pieces),
            chars=len(body),
            profile=route.profile,
        )
        answers: list[str] = []
        failed: list[int] = []
        for index, piece in enumerate(pieces):
            single = [dict(message) for message in messages]
            single[position] = {**single[position], "content": piece}
            stage = ""
            evidence = ""
            try:
                answer = self._complete(
                    single, route, json_mode=json_mode, max_tokens=max_tokens
                )
            except _ModerationRefused:
                stage, evidence = "interface", "status"
            else:
                verdict = verdict_for_text(answer)
                if not verdict.detected:
                    answers.append(answer)
                    continue
                stage, evidence = verdict.stage, verdict.evidence

            self._emit_event(
                "llm_moderation_chunk_blocked",
                operation=route.operation,
                piece=index,
                stage=stage,
                evidence=evidence,
            )
            rescued = self._rescue_piece(
                single,
                route.operation,
                index,
                json_mode=json_mode,
                max_tokens=max_tokens,
                current=route,
            )
            if rescued is None:
                failed.append(index)
                answers.append("")
                continue
            answers.append(rescued)

        if failed:
            self._emit_event(
                "llm_moderation_chunk_partial",
                operation=route.operation,
                pieces=len(pieces),
                failed=len(failed),
                failed_pieces=failed[:20],
            )
            return None

        self._emit_event(
            "llm_moderation_chunked", operation=route.operation, pieces=len(pieces)
        )
        return join_pieces(answers)

    def _rescue_piece(
        self,
        messages: Messages,
        operation: str,
        index: int,
        *,
        json_mode: bool,
        max_tokens: int | None,
        current: ResolvedRoute | None = None,
    ) -> str | None:
        """Send one refused piece to the moderation model; None when unavailable or refused."""
        route_config = self.config.routes[operation]
        if not route_config.moderation_fallback:
            return None
        route = model_route(
            self.config,
            operation,
            route_config.moderation_fallback,
            origin="moderation fallback",
            output_hint=max_tokens,
        )
        if current is not None and route.fingerprint == current.fingerprint:
            # Same inference identity as the route that just refused: it would refuse again.
            return None
        try:
            answer = self._complete(
                messages, route, json_mode=json_mode, max_tokens=max_tokens
            )
        except _ModerationRefused:
            return None
        if verdict_for_text(answer).detected:
            return None
        self._emit_event(
            "llm_moderation_piece_rescued", operation=operation, piece=index
        )
        return answer

    MODERATION_CHUNK_CHARS = 1200
    MODERATION_PROBE_INTERVAL = 8

    def _complete(
        self,
        messages: Messages,
        primary: ResolvedRoute,
        *,
        json_mode: bool,
        max_tokens: int | None = None,
    ) -> str:
        operation = primary.operation
        if max_tokens is not None:
            primary = operation_route(self.config, operation, output_hint=max_tokens)
        routes = [
            primary,
            *(
                model_route(
                    self.config,
                    operation,
                    profile,
                    origin="explicit fallback",
                    output_hint=max_tokens,
                )
                for profile in primary.fallbacks
            ),
        ]
        call_id = uuid4().hex
        attempt_number = 0
        for position, route in enumerate(routes):
            self.limits.check()
            metadata = {
                "call_id": call_id,
                "operation": operation,
                "stage": operation,
                "profile": route.profile,
                "connection": route.provider,
                "provider": route.provider_kind,
                "model": route.model,
                "inference_fingerprint": route.fingerprint,
                "max_output_tokens": route.max_output_tokens,
                "adapter_protocol": (
                    provider_spec(route.provider_kind).adapter_type().protocol_version
                ),
            }

            def emit(event: str, **payload) -> None:
                data = {**metadata, "attempt": attempt_number, **payload}
                if self._redact is not None:
                    data = {
                        key: self._redact(value) if isinstance(value, str) else value
                        for key, value in data.items()
                    }
                self._emit_event(event, **data)

            emit("llm_request_scheduled")
            active_reservation = None

            def record(sample: UsageSample | None) -> None:
                if sample is not None and active_reservation is not None:
                    active_reservation.actual_tokens = sample.total_tokens
                self.usage.record(
                    "direct",  # Schema v3 ledgers retain the historical attribution bucket.
                    sample,
                    operation,
                    provider=route.provider_identity,
                    model=route.model_identity,
                    labels={
                        route.provider_identity: f"{route.provider_kind} {route.endpoint or ''}".strip(),
                        route.model_identity: f"{route.provider_kind} / {route.model}",
                    },
                )
                if sample is not None:
                    emit("llm_usage", **asdict(sample))

            @contextmanager
            def attempt_scope():
                nonlocal active_reservation, attempt_number
                self._validate_token_reservation(route)
                payload = len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))
                divisor = self.config.budget.token_estimate_divisor
                estimate = int(payload / divisor) + 256 + (route.max_output_tokens or 0)
                # Reserve the connection slot first, then the shared width: a global permit
                # held while queueing for one provider would consume width another provider
                # needs, and with a low per-connection limit that stalls the whole client.
                with self.limits.attempt(route.provider, estimate, emit) as reservation:
                    active_reservation = reservation
                    held = self.throttle.acquire(self.limits.cancelled)
                    try:
                        if not held:
                            self.limits.check()
                            raise RequestStopped(
                                "Model request cancelled while waiting for a slot"
                            )
                        attempt_number += 1
                        emit(
                            "llm_request_started",
                            estimated_tokens=estimate,
                            concurrency_width=self.throttle.width,
                        )
                        yield
                    finally:
                        if held:
                            self.throttle.release()
                        active_reservation = None

            context = RequestContext(
                operation,
                route.profile,
                route.max_output_tokens,
                emit,
                record,
                attempt_scope,
                self.limits.wait_for_retry,
                self._redact,
                self.limits.cancelled.is_set,
                throttle_hint=self._throttle_hint,
            )
            safe_error = None
            try:
                result = self.adapter(route.provider).generate(
                    [dict(message) for message in messages],
                    route.request_model(),
                    json_mode=json_mode,
                    context=context,
                )
            except Exception as error:
                emit(
                    "llm_request_failed",
                    error_type=type(error).__name__,
                    **describe_provider_failure(error).log_fields(),
                )
                # 503/429 is capacity, not content: shrink the window instead of changing
                # model, and never treat it as a moderation refusal.
                if status_of(error) in (429, 502, 503, 504):
                    changed = self.throttle.report_throttled()
                    emit(
                        "llm_throttled",
                        status_code=status_of(error),
                        width=self.throttle.width,
                        reduced=changed,
                    )
                blocked = verdict_for_error(error)
                if blocked.detected:
                    emit(
                        "llm_moderation_refused",
                        stage=blocked.stage,
                        evidence=blocked.evidence,
                    )
                    raise _ModerationRefused(
                        status_of(error), blocked.stage
                    ) from None
                if position == len(routes) - 1 or not is_retryable_provider_error(
                    error, operation=operation
                ):
                    if self._credentials is None:
                        raise
                    safe_error = safe_provider_error(
                        error, provider=route.provider_kind, operation=operation
                    )
                else:
                    emit("llm_model_failover", next_profile=routes[position + 1].profile)
            else:
                emit("llm_request_completed")
                return result
            # Raise outside the handler: do not retain even a suppressed SDK context.
            if safe_error is not None:
                raise safe_error from None
        raise RuntimeError("No model route was selected")

    def _validate_token_reservation(self, route: ResolvedRoute) -> None:
        connection = self.config.providers[route.provider]
        quota = self.config.quotas.get(connection.quota_group or "")
        if (
            self.config.budget.max_tokens or (quota and quota.tokens_per_minute)
        ) and route.max_output_tokens is None:
            raise ValueError(
                f"{route.operation}: token limits require an explicit max_output_tokens"
            )
