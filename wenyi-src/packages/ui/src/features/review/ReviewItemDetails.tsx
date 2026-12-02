import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { TranslationDiff } from "../proofreading/TranslationDiff";
import { useI18n } from "../../i18n";
import type { Conflict, ReviewItem, ReviewLocation } from "../../api/types";
import { api } from "../../api/client";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { StructuredData } from "../../components/ui/data";
import { errorMessage } from "../../lib/error-codes";
import { toast } from "../../lib/toast";
import { text } from "./reviewData";

/** A terminology issue names a term; find the unresolved glossary conflict for it. */
function conflictFor(item: ReviewItem, conflicts: Conflict[]): Conflict | undefined {
  if (!conflicts.length) return undefined;
  // The issue payload carries the source term under one of these keys.
  const issue = item.issue || {};
  const candidates = ["source", "term", "source_term", "existing", "source_text"]
    .map((key) => issue[key])
    .filter((value): value is string => typeof value === "string" && !!value.trim());
  if (!candidates.length) return undefined;
  for (const candidate of candidates) {
    const hit = conflicts.find((conflict) => conflict.source === candidate);
    if (hit) return hit;
  }
  return undefined;
}

/** Inline glossary-conflict arbitration, so evidence and decision live together. */
function ConflictDecision({
  pid,
  conflict,
  onResolved,
}: {
  pid: string;
  conflict: Conflict;
  onResolved?: () => void;
}) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const resolve = useMutation({
    mutationFn: (decision: "current" | "proposed") =>
      api.resolveConflict(pid, conflict.id, { decision }),
    onSuccess: () => {
      toast.success(t("glossary.conflictResolved"));
      void qc.invalidateQueries({ queryKey: ["review-runs", pid] });
      void qc.invalidateQueries({ queryKey: ["conflicts", pid] });
      onResolved?.();
    },
    onError: (error) => toast.error(errorMessage(error, t)),
  });
  return (
    <div className="space-y-2 rounded-md border border-warning/40 bg-warning/10 p-3">
      <p className="text-xs text-muted-foreground">{t("review.terminologyDecision")}</p>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        <span className="font-medium select-text">{conflict.source}</span>
        <span className="text-muted-foreground">
          {t("glossary.current")}
          <span className="ml-1 select-text text-foreground">
            {conflict.existing_target || "—"}
          </span>
        </span>
        <span className="text-muted-foreground">
          {t("glossary.aiSuggestion")}
          <span className="ml-1 select-text text-foreground">
            {conflict.proposed_target || "—"}
          </span>
        </span>
        <span className="ml-auto flex gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={resolve.isPending}
            onClick={() => resolve.mutate("current")}
          >
            {t("glossary.keepCurrent")}
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={resolve.isPending}
            onClick={() => resolve.mutate("proposed")}
          >
            {t("glossary.acceptSuggestion")}
          </Button>
        </span>
      </div>
    </div>
  );
}

