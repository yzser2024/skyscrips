"""Generate annotations for a book, one passage at a time.

Design decisions that come from doing this by hand first:

  * passages are capped at 280 lines. Larger requests were truncated before the model answered,
    and the failure looked like "no notes" rather than an error;
  * each request carries the book synopsis, the chapter digest and the established terms. Without
    them the model cannot tell a setting noun from an ordinary one, and its notes drift in
    spelling;
  * the model is asked for one flat list containing both reader notes and interpretation. Filing
    them apart is a mechanical step afterwards, not a second reading;
  * every result is validated before storage: the anchor must exist in the passage, the note must
    fit the length limit, and duplicates collapse. Anything rejected is reported, never dropped
    silently.

The module does not import storage or the router. Callers pass a client and paragraphs in.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .annotations import (
    ANALYSIS_KINDS,
    MAX_NOTE_CHARS,
    NOTE_KINDS,
    OPTIONAL_KINDS,
    Annotation,
    AnnotationSet,
    annotation_issue,
    anchor_of,
    squash,
)

# Roughly 280 source lines. Beyond this the model starts truncating its own answer.
MAX_LINES_PER_PASSAGE = 280

# Stop after this many failures in a row: the cause is usually the provider, not the passage.
MAX_CONSECUTIVE_FAILURES = 3

# Used when the model returns something unusable; the caller decides whether to retry.
SYSTEM_TASK = "annotation_system"
USER_TASK = "annotation_user"


@dataclass
class GenerationStats:
    """What happened during one run, for the review screen and the event log."""

    passages: int = 0
    accepted: int = 0
    rejected: list[dict[str, Any]] = field(default_factory=list)
    failed_passages: list[int] = field(default_factory=list)

    def reject(self, passage: int, reason: str, detail: str) -> None:
        self.rejected.append({"passage": passage, "reason": reason, "detail": detail[:160]})

    def to_dict(self) -> dict[str, Any]:
        return {
            "passages": self.passages,
            "accepted": self.accepted,
            "rejected": len(self.rejected),
            "failed_passages": self.failed_passages,
        }


def split_passage(paragraphs: list[str], limit: int = MAX_LINES_PER_PASSAGE) -> list[list[int]]:
    """Split paragraph indices into passages of at most `limit` paragraphs.

    Splitting on paragraph boundaries rather than characters keeps every anchor inside a single
    request, which is what makes validation possible.
    """
    if not paragraphs:
        return []
    return [
        list(range(start, min(start + limit, len(paragraphs))))
        for start in range(0, len(paragraphs), limit)
    ]


def build_passage(
    paragraphs: list[str],
    indices: list[int],
    sources: list[str] | None = None,
) -> str:
    """Render a passage as bilingual pairs so the model can compare both sides."""
    blocks: list[str] = []
    for index in indices:
        target = paragraphs[index].strip()
        if not target:
            continue
        source = (sources[index].strip() if sources and index < len(sources) else "")
        blocks.append(f"[{index}]\n译：{target}" + (f"\n原：{source}" if source else ""))
    return "\n\n".join(blocks)


def _glossary_block(terms: list[dict[str, Any]], passage_text: str = "") -> str:
    """The terms this passage uses, capped so they cannot crowd it out.

    Relevance first: a book can carry hundreds of terms, and the first eighty in library order are
    unlikely to be the ones on this page.
    """
    relevant: list[str] = []
    rest: list[str] = []
    for term in terms:
        source = str(term.get("source") or "").strip()
        target = str(term.get("target") or "").strip()
        if not source or not target:
            continue
        line = f"- {source} → {target}"
        if passage_text and source in passage_text:
            relevant.append(line)
        else:
            rest.append(line)
    chosen = (relevant + rest)[:80]
    return "\n".join(chosen) or "（none yet）"


def parse_response(text: str) -> list[dict[str, Any]]:
    """Extract the annotations array from a model reply, tolerating fences and preamble."""
    if not text:
        return []

    body = text.strip()

    def load(value: str) -> Any | None:
        try:
            return json.loads(value)
        except ValueError:
            return None

    def annotations_of(candidate: Any) -> list[dict[str, Any]] | None:
        if not isinstance(candidate, dict):
            return None
        items = candidate.get("annotations")
        if not isinstance(items, list):
            return None
        return [item for item in items if isinstance(item, dict)]

    # Try every fenced block: a model may print an example before its real answer, so the first
    # fence is not necessarily the one that carries "annotations".
    for match in re.finditer(r"```(?:json|JSON)?\s*\n?(.*?)(?:```|\Z)", body, re.S):
        found = annotations_of(load(match.group(1).strip()))
        if found is not None:
            return found

    payload = load(body)
    if payload is None:
        # Fall back to the outermost braces; models sometimes wrap the object in prose.
        start, end = body.find("{"), body.rfind("}")
        if start >= 0 and end > start:
            payload = load(body[start : end + 1])
    return annotations_of(payload) or []


def validate(
    items: list[dict[str, Any]],
    paragraphs: list[str],
    indices: list[int],
    chapter: int,
    stats: GenerationStats,
    passage_number: int,
) -> list[Annotation]:
    """Turn raw items into annotations, rejecting anything that cannot be anchored."""
    accepted: list[Annotation] = []
    seen: set[str] = set()

    for item in items:
        kind = str(item.get("kind") or "").strip()
        note = str(item.get("note") or "").strip()
        anchor = str(item.get("anchor") or "").strip()
        excerpt = str(item.get("excerpt") or "").strip()

        if kind not in NOTE_KINDS and kind not in ANALYSIS_KINDS:
            stats.reject(passage_number, "unknown_kind", kind)
            continue
        if not note:
            stats.reject(passage_number, "empty_note", anchor)
            continue
        if len(note) > MAX_NOTE_CHARS:
            note = note[:MAX_NOTE_CHARS]

        # reader notes must be locatable; analysis may float free
        if kind not in ANALYSIS_KINDS:
            # The short anchor is the identity; the excerpt is only a description. Falling back to
            # the excerpt here made every note about one sentence share an anchor and collide.
            resolved = anchor_of(paragraphs[indices[0]] if indices else "", anchor or excerpt)
            # Validate against a single paragraph, the same way locate() searches. Joining the
            # passage let an anchor that spans two paragraphs pass and then vanish at export.
            if not any(squash(resolved) in squash(paragraphs[i]) for i in indices):
                stats.reject(passage_number, "anchor_not_found", anchor or excerpt)
                continue
            anchor = resolved
        else:
            anchor = anchor or squash(excerpt or note)[:24]

        if anchor in seen:
            stats.reject(passage_number, "duplicate", anchor)
            continue
        seen.add(anchor)

        issue = item.get("issue")
        annotation = Annotation(
            chapter=chapter,
            anchor=anchor,
            note=note,
            kind=kind,
            excerpt=excerpt,
        )
        if isinstance(issue, dict) and (issue.get("detail") or issue.get("suggestion")):
            annotation.issue = annotation_issue(
                annotation,
                detail=str(issue.get("detail") or ""),
                suggestion=str(issue.get("suggestion") or ""),
            )
        if kind in OPTIONAL_KINDS:
            annotation.optional = True
        accepted.append(annotation)

    return accepted


def generate_chapter(
    *,
    chapter: int,
    paragraphs: list[str],
    sources: list[str] | None,
    complete: Callable[[str, str], str],
    system_template: str,
    user_template: str,
    synopsis: str = "",
    chapter_title: str = "",
    chapter_digest: str = "",
    glossary: list[dict[str, Any]] | None = None,
    limit: int = MAX_LINES_PER_PASSAGE,
) -> tuple[AnnotationSet, GenerationStats]:
    """Run one chapter, returning the notes it produced and what was thrown away.

    `complete(system, user)` performs the model call; keeping it a parameter means this module can
    be tested without a provider and cannot accidentally hold a client.
    """
    stats = GenerationStats()
    result = AnnotationSet(chapter=chapter)
    glossary = glossary or []

    passages = split_passage(paragraphs, limit)
    consecutive_failures = 0
    for number, indices in enumerate(passages, 1):
        stats.passages += 1
        passage = build_passage(paragraphs, indices, sources)
        if not passage:
            continue

        user = user_template.format(
            synopsis=synopsis.strip() or "（not available）",
            chapter_title=chapter_title.strip() or f"Chapter {chapter}",
            chapter_digest=chapter_digest.strip() or "（not available）",
            glossary=_glossary_block(glossary, passage),
            passage=passage,
        )
        try:
            reply = complete(system_template, user)
        except Exception as error:  # noqa: BLE001 - one passage must not abort the chapter
            stats.failed_passages.append(number)
            stats.reject(number, "request_failed", f"{type(error).__name__}: {error}")
            # A bad key or an unreachable provider fails every passage; stop early rather than
            # spending the whole book's request budget proving it.
            consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                stats.reject(number, "aborted", "too many consecutive failures")
                break
            continue
        consecutive_failures = 0

        items = parse_response(reply)
        if not items:
            # An empty answer is legitimate, but a non-empty reply we could not parse is not.
            if reply and reply.strip() and reply.strip() not in {"{}", "[]"}:
                stats.reject(number, "unparsable", reply[:120])
            continue

        for annotation in validate(items, paragraphs, indices, chapter, stats, number):
            result.add(annotation)
            stats.accepted += 1

    return result, stats
