"""The public orchestration facade for workflow control.
Assemble runtime and preparation, translation, annotation, review, autofix and finalization
services. Route steps, order stages, choose lock scopes, forward
progress and propagate exceptions with consistent return structures.
All parsing, model calls, state I/O, pools, glossary operations, alignment, review state
machines, exports and accounting belong to domain services. This facade must not
directly depend on agents, ingest, glossary, assemble or ThreadPoolExecutor, nor read/write
state files.
Dependencies flow from CLI to Orchestrator, then Runtime/domain services, then
agents/ingest/glossary/assemble/RunStore. Lower layers must never import this module.
"""

from __future__ import annotations
from datetime import datetime, timezone

from collections.abc import Callable
from typing import Any

from wenyi_core.config import Config
from wenyi_core.events import ProgressFn
from wenyi_core.files.export_paths import NumberedOutput
from wenyi_core.storage import Storage

from .annotate.annotations import AnnotationService
from .autofix.review_autofix import ReviewAutofixService
from .customization import BookCustomization
from .finalize.finalization import AssemblyService
from .prepare.preparation import PreparationService
from .review.review_workflow import ReviewService
from .run.runtime import LLMClient, PipelineRuntime
from .translate.translation import TranslationService


class Orchestrator:
    """Assemble runtime/services and control only step routing and lock scopes."""

    # Optional stages and the complete workflow.
    ALL_STEPS = ("translate", "review", "assemble")

    def __init__(
        self,
        config: Config,
        client: LLMClient | None = None,
        storage: Storage | None = None,
        *,
        allow_glossary_notes: bool = False,
        mineru_token_resolver: Callable[[], str | None] | None = None,
        workflow_run_id: str | None = None,
        customization: BookCustomization | None = None,
    ):
        """Assemble shared runtime and domain services without domain I/O."""
        self.config = config
        self._runtime = PipelineRuntime(
            config,
            client=client,
            storage=storage,
            allow_glossary_notes=allow_glossary_notes,
            customization=customization,
        )
        self.client = self._runtime.client
        self._preparation = PreparationService(
            self._runtime, mineru_token_resolver=mineru_token_resolver
        )
        self._annotations = AnnotationService(self._runtime)
        self._translation = TranslationService(self._runtime, self._annotations)
        self._review = ReviewService(self._runtime, workflow_run_id=workflow_run_id)
        self._review_autofix = ReviewAutofixService(self._runtime, self._annotations)
        self._assembly = AssemblyService(self._runtime)

    # Public entry points.
    def prepare(self, input_path: str, *, progress: ProgressFn | None = None) -> Storage:
        """Parse input and locate state; initialize first runs under the book lock."""
        with self._runtime.track_workflow("prepare"):
            return self._preparation.prepare(input_path, progress=progress)

    def prepare_for_translation(
        self,
        input_path: str,
        *,
        progress: ProgressFn | None = None,
    ) -> Storage:
        """Complete all preparation without translating body text.
        Parse the document, detect language, optionally prescan chapters, analyze style and
        character voices, and optionally synthesize a synopsis. Initialized runs reuse persisted
        results; incomplete initialization is rebuilt on retry.
        """
        with self._runtime.track_workflow("prepare"):
            store = self._preparation.prepare(input_path, progress=progress)
            with store.lock():
                try:
                    self._preparation.activate(store, phase="translation")
                    self._preparation.ensure_understanding(store, progress=progress)
                    self._runtime.log_event(
                        store,
                        "translation_prepared",
                        input_path=input_path,
                        book_understanding=self.config.pipeline.book_understanding,
                    )
                finally:
                    self._runtime.usage.flush(store, scope="prepare")
            return store

    def run(
        self,
        input_path: str,
        *,
        only_chapter: int | None = None,
        progress: ProgressFn | None = None,
    ) -> Storage:
        """Prepare state and translate pending chapters under the book lock."""
        with self._runtime.track_workflow("translate"):
            store = self._preparation.prepare(input_path, progress=progress)
            with store.lock():
                return self._run_locked(
                    store,
                    only_chapter=only_chapter,
                    progress=progress,
                )

    def _run_locked(
        self,
        store: Storage,
        *,
        only_chapter: int | None,
        progress: ProgressFn | None,
    ) -> Storage:
        """Restore languages, validate chapter selection, build the synopsis and delegate
        translation.
        """
        try:
            manifest = store.load_manifest()
            chapter_indices = {chapter.get("index") for chapter in manifest.get("chapters", [])}
            if only_chapter is not None and only_chapter not in chapter_indices:
                available = sorted(index for index in chapter_indices if isinstance(index, int))
                valid_range = f"0–{available[-1]}" if available else "no translatable chapters"
                raise ValueError(
                    f"Chapter index {only_chapter} does not exist; available range: {valid_range}"
                )
            self._preparation.activate(store, phase="translation")
            book_synopsis = self._preparation.ensure_understanding(store, progress=progress)
            return self._translation.run(
                store,
                book_synopsis=book_synopsis,
                only_chapter=only_chapter,
                progress=progress,
            )
        finally:
            # Prescan can stop before translation's own usage checkpoint is reached.
            self._runtime.usage.flush(store, scope="translate")

    def run_review(
        self,
        input_path: str,
        *,
        progress: ProgressFn | None = None,
    ) -> dict[str, Any]:
        """Run complete review and publish autofix results when configured."""
        with self._runtime.track_workflow("review"):
            store = self._preparation.locate_existing(input_path, progress=progress)
            with store.lock():
                self._preparation.activate(store)
                terms = self._review.session_terms(store)
                outcome = self._run_review_locked(
                    store,
                    terms,
                    progress=progress,
                )
            return {
                "store": store,
                "review_issues": outcome.issues,
                "review_changes": outcome.changes,
                "review_result": outcome.result,
                "review_dir": outcome.run_dir,
            }

    def _run_review_locked(
        self,
        store: Storage,
        terms: Any,
        *,
        progress: ProgressFn | None,
    ) -> Any:
        """Run read-only review under the book lock, then enter the separate optional autofix
        publisher.
        """
        resumed = self._review_autofix.resume_pending(store, progress=progress)
        if resumed is not None:
            return resumed
        outcome = self._review.run_session(store, terms, progress=progress)
        if not self.config.pipeline.review_autofix:
            return outcome
        return self._review_autofix.run(store, outcome, terms, progress=progress)

    def run_annotations(
        self,
        input_path: str,
        *,
        only_chapter: int | None = None,
        progress: ProgressFn | None = None,
    ) -> dict[str, Any]:
        """Write reader notes for every translated chapter.

        Notes are an editor's aid, not part of the book, so this pass only reads the translation
        and writes ``annotations/`` artifacts. Export decides later which notes reach a reader.
        """
        with self._runtime.track_workflow("annotation"):
            store = self._preparation.locate_existing(input_path, progress=progress)
            try:
                with store.lock():
                    self._preparation.activate(store)
                    summary = self._annotate_locked(
                        store, only_chapter=only_chapter, progress=progress
                    )
            finally:
                # Notes cost model requests like any other step; without this the ledger would
                # under-report them, the opposite of the double-count the other workflows guard.
                self._runtime.usage.flush(store, scope="annotation")
            return {"store": store, **summary}

    def _annotate_locked(
        self,
        store: Storage,
        *,
        only_chapter: int | None = None,
        progress: ProgressFn | None,
    ) -> dict[str, Any]:
        """Annotate each chapter in turn, merging with whatever an editor already curated."""
        # Public building blocks: pipeline imports the package, not review internals.
        from wenyi_core import AnnotationSet, generate_chapter

        from wenyi_core.review.annotation_client import make_complete
        from wenyi_core.review.annotations import (
            artifact_key,
            run_artifact_key,
            run_index_key,
        )

        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        manifest = store.load_manifest()
        chapters = [c for c in manifest.get("chapters") or [] if isinstance(c, dict)]
        if only_chapter is not None:
            # The endpoint is per chapter; honouring it also keeps a rerun from touching notes
            # belonging to other chapters.
            chapters = [c for c in chapters if c.get("index") == only_chapter]
            if not chapters:
                raise ValueError(f"Chapter {only_chapter} does not exist")
        if not chapters:
            return {"chapters": 0, "accepted": 0, "rejected": 0}

        synopsis = ""
        try:
            analysis = store.read_artifact("analysis.json")
            if isinstance(analysis, dict):
                synopsis = str(analysis.get("book_synopsis") or "")
        except Exception:  # noqa: BLE001 - context is optional
            synopsis = ""

        glossary_terms: list[dict[str, str]] = []
        try:
            glossary_terms = [
                {"source": term.source, "target": term.target} for term in store.all_terms()
            ]
        except Exception:  # noqa: BLE001 - notes are still useful without the glossary
            glossary_terms = []

        complete = make_complete(self._runtime.client)
        system_template, user_template = self._annotation_templates()

        total_accepted = 0
        total_rejected = 0
        total_notes = 0
        for done, entry in enumerate(chapters, 1):
            index = entry.get("index")
            if not isinstance(index, int):
                continue
            chapter = store.load_chapter(index)
            if chapter is None:
                continue
            paragraphs = [segment.target or "" for segment in chapter.text_segments]
            if not any(paragraphs):
                continue

            result, stats = generate_chapter(
                chapter=index,
                paragraphs=paragraphs,
                sources=[segment.source or "" for segment in chapter.text_segments],
                complete=complete,
                system_template=system_template,
                user_template=user_template,
                synopsis=synopsis,
                chapter_title=str(
                    chapter.meta.get("title_translated") or chapter.title or f"第 {index} 章"
                ),
                chapter_digest=str(chapter.meta.get("source_digest") or ""),
                glossary=glossary_terms,
            )

            merged = self._merge_annotations(store, index, result, paragraphs, artifact_key)
            merged.renumber(paragraphs)
            payload = merged.to_dict()
            store.write_artifact(artifact_key(index), payload)
            # Snapshot before the next run can overwrite it, and keep the run list discoverable.
            store.write_artifact(run_artifact_key(run_id, index), payload)
            total_notes += len(payload.get("annotations") or [])

            total_accepted += stats.accepted
            total_rejected += len(stats.rejected)
            if progress is not None:
                progress(done, len(chapters), f"progress.stage.annotation:{index + 1}")

        store.write_artifact(
            run_index_key(run_id),
            {
                "run_id": run_id,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "chapters": len(chapters),
                "accepted": total_accepted,
                "rejected": total_rejected,
                "notes": total_notes,
                "synopsis_used": bool(synopsis),
            },
        )
        return {
            "chapters": len(chapters),
            "accepted": total_accepted,
            "rejected": total_rejected,
            "run_id": run_id,
        }

    def _merge_annotations(
        self,
        store: Storage,
        chapter: int,
        fresh: Any,
        paragraphs: list[str],
        artifact_key: Any,
    ) -> Any:
        """Keep what an editor already decided, add what the model newly found.

        Two things must survive a rerun: a note the editor accepted (otherwise the Touhou notes
        they chose would vanish), and a note whose wording they changed. Everything else is
        replaced by the fresh pass, which is the point of rerunning.
        """
        from wenyi_core.review.annotations import AnnotationSet

        existing = AnnotationSet(chapter=chapter)
        try:
            payload = store.read_artifact(artifact_key(chapter))
        except Exception:  # noqa: BLE001 - first run has nothing stored
            payload = None
        if isinstance(payload, dict):
            existing = AnnotationSet.from_dict(payload)
            existing.chapter = chapter

        suppressed = {s for s in existing.suppressed}
        kept = {a.id: a for a in existing.annotations}
        for annotation in fresh.annotations:
            # A note the editor deleted stays deleted; regenerating it would override them.
            if annotation.anchor in suppressed:
                continue
            previous = kept.get(annotation.id)
            if previous is None:
                continue
            # An editor's decisions outrank a regenerated note; a previous model output does not.
            annotation.accepted = previous.accepted or annotation.accepted
            annotation.optional = previous.optional or annotation.optional
            if previous.edited:
                annotation.note = previous.note
                annotation.edited = True
            kept.pop(annotation.id)

        merged = AnnotationSet(chapter=chapter)
        for annotation in fresh.annotations:
            merged.add(annotation)
        # Notes the fresh pass no longer produced but the editor accepted stay in the book.
        for annotation in kept.values():
            # Required categories are kept unless explicitly deleted; only optional ones need an
            # explicit accept, which is what makes Touhou notes opt-in.
            if annotation.accepted or annotation.edited or not annotation.optional:
                merged.add(annotation)

        return merged

    def _annotation_templates(self) -> tuple[str, str]:
        """Read the two prompt files shipped with the core package."""
        from importlib.resources import files

        base = files("wenyi_core.i18n.data").joinpath("tasks")
        return (
            base.joinpath("annotation_system.txt").read_text(encoding="utf-8"),
            base.joinpath("annotation_user.txt").read_text(encoding="utf-8"),
        )

    def run_assemble(
        self,
        input_path: str,
        *,
        out_format: str | None = None,
        out_path: str | NumberedOutput | None = None,
        progress: ProgressFn | None = None,
    ) -> dict[str, Any]:
        """Export an existing-state snapshot without waiting for ongoing whole-book
        translation.
        """
        with self._runtime.track_workflow("assemble"):
            store = self._preparation.locate_existing(input_path, progress=progress)
            self._runtime.log_event(
                store,
                "run_steps_started",
                steps=["assemble"],
                input_path=input_path,
            )
            outputs = self._assembly.assemble_snapshot(
                store,
                input_path=input_path,
                progress=progress,
                out_format=out_format,
                out_path=out_path,
            )
            self._runtime.log_event(
                store, "run_steps_finished", steps=["assemble"], outputs=outputs
            )
            return {
                "store": store,
                "output": outputs[0] if outputs else None,
                "outputs": outputs,
                "review_issues": [],
                "review_changes": [],
                "review_result": None,
                "review_dir": None,
            }

    def run_steps(
        self,
        input_path: str,
        steps,
        *,
        progress: ProgressFn | None = None,
        out_format: str | None = None,
        out_path: str | NumberedOutput | None = None,
    ) -> dict[str, Any]:
        """Run any requested subset of ALL_STEPS."""
        steps = set(steps)
        unknown = steps - set(self.ALL_STEPS)
        if unknown:
            raise ValueError("Unknown workflow steps: " + ", ".join(sorted(unknown)))
        with self._runtime.track_workflow("workflow"):
            run_steps_input = sorted(steps)
            if steps == {"review"}:
                reviewed = self.run_review(input_path, progress=progress)
                return {
                    "store": reviewed["store"],
                    "output": None,
                    "outputs": [],
                    "review_issues": reviewed["review_issues"],
                    "review_changes": reviewed["review_changes"],
                    "review_result": reviewed["review_result"],
                    "review_dir": reviewed["review_dir"],
                }
            if steps == {"assemble"}:
                return self.run_assemble(
                    input_path,
                    out_format=out_format,
                    out_path=out_path,
                    progress=progress,
                )

            if "translate" in steps:
                store = self.run(input_path, progress=progress)
            else:
                store = self._preparation.prepare(input_path, progress=progress)
                self._preparation.activate(store)
            with store.lock():
                return self._finish_steps_locked(
                    store,
                    input_path=input_path,
                    steps=steps,
                    run_steps_input=run_steps_input,
                    progress=progress,
                    out_format=out_format,
                    out_path=out_path,
                )

    def _finish_steps_locked(
        self,
        store: Storage,
        *,
        input_path: str,
        steps: set[str],
        run_steps_input: list[str],
        progress: ProgressFn | None,
        out_format: str | None,
        out_path: str | NumberedOutput | None,
    ) -> dict[str, Any]:
        """Delegate review and assembly under the book lock and return combined results."""
        self._runtime.log_event(
            store,
            "run_steps_started",
            steps=run_steps_input,
            input_path=input_path,
        )

        review_issues: list[dict] = []
        review_changes: list[dict] = []
        review_result: dict[str, Any] | None = None
        review_dir: str | None = None
        try:
            if "review" in steps:
                # Flush earlier stage deltas first so session usage.json contains only review calls.
                self._runtime.usage.flush(store, scope="pipeline")
                terms = self._review.session_terms(store)
                outcome = self._run_review_locked(
                    store,
                    terms,
                    progress=progress,
                )
                review_issues = outcome.issues
                review_changes = outcome.changes
                review_result = outcome.result
                review_dir = outcome.run_dir
                self._annotations.repair_fallbacks(store, progress=progress, objects_only=True)
        finally:
            self._runtime.usage.flush(store, scope="pipeline")

        outputs: list[str] = []
        if "assemble" in steps:
            outputs = self._assembly.assemble_live(
                store,
                input_path=input_path,
                progress=progress,
                out_format=out_format,
                out_path=out_path,
            )

        self._runtime.log_event(
            store,
            "run_steps_finished",
            steps=run_steps_input,
            outputs=outputs,
        )
        return {
            "store": store,
            "output": outputs[0] if outputs else None,
            "outputs": outputs,
            "review_issues": review_issues,
            "review_changes": review_changes,
            "review_result": review_result,
            "review_dir": review_dir,
        }

    def run_all(
        self,
        input_path: str,
        *,
        progress: ProgressFn | None = None,
        out_format: str | None = None,
        out_path: str | NumberedOutput | None = None,
    ) -> dict[str, Any]:
        """Translate, optionally review and assemble, returning combined results."""
        steps = {"translate", "assemble"}
        if self.config.pipeline.review:
            steps.add("review")
        return self.run_steps(
            input_path,
            steps,
            progress=progress,
            out_format=out_format,
            out_path=out_path,
        )
