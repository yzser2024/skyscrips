import { useEffect, useMemo, useState } from "react";
import { useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, isProjectBusy } from "../../api/client";
import { PageContainer, PageHeader } from "../../components/layout/AppLayout";
import { Button } from "../../components/ui/button";
import { Card, CardContent } from "../../components/ui/card";
import { ErrorNotice } from "../../components/ui/data";
import { Input, Label } from "../../components/ui/form";
import { useI18n } from "../../i18n";
import { cn } from "../../lib/utils";
import { toast } from "../../lib/toast";
import { useProjectQuery } from "../../lib/projectQuery";

/** One note as the API returns it. */
type Note = {
  id: string;
  chapter: number;
  anchor: string;
  excerpt: string;
  kind: string;
  note: string;
  number: number;
  issue: Record<string, unknown> | null;
};

const KINDS = ["reference", "institution", "term", "language", "plot", "character", "theme", "translation"];

/** Notes that belong in the book; the rest go to the analysis document. */
const READER_KINDS = new Set(["reference", "institution", "term", "language"]);

export default function AnnotationPage() {
  const { pid = "" } = useParams();
  return <ProjectAnnotations key={pid} pid={pid} />;
}

function ProjectAnnotations({ pid }: { pid: string }) {
  const tr = useI18n().t;
  const qc = useQueryClient();
  const [chapter, setChapter] = useState(1);
  const [selected, setSelected] = useState<string>();
  const [draft, setDraft] = useState("");
  // True while a whole-book run is outstanding.
  const [pending, setPending] = useState(false);

  // A selection from the previous chapter would leave the right panel empty.
  useEffect(() => {
    setSelected(undefined);
    setDraft("");
  }, [chapter]);

  const notes = useQuery({
    queryKey: ["annotations", pid, chapter],
    queryFn: () => api.listAnnotations(pid, chapter),
  });

  const issues = useQuery({
    queryKey: ["annotationIssues", pid],
    queryFn: () => api.listAnnotationIssues(pid),
  });

  const items = useMemo<Note[]>(() => notes.data?.annotations ?? [], [notes.data]);
  const current = items.find((item) => item.id === selected);

  const save = useMutation({
    mutationFn: (payload: { id: string; note: string }) =>
      api.patchAnnotation(pid, chapter, payload.id, { note: payload.note }),
    onSuccess: () => {
      toast.success(tr("annotations.saved"));
      qc.invalidateQueries({ queryKey: ["annotations", pid, chapter] });
    },
  });

  // Generation is a queued job: the POST only accepts it. The chapter travels with the request so
  // a later refresh targets the chapter that was queued, not whichever is on screen now.
  // One job annotates the whole book: notes see every chapter, so there is no chapter to pick.
  const generate = useMutation({
    mutationFn: () => api.generateAnnotations(pid),
    onSuccess: () => {
      toast.success(tr("annotations.queued"));
      setPending(true);
    },
  });

  // The project's own busy signal drives refreshes, the same way translation and review do. It
  // clears whether the job succeeded or failed, so the indicator cannot stick.
  const project = useProjectQuery(pid);

  useEffect(() => {
    if (!pending) return;
    if (isProjectBusy(project.data?.status)) return;
    qc.invalidateQueries({ queryKey: ["annotations", pid, chapter] });
    qc.invalidateQueries({ queryKey: ["annotationIssues", pid] });
    setPending(false);
  }, [project.data, pending, pid, chapter, qc]);

  const remove = useMutation({
    mutationFn: (id: string) => api.deleteAnnotation(pid, chapter, id),
    onSuccess: () => {
      toast.success(tr("annotations.removed"));
      setSelected(undefined);
      qc.invalidateQueries({ queryKey: ["annotations", pid, chapter] });
    },
  });

  const readerCount = items.filter((item) => READER_KINDS.has(item.kind)).length;

  return (
    <>
      <PageHeader title={tr("annotations.title")} />
      <PageContainer className="mx-auto w-full max-w-6xl space-y-4">
        <ErrorNotice error={notes.error || issues.error || save.error || remove.error || generate.error} />

        <Card>
          <CardContent className="p-4 space-y-3">
            <div className="flex flex-wrap items-end gap-3">
              <div>
                <Label htmlFor="annotation-chapter">{tr("annotations.chapter")}</Label>
                <Input
                  id="annotation-chapter"
                  type="number"
                  min={0}
                  className="mt-1 w-24"
                  value={chapter}
                  onChange={(event) => {
                    // Clearing the box would otherwise request chapter 0, which has no meaning.
                    const next = Number(event.target.value);
                    if (Number.isFinite(next) && next >= 1) setChapter(next);
                  }}
                />
              </div>
              <p className="text-sm text-muted-foreground">
                {tr("annotations.summary", {
                  total: items.length,
                  reader: readerCount,
                  issues: issues.data?.length ?? 0,
                })}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <Button onClick={() => generate.mutate()} disabled={generate.isPending}>
                {generate.isPending ? tr("annotations.generating") : tr("annotations.generate")}
              </Button>
              {pending ? (
                <p className="text-xs text-muted-foreground">{tr("annotations.runningBook")}</p>
              ) : null}
            </div>
            <p className="text-xs text-muted-foreground">{tr("annotations.hint")}</p>
          </CardContent>
        </Card>

        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
          <Card>
            <CardContent className="p-0">
              <ul className="divide-y divide-subtle">
                {items.map((item) => {
                  const active = item.id === selected;
                  const isReader = READER_KINDS.has(item.kind);
                  return (
                    <li key={item.id}>
                      <button
                        onClick={() => {
                          setSelected(item.id);
                          setDraft(item.note);
                        }}
                        className={cn(
                          "w-full px-4 py-3 text-left text-sm transition-colors",
                          active ? "bg-primary/10" : "hover:bg-hover",
                        )}
                      >
                        <span className="flex items-center justify-between gap-2">
                          <span className="font-medium">
                            {isReader && item.number ? `〔${item.number}〕` : "（分析）"}
                            {" "}
                            {item.excerpt || item.anchor.slice(0, 24)}
                          </span>
                          <span className="text-xs text-muted-foreground">{item.kind}</span>
                        </span>
                        <span className="mt-1 block text-xs text-muted-foreground line-clamp-2">
                          {item.note}
                        </span>
                      </button>
                    </li>
                  );
                })}
                {!items.length && (
                  <li className="p-6 text-center text-sm text-muted-foreground">
                    {tr("annotations.empty")}
                  </li>
                )}
              </ul>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="p-4 space-y-3">
              {current ? (
                <>
                  <div>
                    <Label>{tr("annotations.anchor")}</Label>
                    <p className="mt-1 rounded-md bg-surface p-3 text-sm">{current.excerpt || current.anchor}</p>
                  </div>
                  <div>
                    <Label htmlFor="annotation-note">{tr("annotations.body")}</Label>
                    <textarea
                      id="annotation-note"
                      className="mt-1 min-h-32 w-full rounded-md border border-border bg-transparent p-3 text-sm"
                      value={draft}
                      onChange={(event) => setDraft(event.target.value)}
                    />
                  </div>
                  {current.issue ? (
                    <div className="rounded-md border border-border p-3 text-sm">
                      <p className="font-medium">{tr("annotations.attachedIssue")}</p>
                      <p className="mt-1 text-muted-foreground">{String(current.issue.detail ?? "")}</p>
                      <p className="mt-1">{String(current.issue.suggestion ?? "")}</p>
                    </div>
                  ) : null}
                  <div className="flex flex-wrap gap-2">
                    <Button
                      onClick={() => save.mutate({ id: current.id, note: draft })}
                      disabled={save.isPending || draft.trim() === current.note}
                    >
                      {tr("common.save")}
                    </Button>
                    <Button
                      variant="outline"
                      onClick={() => remove.mutate(current.id)}
                      disabled={remove.isPending}
                    >
                      {tr("annotations.remove")}
                    </Button>
                  </div>
                </>
              ) : (
                <p className="p-6 text-center text-sm text-muted-foreground">
                  {tr("annotations.pickOne")}
                </p>
              )}
            </CardContent>
          </Card>
        </div>

        <Card>
          <CardContent className="p-4 space-y-2">
            <p className="text-sm font-medium">{tr("annotations.reviewTitle")}</p>
            <p className="text-xs text-muted-foreground">{tr("annotations.reviewHint")}</p>
            <ul className="space-y-2">
              {(issues.data ?? []).map((issue) => (
                <li key={issue.annotation_id} className="rounded-md border border-border p-3 text-sm">
                  <p className="font-medium">
                    第 {issue.chapter} 章 · {issue.anchor.slice(0, 20)}
                  </p>
                  <p className="mt-1 text-muted-foreground">{issue.detail}</p>
                  <p className="mt-1">{issue.suggestion}</p>
                </li>
              ))}
              {!(issues.data ?? []).length && (
                <li className="p-4 text-center text-sm text-muted-foreground">
                  {tr("annotations.noIssues")}
                </li>
              )}
            </ul>
          </CardContent>
        </Card>
      </PageContainer>
    </>
  );
}

const KIND_LABELS = KINDS;
