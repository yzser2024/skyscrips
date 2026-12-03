"""Route registered operations through reusable adapters and one usage ledger."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import asdict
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
        self, config: LLMConfig, *, credentials: Mapping[str, str | None] | None = None
    ) -> None:
        super().__init__()
        self.config = LLMConfig.model_validate(config.model_dump())
        self._credentials = dict(credentials) if credentials is not None else None
        self._redact = None
        if self._credentials is not None:
            for secret in self._credentials.values():
                validate_credential(secret)
            self._redact = CredentialRedactor(self._credentials.values())
        self.routes = resolve_routes(self.config)
        self.limits = RequestLimits(self.config)
        # Shared width across every concurrent caller of this client: the relay throttles by
        # total in-flight requests, not by operation. Widths come from the project settings.
        pipeline_config = getattr(config, "pipeline", None)
        self.throttle = AdaptiveConcurrency(
            normal=getattr(pipeline_config, "concurrency_limit", 3),
            throttled=getattr(pipeline_config, "concurrency_throttled", 2),
            hold_seconds=float(getattr(pipeline_config, "throttle_hold_seconds", 300)),
        )
        self._adapters: dict[str, ProviderAdapter] = {}
        self._adapter_lock = Lock()
        # Per-operation downgrade state. One client serves the whole run and the pipeline
        # calls it from worker threads, so this is guarded rather than a bare dict.
        self._moderation_lock = Lock()
        self._moderation_sticky: set[str] = set()
        self._moderation_since_probe: dict[str, int] = {}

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
            # The moderation route is only used after a refusal, which is the worst moment
            # to discover that its credentials were never configured. The setting lives on
            # the route configuration, not on the resolved route.
            configured = self.config.routes[operation].moderation_fallback
            if configured is not None:
                moderation = model_route(
                    self.config,
                    operation,
                    configured,
                    origin="moderation fallback",
                )
                connections.add(moderation.provider)
                self._validate_token_reservation(moderation)
        for connection in sorted(connections):
            self.adapter(connection).validate_credentials()

    def cancel(self) -> None:
        self.limits.cancel()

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

    # One piece of a refused request. Probing put a whole chapter over the gateway limit
    # while 1200-character sentence-aligned pieces passed almost everywhere, so this size
    # trades a few extra calls for a high recovery rate.
    MODERATION_CHUNK_CHARS = 1200
    # Successful calls on the moderation route before retrying the primary once, so a
    # temporary gateway hiccup does not pin the whole run to the replacement model.
    MODERATION_PROBE_INTERVAL = 8

    def complete(
        self,
        messages: Messages,
        *,
        operation: str,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> str:
        require_operation(operation)
        primary = self.routes[operation]
        route_config = self.config.routes[operation]

        # A refusal earlier in this run means this book will be refused again, so start on
        # the moderation route instead of spending a request per paragraph to find out.
        if route_config.moderation_fallback and self._is_downgraded(operation):
            if self._claim_probe_slot(operation):
                # Enough calls have passed; check whether the primary accepts this book now.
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
            # An interface-level refusal surfaces as an exception, so it rejoins the same
            # recovery path instead of escaping to the caller.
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
                # The replacement refused too; report exhaustion, then raise an error the
                # caller can handle instead of the private sentinel.
                self._emit_event("llm_moderation_exhausted", operation=operation)
                raise self._public_refusal(refusal, primary) from None
            if not verdict_for_text(answer).detected:
                self._downgrade(operation, route_config)
                return answer
            self._emit_event("llm_moderation_exhausted", operation=operation)
            raise self._public_refusal(None, primary)

        if not verdict_for_text(result).detected:
            return result

        # Layer 1: resend in sentence-aligned pieces on the same model. Most pieces pass,
        # which recovers the paragraph without changing model at all.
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

        # Layer 3: nothing worked; return the refusal so the caller sees it.
        self._emit_event("llm_moderation_exhausted", operation=operation)
        return result

    def _public_refusal(
        self, refusal: "_ModerationRefused | None", route: ResolvedRoute
    ) -> Exception:
        """Convert the internal sentinel into the error a caller already handles."""
        from .retrying import ProviderRequestError

        return ProviderRequestError(
            provider=route.provider_kind,
            operation=route.operation,
            error_type="moderation_refused",
            status_code=refusal.status if refusal is not None else None,
            reason="the provider refused this request for content reasons",
            resumable=False,
        )

    def _is_downgraded(self, operation: str) -> bool:
        with self._moderation_lock:
            return operation in self._moderation_sticky

    def _claim_probe_slot(self, operation: str) -> bool:
        """True when this call should probe the primary instead of using the replacement.

        Counts successful replacement calls per operation so a downgrade in one stage does
        not spend another stage's probe budget.
        """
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
        if route_config.moderation_fallback:
            with self._moderation_lock:
                already = operation in self._moderation_sticky
                self._moderation_sticky.add(operation)
                self._moderation_since_probe[operation] = 0
            if not already:
                self._emit_event("llm_moderation_downgraded", operation=operation)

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
        """Retry a refused call as sentence-aligned pieces, or None when not applicable.

        Only a single user turn is split: a request carrying tool results or several turns
        cannot be cut without destroying its meaning.
        """
        # Per-piece JSON documents cannot be concatenated back into one, so a structured
        # response skips chunking and goes straight to the replacement model.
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
            # Layer 2 for this piece only; the remaining pieces keep using this route.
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
            # A piece with no answer cannot be papered over: report how much was recovered
            # and let the caller fall through to the whole-request retry.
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
                # Gate on the shared width before reserving: a permit held while waiting
                # would deadlock the other callers behind an idle request.
                held = self.throttle.acquire(self.limits.cancelled)
                try:
                    if not held:
                        # Cancelled while queued: nothing was taken, so run nothing and let
                        # the limiter surface the cancellation on its own check.
                        self.limits.check()
                        raise RequestStopped("Model request cancelled while waiting for a slot")
                    with self.limits.attempt(route.provider, estimate, emit) as reservation:
                        active_reservation = reservation
                        attempt_number += 1
                        emit(
                            "llm_request_started",
                            estimated_tokens=estimate,
                            concurrency_width=self.throttle.width,
                        )
                        try:
                            yield
                        finally:
                            active_reservation = None
                finally:
                    # Release only what was taken, so a cancelled waiter cannot push the
                    # active count below zero.
                    if held:
                        self.throttle.release()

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
                # model, and do not let it count as a moderation refusal.
                if status_of(error) in (429, 503):
                    changed = self.throttle.report_throttled()
                    emit(
                        "llm_throttled",
                        status_code=status_of(error),
                        width=self.throttle.width,
                        reduced=changed,
                    )
                blocked = verdict_for_error(error)
                if blocked.detected:
                    # Same reasoning as the success branch: surface the verdict and let
                    # complete() apply the layered recovery.
                    emit(
                        "llm_moderation_refused",
                        stage=blocked.stage,
                        evidence=blocked.evidence,
                    )
                if blocked.detected:
                    # A refusal is not a transport failure: hand it to complete(), which
                    # owns chunking and the replacement model.
                    raise _ModerationRefused(
                        verdict_status(error), blocked.stage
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
                # A refusal is returned as-is; complete() decides whether to chunk it or
                # move to the moderation model, because only it can see the whole call.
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
