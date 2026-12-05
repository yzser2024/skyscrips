"""Ask the model to rewrite selected notes under a short editorial instruction.

The editor picks notes, says what is wrong or what to add in a sentence, and gets candidate
rewrites back. Nothing is saved here: the caller shows the proposals and the editor decides, so a
mistaken instruction cannot overwrite reviewed text.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .annotations import MAX_NOTE_CHARS, Annotation, squash

REWORK_SYSTEM = """You rewrite reader notes for a translated novel.

Rules:
- Keep each note tied to the same passage it already explains.
- Follow the editor's instruction; if it asks for more detail, add concrete context rather than
  padding, and stay within {limit} characters.
- Write in the book's target language. Plain prose, no markdown, no lists.
- If the instruction conflicts with the passage, follow the passage and say less.

Reply with JSON only:
{{"notes": [{{"id": "<the id given>", "note": "<the rewritten note>"}}]}}"""

REWORK_USER = """{fandom}
Instruction from the editor:
{instruction}

Notes to rewrite:
{notes}"""


@dataclass(frozen=True)
class ReworkStats:
    """How many proposals came back usable."""

    proposed: int = 0
    failed: int = 0


def build_request(
    targets: list[tuple[int, Annotation]], *, instruction: str, fandom: str
) -> tuple[str, str]:
    """Assemble the two messages for one rework call."""
    lines = []
    for _, annotation in targets:
        lines.append(
            "- id: {id}\n  kind: {kind}\n  passage: {passage}\n  current note: {note}".format(
                id=annotation.id,
                kind=annotation.kind,
                passage=annotation.excerpt or annotation.anchor,
                note=annotation.note,
            )
        )
    system = REWORK_SYSTEM.format(limit=MAX_NOTE_CHARS)
    context = (
        f"This book is based on the derivative work {fandom}." if fandom else ""
    )
    user = REWORK_USER.format(
        fandom=context, instruction=instruction, notes="\n".join(lines)
    )
    return system, user


def parse_proposals(reply: str, targets: list[tuple[int, Annotation]]) -> list[Annotation]:
    """Map the model's reply onto fresh copies of the target notes.

    Unknown ids and blank text are dropped rather than guessed at; a proposal must name a note the
    editor actually selected.
    """
    import json
    import re

    by_id = {annotation.id: (index, annotation) for index, annotation in targets}
    reply = reply or ""

    def notes_of(candidate: object) -> list | None:
        if not isinstance(candidate, dict):
            return None
        items = candidate.get("notes")
        return items if isinstance(items, list) else None

    # A model may print the schema before its answer, so the first block is not necessarily the
    # real one. Try every fenced block, then the whole reply, and take the first usable answer.
    items: list | None = None
    for match in re.finditer(r"```(?:json)?\s*(.*?)```", reply, re.S):
        try:
            items = notes_of(json.loads(match.group(1)))
        except ValueError:
            items = None
        if items is not None:
            break
    if items is None:
        try:
            items = notes_of(json.loads(reply))
        except ValueError:
            items = None
    if items is None:
        return []

    proposed: list[Annotation] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        note_id = item.get("id")
        note = item.get("note")
        if not isinstance(note_id, str) or not isinstance(note, str):
            continue
        stripped = note.strip()[:MAX_NOTE_CHARS]
        if not stripped:
            continue
        found = by_id.get(note_id)
        if found is None:
            continue
        index, original = found
        proposed.append(
            Annotation(
                chapter=original.chapter,
                anchor=original.anchor,
                note=stripped,
                kind=original.kind,
                excerpt=original.excerpt,
                issue=original.issue,
                number=original.number,
                id=original.id,
                optional=original.optional,
                accepted=original.accepted,
                edited=original.edited,
            )
        )
    return proposed


def propose_rewrites(
    targets: list[tuple[int, Annotation]],
    *,
    instruction: str,
    complete: Callable[[str, str], str],
    fandom: str = "",
) -> list[Annotation]:
    """One model call; return whatever proposals survived validation."""
    if not targets:
        return []
    system, user = build_request(targets, instruction=instruction, fandom=fandom)
    try:
        reply = complete(system, user)
    except Exception:  # noqa: BLE001 - the caller reports the failure to the editor
        return []
    return parse_proposals(reply, targets)
