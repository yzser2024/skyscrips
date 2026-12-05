"""Serve annotations over the same HTTP surface as review.

The storage model deliberately matches review: one JSON artifact per chapter under
``annotations/``. That keeps a single mental model for anyone maintaining both features, and it
means the desktop backend's SQLite adapter already knows how to persist it.

Two endpoints beyond plain CRUD implement the product rules:

  * generating notes produces candidates and, when a note-writing pass also spots a translation
    problem, an issue with ``origin="annotation"`` attached to that note;
  * a review pass can filter to those issues so an editor can work through only the problems the
    annotation pass found.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from wenyi_core.review.annotations import (
    Annotation,
    AnnotationSet,
    artifact_key,
)

from .dependencies import project_write, read_storage_for, require_project

router = APIRouter(prefix="/projects/{pid}/annotations", tags=["annotations"])


# ----------------------------------------------------------------- models
class AnnotationPayload(BaseModel):
    """One note as the client sees it."""

    id: str
    chapter: int
    anchor: str
    excerpt: str = ""
    kind: str = "reference"
    note: str
    number: int = 0
    issue: dict[str, Any] | None = None


class AnnotationList(BaseModel):
    """Every note of one chapter."""

    chapter: int
    annotations: list[AnnotationPayload]


class AnnotationWrite(BaseModel):
    """Create or replace a note."""

    anchor: str
    note: str
    kind: str = "reference"
    excerpt: str = ""
    issue: dict[str, Any] | None = None


class AnnotationPatch(BaseModel):
    """Edit a note in place."""

    note: str | None = None
    kind: str | None = None


class AnnotationIssueSummary(BaseModel):
    """An issue the annotation pass raised, with its note for context."""

    annotation_id: str
    chapter: int
    anchor: str
    detail: str
    suggestion: str
    note: str


# ----------------------------------------------------------------- helpers
def _chapter_paragraphs(storage, chapter_index: int) -> list[str]:
    """Read one chapter's translated paragraphs, in order.

    load_chapter reports a missing chapter by raising, not by returning None, so both shapes are
    handled here; an unknown chapter yields an empty list rather than a 500.
    """
    try:
        chapter = storage.load_chapter(chapter_index)
    except (KeyError, FileNotFoundError):
        return []
    if chapter is None:
        return []
    return [segment.target or "" for segment in chapter.text_segments]


def _load(storage, chapter_index: int) -> AnnotationSet:
    payload = storage.read_artifact(artifact_key(chapter_index))
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = None
    if not isinstance(payload, dict):
        return AnnotationSet(chapter=chapter_index)
    loaded = AnnotationSet.from_dict(payload)
    loaded.chapter = chapter_index
    return loaded


def _save(storage, value: AnnotationSet) -> None:
    storage.write_artifact(artifact_key(value.chapter), value.to_dict())


def _to_payload(annotation: Annotation) -> dict[str, Any]:
    return annotation.to_dict()


# ----------------------------------------------------------------- routes
@router.get("/issues", response_model=list[AnnotationIssueSummary])
def list_annotation_issues(pid: str) -> list[dict]:
    """Translation problems the annotation pass found, ready for a focused review."""
    require_project(pid)
    storage = read_storage_for(pid)
    try:
        if not storage.exists():
            return []
        result: list[dict] = []
        for key in storage.list_artifacts("annotations/"):
            payload = storage.read_artifact(key)
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except ValueError:
                    continue
            if not isinstance(payload, dict):
                continue
            value = AnnotationSet.from_dict(payload)
            for annotation in value.annotations:
                issue = annotation.issue
                if not isinstance(issue, dict) or issue.get("origin") != "annotation":
                    continue
                result.append(
                    {
                        "annotation_id": annotation.id,
                        "chapter": annotation.chapter,
                        "anchor": annotation.anchor,
                        "detail": str(issue.get("detail") or ""),
                        "suggestion": str(issue.get("suggestion") or ""),
                        "note": annotation.note,
                    }
                )
        return result
    finally:
        storage.close()

# ------------------------------------------------- annotation-only review
class AnnotationReviewItem(BaseModel):
    """One annotation-origin issue as the review screen needs it."""

    issue_key: str
    chapter: int
    index: int
    annotation_id: str
    anchor: str
    detail: str
    suggestion: str
    note: str
    source: str
    current_target: str


class AnnotationReviewList(BaseModel):
    """Every annotation-origin issue for a project."""

    total: int
    by_chapter: list[dict[str, Any]]
    items: list[AnnotationReviewItem]


@router.get("/review/items", response_model=AnnotationReviewList)
def review_items_from_annotations(pid: str, chapters: str | None = None) -> dict:
    """List only the translation problems the annotation pass found.

    ``chapters`` is a comma-separated filter, so an editor can work one chapter at a time.
    """
    require_project(pid)
    wanted: list[int] | None = None
    if chapters:
        wanted = []
        for part in chapters.split(","):
            part = part.strip()
            if part.isdigit():
                wanted.append(int(part))

    storage = read_storage_for(pid)
    try:
        if not storage.exists():
            return {"total": 0, "by_chapter": [], "items": []}

        from wenyi_core.review.annotation_review import collect, summary

        found = collect(storage, wanted)
        payload: list[dict[str, Any]] = []
        for item in found:
            loaded = storage.load_chapter(item.chapter)
            if loaded is None:
                continue
            segments = list(loaded.text_segments)
            if item.index >= len(segments):
                continue
            segment = segments[item.index]
            payload.append(
                {
                    "issue_key": item.key,
                    "chapter": item.chapter,
                    "index": item.index,
                    "annotation_id": item.annotation_id,
                    "anchor": str(item.issue.get("consistency", {}).get("key") or ""),
                    "detail": str(item.issue.get("detail") or ""),
                    "suggestion": str(item.issue.get("suggestion") or ""),
                    "note": _note_text(storage, item.annotation_id),
                    "source": segment.source,
                    "current_target": segment.target or "",
                }
            )
        return {"total": len(payload), "by_chapter": summary(found)["by_chapter"],
                "items": payload}
    finally:
        storage.close()


class AnnotationGenerateResult(BaseModel):
    """The handle returned when an annotation run is queued.

    Generation is asynchronous: one chapter can take minutes, longer than a browser request. The
    per-chapter outcome is reported through the task channel, so this only carries the handle.
    """

    job_id: str | None = None
    project_id: str | None = None
    kind: str = "annotation"
    status: str = "queued"

@router.post("/generate", response_model=AnnotationGenerateResult)
async def generate_annotations(pid: str) -> dict:
    """Queue the annotation pass for the whole book.

    Notes describe the book as a whole, so the run always covers every translated chapter; asking
    for one chapter would produce notes that cannot see the rest. Returns as soon as the job is
    accepted, because a book takes far longer than an HTTP request.
    """
    require_project(pid)
    storage = read_storage_for(pid)
    try:
        if not storage.exists():
            raise HTTPException(409, "Prepare the book before writing annotations")
        manifest = storage.load_manifest()
        chapters = [c for c in manifest.get("chapters") or [] if isinstance(c, dict)]
        if not chapters:
            raise HTTPException(409, "Prepare the book before writing annotations")
        translated = 0
        for entry in chapters:
            index = entry.get("index")
            if not isinstance(index, int):
                continue
            try:
                chapter = storage.load_chapter(index)
            except (KeyError, FileNotFoundError):
                continue
            if chapter is not None and any(s.target for s in chapter.text_segments):
                translated += 1
        if not translated:
            raise HTTPException(409, "Translate the book before annotating it")
    finally:
        storage.close()

    from .dependencies import start_job

    job = await start_job(pid, "annotation", params={})
    job_id = job.get("job_id") if isinstance(job, dict) else None
    return {
        "job_id": str(job_id) if job_id is not None else None,
        "project_id": pid,
        "kind": "annotation",
        "status": "queued",
    }


@router.get("/all", response_model=list[AnnotationPayload])
def list_all_annotations(pid: str) -> list[dict]:
    """Every note in the book, each carrying its chapter.

    The page no longer picks a chapter, so it needs one call that spans the book. Ordering is by
    chapter then by the note's position, which is also the order the export numbers them.
    """
    require_project(pid)
    storage = read_storage_for(pid)
    payload: list[dict] = []
    try:
        if not storage.exists():
            return payload
        manifest = storage.load_manifest()
        chapters = [c for c in manifest.get("chapters") or [] if isinstance(c, dict)]
        for entry in chapters:
            index = entry.get("index")
            if not isinstance(index, int):
                continue
            try:
                value = _load(storage, index)
            except Exception:  # noqa: BLE001 - a chapter without notes is normal
                continue
            paragraphs = _chapter_paragraphs(storage, index)
            order = {a.id: a for a in value.renumber(paragraphs)}
            for annotation in value.annotations:
                if annotation.is_analysis or annotation.id in order:
                    item = _to_payload(order.get(annotation.id, annotation))
                    item["chapter"] = index
                    payload.append(item)
    finally:
        storage.close()
    return payload


@router.get("/{ci}", response_model=AnnotationList)
def list_annotations(pid: str, ci: int) -> dict:
    """Every note for one chapter, renumbered against the current translation."""
    require_project(pid)
    storage = read_storage_for(pid)
    try:
        if not storage.exists():
            return {"chapter": ci, "annotations": []}
        value = _load(storage, ci)
        paragraphs = _chapter_paragraphs(storage, ci)
        order = {a.id: a for a in value.renumber(paragraphs)}
        payload = []
        for annotation in value.annotations:
            if annotation.is_analysis:
                payload.append(_to_payload(annotation))
            elif annotation.id in order:
                payload.append(_to_payload(order[annotation.id]))
        return {"chapter": ci, "annotations": payload}
    finally:
        storage.close()


@router.post("/{ci}", response_model=AnnotationPayload)
def create_annotation(pid: str, ci: int, body: AnnotationWrite) -> dict:
    """Add a note. Re-adding the same anchor replaces it rather than duplicating."""
    require_project(pid)
    storage = read_storage_for(pid)
    try:
        if not storage.exists():
            raise HTTPException(409, "Prepare the book before writing annotations")
        with storage.state_lock():
            if not body.note.strip():
                raise HTTPException(422, "A note needs text")
            value = _load(storage, ci)
            annotation = Annotation(
                chapter=ci,
                anchor=body.anchor,
                note=body.note,
                kind=body.kind,
                excerpt=body.excerpt,
                issue=body.issue,
            )
            value.add(annotation)
            value.renumber(_chapter_paragraphs(storage, ci))
            _save(storage, value)
            return _to_payload(annotation)

    finally:
        storage.close()

@router.patch("/{ci}/{annotation_id}", response_model=AnnotationPayload)
def patch_annotation(
    pid: str, ci: int, annotation_id: str, body: AnnotationPatch
) -> dict:
    """Edit the wording or the category of an existing note."""
    require_project(pid)
    storage = read_storage_for(pid)
    try:
        if not storage.exists():
            raise HTTPException(409, "Prepare the book before editing annotations")
        with storage.state_lock():
            value = _load(storage, ci)
            for annotation in value.annotations:
                if annotation.id != annotation_id:
                    continue
                if body.note is not None and body.note.strip() != annotation.note:
                    annotation.note = body.note.strip()
                    # Marks the wording as human-authored, so regeneration preserves it.
                    annotation.edited = True
                if body.kind is not None:
                    annotation.kind = body.kind
                value.renumber(_chapter_paragraphs(storage, ci))
                _save(storage, value)
                return _to_payload(annotation)
            raise HTTPException(404, "Annotation not found")
    finally:
        storage.close()


@router.delete("/{ci}/{annotation_id}")
def delete_annotation(pid: str, ci: int, annotation_id: str) -> dict:
    """Remove a note the editor does not want in the book."""
    require_project(pid)
    storage = read_storage_for(pid)
    try:
        if not storage.exists():
            raise HTTPException(409, "Prepare the book before editing annotations")
        with storage.state_lock():
            value = _load(storage, ci)
            if not value.remove(annotation_id):
                raise HTTPException(404, "Annotation not found")
            value.renumber(_chapter_paragraphs(storage, ci))
            _save(storage, value)
            return {"removed": annotation_id}
    finally:
        storage.close()


def _note_text(storage, annotation_id: str) -> str:
    """Look up the note body for display next to its issue."""
    for key in storage.list_artifacts("annotations/"):
        payload = storage.read_artifact(key)
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                continue
        if not isinstance(payload, dict):
            continue
        value = AnnotationSet.from_dict(payload)
        for annotation in value.annotations:
            if annotation.id == annotation_id:
                return annotation.note
    return ""

# ---------------------------------------------------------------- generation
