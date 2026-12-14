"""Annotations: reader-facing notes attached to specific paragraphs.

An annotation is not a review issue. A review issue says "this translation is wrong"; an
annotation says "the reader needs to know this to understand the line". They share the storage
mechanism (artifacts under the project) but not the lifecycle.

Two product rules shape this module:

  * a note must be anchored to exact text, not to a paragraph number, because re-translation
    renumbers paragraphs but does not move the sentence the note explains;
  * when a note-writing pass discovers a translation problem, that becomes a review issue with
    ``origin="annotation"`` so a later review can look at those issues alone.

The module is pure: no storage imports, no model calls. Callers pass artifacts in and out.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

# A note is shown only if the reader would otherwise misread the line. These are the categories
# that survived review in practice; the rest belong in a separate analysis document.
NOTE_KINDS: tuple[str, ...] = (
    "reference",   # an allusion, a book, a film, a piece of music
    "institution", # a law, a school system, an office, a custom
    "term",        # a term the book itself defines
    "language",    # a pun, a regionalism, an honorific that carries meaning
    "touhou",      # a Touhou Project reference: opt-in per note, see OPTIONAL_KINDS
)

# Categories the editor may reject in bulk. Touhou canon is deliberately its own class: the book
# is fan fiction, so a reader may well know it already, and someone who does not still needs the
# note only where the reference carries the plot.
OPTIONAL_KINDS: tuple[str, ...] = ("touhou",)

# Kinds that explain what a scene *means* rather than what a word *is*. They are generated for
# the analysis document and are not placed in the book.
ANALYSIS_KINDS: tuple[str, ...] = ("plot", "character", "theme", "translation")

# Never placed in the book, whatever the switches say: setting notes assume canon the reader may not
# have, and plot notes retell the story the reader is already reading.
DROPPED_KINDS: tuple[str, ...] = ("touhou", "plot")

# Hard ceiling, generous enough for a note that must list several allusions at once.
MAX_NOTE_CHARS = 200
# What the prompt asks for. Most notes are far shorter; this is the comfortable target.
TARGET_NOTE_CHARS = 120
MIN_ANCHOR_CHARS = 6


def normalize(text: str) -> str:
    """Fold width and case so an anchor survives cosmetic edits."""
    return unicodedata.normalize("NFKC", text).casefold()


def squash(text: str) -> str:
    """Remove all whitespace; matching is done on the squashed form."""
    return re.sub(r"\s+", "", normalize(text))


def anchor_of(paragraph: str, excerpt: str) -> str:
    """Return the short text an annotation is pinned to.

    The model supplies two strings: ``anchor`` (short, copied verbatim, unique) and ``excerpt`` (the
    whole sentence, for display). Pinning on the excerpt would collapse every note about a
    many-term sentence onto one identity, so the short anchor wins and the excerpt is only a
    fallback when the anchor is unusable.
    """
    short = squash(excerpt).strip()
    if len(short) >= MIN_ANCHOR_CHARS:
        return short
    return squash(paragraph)[: max(MIN_ANCHOR_CHARS, 24)]


def locate(paragraphs: list[str], anchor: str) -> int | None:
    """Find the paragraph index whose text contains the anchor."""
    hit = locate_with_offset(paragraphs, anchor)
    return hit[0] if hit else None


def locate_with_offset(paragraphs: list[str], anchor: str) -> tuple[int, int] | None:
    """Find the paragraph and the anchor's offset inside it."""
    needle = squash(anchor)
    if not needle:
        return None
    for index, paragraph in enumerate(paragraphs):
        flat = squash(paragraph)
        at = flat.find(needle)
        if at >= 0:
            return index, at
    return None


def annotation_id(chapter: int, anchor: str) -> str:
    """Stable identity for a note, so regenerating does not duplicate it."""
    payload = f"{chapter}|{squash(anchor)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@dataclass
