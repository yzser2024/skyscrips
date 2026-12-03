"""Adaptive concurrency: drop to 2 on upstream throttling, restore to 3 after five minutes.

The relay answers 503/429 above roughly three in-flight requests. Retrying at the same width
just produces more 503s, so the useful response is to shrink the window, hold it for a while,
then widen it again — and widen cautiously, because the ceiling is not published.

This is deliberately not a model fallback: throttling says nothing about the request's
content, so routing it to another model would only multiply the load.
"""

from __future__ import annotations

from collections.abc import Callable
from threading import Condition
import time

# Full speed when the upstream is keeping up.
DEFAULT_CONCURRENCY = 3
# Reduced width while the upstream is throttling.
THROTTLED_CONCURRENCY = 2
# How long to stay reduced before trying the full width again. Long enough for a burst of
# queued requests to drain, short enough that a single hiccup does not slow a whole book.
THROTTLE_HOLD_SECONDS = 300.0


class AdaptiveConcurrency:
    """Shared width controller: permits are granted against a target that can shrink."""

    def __init__(
        self,
        *,
        normal: int = DEFAULT_CONCURRENCY,
        throttled: int = THROTTLED_CONCURRENCY,
        hold_seconds: float = THROTTLE_HOLD_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.normal = normal
        self.throttled_width = throttled
        self.hold_seconds = hold_seconds
        self.clock = clock
        self._condition = Condition()
        self._active = 0
        self._reduced_until = 0.0
        self._throttle_events = 0

    def _target(self) -> int:
        if self._reduced_until and self.clock() < self._reduced_until:
            return min(self.throttled_width, self.normal)
        # Hold expired: go back to full width and forget the reduction.
        self._reduced_until = 0.0
        return self.normal

    @property
    def width(self) -> int:
        with self._condition:
            return self._target()

    @property
    def throttled(self) -> bool:
        with self._condition:
            return self._target() < self.normal

    @property
    def throttle_events(self) -> int:
        with self._condition:
            return self._throttle_events

    def report_throttled(self) -> bool:
        """Shrink the window after a 503/429. Returns True when the width actually changed."""
        with self._condition:
            was_reduced = self._target() < self.normal
            self._reduced_until = self.clock() + self.hold_seconds
            self._throttle_events += 1
            # Waking waiters lets some queued calls observe the new width immediately.
            self._condition.notify_all()
            return not was_reduced

    def acquire(self, cancelled=None) -> bool:
        """Block until a slot is free, or until cancelled.

        Returns True only when a permit was taken; the caller must release the permit in that
        case and only in that case. Returning a bool keeps the pairing explicit, which matters
        because cancelling while queued is a normal outcome rather than an error.
        """
        with self._condition:
            while True:
                if cancelled is not None and cancelled.is_set():
                    return False
                if self._active < self._target():
                    self._active += 1
                    return True
                # Wake periodically so a caller can notice cancellation even when the
                # window stays full for a while.
                self._condition.wait(0.1)

    def release(self) -> None:
        with self._condition:
            if self._active > 0:
                self._active -= 1
            self._condition.notify()
