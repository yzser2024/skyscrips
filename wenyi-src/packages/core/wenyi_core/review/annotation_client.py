"""Bridge the annotation generator to the project's LLM client.

The generator takes `complete(system, user) -> str` so it stays testable and never holds a client.
This module is the only place that turns that into a real call, keeping the operation name and the
JSON flag in one spot.

The operation is ``annotation.align``: it already exists for EPUB annotation alignment, it is
already routed for the translate and review workflows, and reusing it means annotations inherit
the same moderation, throttling and usage accounting as everything else rather than adding a
second, parallel configuration for users to fill in.
"""

from __future__ import annotations

from typing import Any, Callable

# A dedicated operation. Reusing annotation.align looked economical, but that operation is gated
# by the annotation_alignment flag and expects non-JSON output, so a note request would fail
# whenever alignment is off and would share a request shape it does not want.
OPERATION = "annotation.generate"

# One passage can hold twenty notes of up to 200 characters, plus JSON scaffolding. The operation
# default is smaller, which would truncate the reply mid-object.
DEFAULT_MAX_TOKENS = 4096

SYSTEM_TASK = "annotation_system"
USER_TASK = "annotation_user"


def make_complete(
    client: Any, *, max_tokens: int | None = DEFAULT_MAX_TOKENS
) -> Callable[[str, str], str]:
    """Return a `complete(system, user)` bound to the project's routed client.

    JSON mode is on: the generator parses a strict object, and the router already applies its
    moderation and throttling handling to JSON calls.
    """

    def complete(system: str, user: str) -> str:
        return client.complete(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            operation=OPERATION,
            json_mode=True,
            max_tokens=max_tokens,
        )

    return complete


def load_templates(read_task: Callable[[str], str]) -> tuple[str, str]:
    """Read the two prompt files through the project's task loader."""
    return read_task(SYSTEM_TASK), read_task(USER_TASK)