class Annotation:
    """One reader-facing note."""

    chapter: int
    anchor: str
    note: str
    kind: str = "reference"
    # The sentence the note explains, kept for display and for re-anchoring.
    excerpt: str = ""
    # Set when the note uncovered a translation problem; the issue is created separately.
    issue: dict[str, Any] | None = None
    # Reader-visible ordering inside the chapter; assigned at export time.
    number: int = 0
    id: str = ""
    # True for categories the editor opts into (currently Touhou). Excluded from the book unless
    # explicitly accepted, so the default export stays clean.
    optional: bool = False
    # Set when the editor explicitly keeps an optional note. Meaningless for required kinds.
    accepted: bool = False
    # Set when a human changed the wording. Only such notes keep their text across regeneration;
    # a note the model wrote can always be improved by running it again.
    edited: bool = False
    # Character offset of the anchor inside its paragraph. Numbering and marker placement follow
    # the text order, which is not the order the model returned.
    anchor_offset: int = -1

    def __post_init__(self) -> None:
        if not self.id:
            self.id = annotation_id(self.chapter, self.anchor)
        if self.kind not in NOTE_KINDS and self.kind not in ANALYSIS_KINDS:
            self.kind = "reference"
        if self.kind in OPTIONAL_KINDS:
            self.optional = True
        self.note = self.note.strip()[:MAX_NOTE_CHARS]

    @property
    def is_analysis(self) -> bool:
        """True when this belongs in the analysis document rather than the book."""
        return self.kind in ANALYSIS_KINDS

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "chapter": self.chapter,
            "anchor": self.anchor,
            "excerpt": self.excerpt,
            "kind": self.kind,
            "note": self.note,
        }
        if self.optional:
            payload["optional"] = True
        if self.accepted:
            payload["accepted"] = True
        if self.edited:
            payload["edited"] = True
        if self.anchor_offset >= 0:
            payload["anchor_offset"] = self.anchor_offset
        if self.number:
            payload["number"] = self.number
        if self.issue:
            payload["issue"] = self.issue
        return payload

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Annotation | None":
        """Rebuild from storage, ignoring anything malformed."""
        chapter = value.get("chapter")
        anchor = value.get("anchor")
        note = value.get("note")
        if not isinstance(chapter, int) or not isinstance(anchor, str) or not isinstance(note, str):
            return None
        return cls(
            chapter=chapter,
            anchor=anchor,
            note=note,
            kind=str(value.get("kind") or "reference"),
            excerpt=str(value.get("excerpt") or ""),
            issue=value.get("issue") if isinstance(value.get("issue"), dict) else None,
            number=value.get("number") if isinstance(value.get("number"), int) else 0,
            id=str(value.get("id") or ""),
            optional=bool(value.get("optional")),
            accepted=bool(value.get("accepted")),
            edited=bool(value.get("edited")),
            anchor_offset=value.get("anchor_offset")
            if isinstance(value.get("anchor_offset"), int)
            else -1,
        )


