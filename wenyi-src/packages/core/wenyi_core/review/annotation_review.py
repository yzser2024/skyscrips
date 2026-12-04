"""A review pass that looks only at issues the annotation pass raised.

The editor's workflow after writing notes is: fix the translation problems those notes exposed,
and nothing else. Running the whole-book reviewer again would resurface every issue already
settled, so this module narrows the input to annotation-origin issues and reuses the existing
fix path for each one.

It reads annotations, converts them into review-shaped issues with the same keys the reviewer
uses (chapter, index, type, detail, suggestion), and hands them to the caller. Applying a fix
stays with the existing ``fix_issue`` endpoint so the optimistic-lock and history behaviour is
unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .annotations import Annotation, AnnotationSet, artifact_key, locate
from .models import review_issue_key


@dataclass(frozen=True)
class AnnotationIssue:
    """One annotation-origin problem, shaped like a review issue."""

    chapter: int
    index: int
    annotation_id: str
    issue: dict[str, Any]

    @property
    def key(self) -> str:
        """Stable identity, so fixing it twice is idempotent."""
        return review_issue_key(self.issue)


def _as_issue(annotation: Annotation, index: int) -> dict[str, Any]:
    """Project a note's attached issue into the reviewer's issue shape."""
    source = annotation.issue or {}
    issue = {
        "chapter": annotation.chapter,
        "index": index,
        "type": str(source.get("type") or "mistranslation"),
        "detail": str(source.get("detail") or ""),
        "suggestion": str(source.get("suggestion") or ""),
        "origin": "annotation",
        "annotation_id": annotation.id,
        # The reviewer keys issues partly on this; reusing the note text keeps the key stable
        # across runs even if the wording of `detail` is edited.
        "consistency": {"key": annotation.anchor},
    }
    issue["issue_id"] = issue["issue_key"] = review_issue_key(issue)
    return issue


def collect(
    storage,
    chapters: list[int] | None = None,
) -> list[AnnotationIssue]:
    """Every annotation-origin issue, resolved against the current translation.

    A note is skipped when its anchor no longer exists: the paragraph it explained was rewritten
    or removed, so the issue attached to it is no longer actionable at that position.
    """
    result: list[AnnotationIssue] = []
    for key in storage.list_artifacts("annotations/"):
        payload = storage.read_artifact(key)
        if not isinstance(payload, dict):
            continue
        value = AnnotationSet.from_dict(payload)
        chapter = value.chapter
        if chapters is not None and chapter not in chapters:
            continue

        loaded = storage.load_chapter(chapter)
        if loaded is None:
            continue
        paragraphs = [segment.target or "" for segment in loaded.text_segments]

        for annotation in value.annotations:
            if not isinstance(annotation.issue, dict):
                continue
            if annotation.issue.get("origin") != "annotation":
                continue
            index = locate(paragraphs, annotation.anchor)
            if index is None:
                continue
            result.append(
                AnnotationIssue(
                    chapter=chapter,
                    index=index,
                    annotation_id=annotation.id,
                    issue=_as_issue(annotation, index),
                )
            )

    result.sort(key=lambda item: (item.chapter, item.index))
    return result


def summary(items: list[AnnotationIssue]) -> dict[str, Any]:
    """Counts for the review screen header."""
    by_chapter: dict[int, int] = {}
    for item in items:
        by_chapter[item.chapter] = by_chapter.get(item.chapter, 0) + 1
    return {
        "total": len(items),
        "by_chapter": [{"chapter": c, "count": n} for c, n in sorted(by_chapter.items())],
    }


def artifact_keys() -> str:
    """Prefix used by the storage adapter when listing annotation artifacts."""
    return artifact_key(0).rsplit("/", 1)[0] + "/"