/** Generate a full replacement paragraph from the review issues, then apply it.

A review issue's `suggestion` is prose guidance ("change A to B"), never a translation,
so it cannot be written back verbatim. This asks the backend to rewrite the paragraph,
shows the result for review, and only then saves it through the manual-edit endpoint,
which keeps revision history and guards against a concurrent change.
*/
export function ApplySuggestion({
  pid,
  rid,
  item,
}: {
  pid: string;
  rid: string;
  item: ReviewItem;
}) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  // Keep the model output so Restore returns to the generated revision instead of
  // discarding it and forcing another (billable) generation.
  const [generated, setGenerated] = useState("");
  // Baseline for the comparison: the first machine translation, so a paragraph that was
  // already hand-edited still shows what this revision changes relative to the original.
  const [baseline, setBaseline] = useState("");
  const chapter = item.location?.chapter;
  const segmentIndex = item.location?.segment_index;
  const current = text(item.location?.current_target);
  const applicable =
    typeof chapter === "number" &&
    typeof segmentIndex === "number" &&
    item.status !== "fixed";
  const generate = useMutation({
    mutationFn: (instructions: string) => api.fixIssue(pid, rid, item.id, instructions),
    onSuccess: (result) => {
      setDraft(result.after);
      setGenerated(result.after);
      setBaseline(result.original || current);
      setEditing(true);
    },
    onError: (error) => toast.error(errorMessage(error, t)),
  });
  const save = useMutation({
    mutationFn: (target: string) =>
      api.editSegment(
        pid,
        chapter as number,
        segmentIndex as number,
        target,
        current || null,
        [item.id],
      ),
    onSuccess: () => {
      toast.success(t("review.applySucceeded"));
      setEditing(false);
      void qc.invalidateQueries({ queryKey: ["review-runs", pid] });
      void qc.invalidateQueries({ queryKey: ["chapters", pid] });
      void qc.invalidateQueries({ queryKey: ["workflow", pid] });
    },
    onError: (error) => toast.error(errorMessage(error, t)),
  });
  if (!applicable) return null;
  const busy = generate.isPending || save.isPending;
  return (
    <div className="space-y-2 rounded-md border border-subtle bg-surface p-3">
      <p className="text-xs text-muted-foreground">{t("review.applySuggestionHint")}</p>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          disabled={busy}
          onClick={() => generate.mutate("")}
        >
          {generate.isPending ? t("review.applyGenerating") : t("review.applyGenerate")}
        </Button>
        {editing && (
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => setEditing(false)}
          >
            {t("review.applyEditCancel")}
          </Button>
        )}
      </div>
      {editing && (
        <div className="space-y-2">
          <p className="text-xs text-muted-foreground">{t("review.applyReviewHint")}</p>
          {draft && (baseline || current) === draft && (
            <p className="rounded-md border border-status-warning-border bg-status-warning px-2 py-1 text-xs text-status-warning-foreground">
              {t("review.applyIdentical")}
            </p>
          )}
          {draft && (
            <TranslationDiff before={baseline || current} after={draft} />
          )}
          <textarea
            className="min-h-32 w-full resize-y rounded-md border border-subtle bg-background p-2 text-sm [overflow-wrap:anywhere]"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            aria-label={t("review.applyEditLabel")}
          />
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              disabled={busy || !draft.trim()}
              onClick={() => save.mutate(draft)}
            >
              {t("review.applyEditSave")}
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={busy || !generated}
              onClick={() => setDraft(generated)}
            >
              {t("review.applyRestoreGenerated")}
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={busy || !(baseline || current)}
              onClick={() => setDraft(baseline || current)}
            >
              {t("review.applyRestoreOriginal")}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}


export function ReviewItemDetails({
  pid,
  item,
}: {
  pid: string;
  item: ReviewItem;
}) {
  const { t } = useI18n();
  const conflicts = useQuery({
    queryKey: ["conflicts", pid],
    queryFn: () => api.listConflicts(pid),
    enabled: (item.type || "").toLowerCase() === "terminology",
  });
  const conflict = conflictFor(item, conflicts.data || []);
  const supporting = (item.evidence || []).filter(
    (location) =>
      location.chapter !== item.location?.chapter ||
      location.segment_index !== item.location?.segment_index,
  );
  return (
    <div className="mt-4 space-y-5 text-sm">
      {conflict && <ConflictDecision pid={pid} conflict={conflict} />}
      {item.location && (
        <section className="space-y-2">
          <h4 className="font-medium">{t("review.currentTexts")}</h4>
          <Passage location={item.location} />
          <Link
            className="inline-block underline underline-offset-4"
            to={`/projects/${pid}/proofreading/${item.location.chapter}?segment=${item.location.segment_index}`}
          >
            {t("review.openProofreading")}
          </Link>
        </section>
      )}
      {item.suggestion && (
        <p className="select-text whitespace-pre-wrap [overflow-wrap:anywhere]">
          {item.suggestion}
        </p>
      )}
      {!!item.changes?.length && (
        <section className="space-y-2">
          <h4 className="font-medium">{t("review.suggestedTranslation")}</h4>
          {item.changes.map((change, index) => (
            <p
              key={index}
              className="select-text rounded-md bg-surface p-3 whitespace-pre-wrap [overflow-wrap:anywhere]"
            >
              {text(change.suggested_target) || t("review.emptyTranslation")}
            </p>
          ))}
        </section>
      )}
      {!!item.publications?.length && (
        <section className="space-y-3">
          <h4 className="font-medium">{t("review.publication")}</h4>
          {item.publications.map((record, index) => {
            const applied = record.status === "applied";
            const failed =
              record.status === "failed" || record.status === "not_applied";
            const publication =
              record.publication && typeof record.publication === "object"
                ? (record.publication as Record<string, unknown>)
                : {};
            const published = applied && publication.status === "applied";
            const before = published ? publication.before : record.before;
            const after = published ? publication.target : record.after;
            const reason = publication.reason || record.reason;
            return (
              <div key={index} className="space-y-3 rounded-md border border-subtle p-3">
                <Badge
                  variant={
                    applied ? "success" : failed ? "destructive" : "secondary"
                  }
                >
                  {t(
                    applied
                      ? "review.fixed"
                      : failed
                        ? "review.failed"
                        : record.status === "not_applied_no_net_change"
                          ? "review.unchanged"
                          : "review.pending",
                  )}
                </Badge>
                {failed && (
                  <p className="text-muted-foreground">
                    {t(
                      reason === "formal_target_changed"
                        ? "review.targetChanged"
                        : "review.publicationFailed",
                    )}
                  </p>
                )}
                <div className="grid grid-cols-2 gap-4">
                  {typeof before === "string" && (
                    <TextBlock
                      label={t("review.beforeRevision")}
                      value={before}
                    />
                  )}
                  {typeof after === "string" && (
                    <TextBlock
                      label={t(
                        published
                          ? "review.writtenTranslation"
                          : applied
                            ? "review.revisionText"
                            : "review.proposedText",
                      )}
                      value={after}
                    />
                  )}
                </div>
              </div>
            );
          })}
        </section>
      )}
      {!!supporting.length && (
        <section className="space-y-3">
          <h4 className="font-medium">{t("review.supportingPassages")}</h4>
          {supporting.map((location) => (
            <div
              key={`${location.chapter}:${location.segment_index}`}
              className="space-y-2"
            >
              <p className="text-xs text-muted-foreground">
                {t("review.paragraph", {
                  title: location.chapter_title,
                  number: location.text_index + 1,
                })}
              </p>
              <Passage location={location} />
            </div>
          ))}
        </section>
      )}
      {item.issue?.evidence != null && (
        <StructuredData value={item.issue.evidence} />
      )}
    </div>
  );
}

function Passage({ location }: { location: ReviewLocation }) {
  const { t } = useI18n();
  return (
    <div className="grid grid-cols-2 gap-4 rounded-md bg-surface p-3">
      <TextBlock label={t("common.source")} value={location.source} />
      <TextBlock
        label={t("common.translation")}
        value={location.current_target ?? t("common.pending")}
      />
    </div>
  );
}

function TextBlock({ label, value }: { label: string; value: string }) {
  const { t } = useI18n();
  return (
    <div className="min-w-0 space-y-1">
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="select-text whitespace-pre-wrap leading-relaxed [overflow-wrap:anywhere]">
        {value || t("review.emptyTranslation")}
      </p>
    </div>
  );
}