@dataclass
class AnnotationSet:
    """All notes for one chapter, plus the numbering used for display."""

    chapter: int
    annotations: list[Annotation] = field(default_factory=list)
    # Anchors the editor deleted. A rerun must not resurrect them: deletion is a decision, and
    # without this record the merge cannot tell it apart from "this run produced nothing".
    suppressed: list[str] = field(default_factory=list)

    def add(self, annotation: Annotation) -> None:
        """Add or replace by identity, so regeneration is idempotent."""
        for i, existing in enumerate(self.annotations):
            if existing.id == annotation.id:
                self.annotations[i] = annotation
                return
        self.annotations.append(annotation)

    def remove(self, annotation_id_value: str) -> bool:
        """Drop a note and remember its anchor so regeneration leaves it out."""
        kept, dropped = [], []
        for annotation in self.annotations:
            (kept if annotation.id != annotation_id_value else dropped).append(annotation)
        if not dropped:
            return False
        self.annotations = kept
        for annotation in dropped:
            if annotation.anchor not in self.suppressed:
                self.suppressed.append(annotation.anchor)
        return True

    def exportable(
        self, *, include_plot: bool = False, include_optional: bool = False
    ) -> list[Annotation]:
        """The notes that belong in the exported book, under the caller's two settings.

        Two categories are always left out, because they interpret the story rather than explain
        the text: ``touhou`` (setting) and ``plot`` (what happens next). Everything else is a
        reader-facing note — terminology, translation choices, references, institutions, language
        points — and is included.

        ``include_plot`` widens this to the remaining analysis kinds (character, theme) and
        ``include_optional`` to the optional categories, so the two switches still work.
        """
        chosen: list[Annotation] = []
        for annotation in self.annotations:
            if annotation.kind in DROPPED_KINDS:
                continue
            if annotation.kind in OPTIONAL_KINDS:
                if include_optional:
                    chosen.append(annotation)
                continue
            if annotation.is_analysis:
                if include_plot:
                    chosen.append(annotation)
                continue
            chosen.append(annotation)
        return chosen

    def reader_notes(self) -> list[Annotation]:
        """Notes that belong in the book, in reading order.

        Optional categories are included only when the editor accepted them; the generator marks
        Touhou notes optional so the default export omits them.
        """
        return [
            a for a in self.annotations
            if not a.is_analysis and (not a.optional or a.accepted)
        ]

    def analysis_notes(self) -> list[Annotation]:
        """Notes that belong in the analysis document."""
        return [a for a in self.annotations if a.is_analysis]

    def renumber(self, paragraphs: list[str]) -> list[Annotation]:
        """Assign 1..n in paragraph order; drops notes whose anchor no longer exists.

        Existing numbers are cleared first: a note whose anchor disappeared must not keep a stale
        number, or a re-export could print it against the wrong paragraph.

        Every note in the set is numbered. The caller has already chosen which notes belong in the
        book, so filtering by category here would undo that choice — the analysis kinds that
        ``include_plot`` admits are exactly the ones this filter would drop.
        """
        for annotation in self.annotations:
            annotation.number = 0
        located: list[tuple[int, Annotation]] = []
        for annotation in self.annotations:
            index = locate(paragraphs, annotation.anchor)
            if index is None:
                continue
            located.append((index, annotation))
        # Paragraph order first, then the anchor's position inside the paragraph: the reader
        # numbers from top to bottom, not in the order the model happened to answer.
        located.sort(key=lambda pair: (pair[0], pair[1].anchor_offset))
        for number, (index, annotation) in enumerate(located, 1):
            annotation.number = number
            hit = locate_with_offset(paragraphs, annotation.anchor)
            annotation.anchor_offset = hit[1] if hit and hit[0] == index else -1
        return [annotation for _, annotation in located]

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chapter": self.chapter,
            "annotations": [a.to_dict() for a in self.annotations],
        }
        if self.suppressed:
            payload["suppressed"] = list(self.suppressed)
        return payload

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AnnotationSet":
        chapter = value.get("chapter")
        items = value.get("annotations")
        result = cls(chapter=chapter if isinstance(chapter, int) else 0)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    annotation = Annotation.from_dict(item)
                    if annotation is not None:
                        result.annotations.append(annotation)
        suppressed = value.get("suppressed")
        if isinstance(suppressed, list):
            result.suppressed = [s for s in suppressed if isinstance(s, str)]
        return result


def annotation_issue(annotation: Annotation, *, detail: str, suggestion: str) -> dict[str, Any]:
    """Turn a translation problem found while writing notes into a review issue.

    ``origin`` marks where it came from so a review pass can select only these.
    """
    return {
        "origin": "annotation",
        "type": "mistranslation",
        "detail": detail.strip(),
        "suggestion": suggestion.strip(),
        "annotation_id": annotation.id,
    }


def artifact_key(chapter: int) -> str:
    """Storage path for one chapter's notes."""
    return f"annotations/chapter-{chapter}.json"


def run_artifact_key(run_id: str, chapter: int) -> str:
    """Storage path for one chapter's notes inside a specific run.

    Every generation writes its own copy here before touching the live artifacts, so a rerun can
    never destroy the previous result and the page can show past runs.
    """
    return f"annotations/runs/{run_id}/chapter-{chapter}.json"


def run_index_key(run_id: str) -> str:
    """Storage path for the summary a run directory carries."""
    return f"annotations/runs/{run_id}/run.json"
