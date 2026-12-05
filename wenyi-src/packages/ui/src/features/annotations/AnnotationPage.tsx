/** Annotation review page.
 *
 * Notes cover the whole book, so the page has no chapter picker. It offers:
 *   - a type filter and a scrollable list;
 *   - the two export switches (plot analysis, derivative-work notes) that decide what the book
 *     contains;
 *   - a sort toggle, batch selection with rework, and per-note type changes;
 *   - a history view of past generation runs.
 */
import { useEffect, useMemo, useState } from "react";
import { useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, isProjectBusy } from "../../api/client";
import { PageContainer, PageHeader } from "../../components/layout/AppLayout";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Card, CardContent } from "../../components/ui/card";
import { ErrorNotice } from "../../components/ui/data";
import { Label, Switch, Textarea } from "../../components/ui/form";
import { useI18n } from "../../i18n";
import { cn } from "../../lib/utils";
import { toast } from "../../lib/toast";
import { useProjectQuery } from "../../lib/projectQuery";

type Note = {
  id: string;
  chapter: number;
  kind: string;
  anchor: string;
  excerpt: string;
  note: string;
  number: number;
  optional: boolean;
  accepted: boolean;
  issue: { detail: string; suggestion: string } | null;
};

const KINDS = [
  "reference",
  "institution",
  "term",
  "language",
  "touhou",
  "plot",
  "character",
  "theme",
  "translation",
];

/** Kinds that explain the work rather than the world. */
const ANALYSIS_KINDS = new Set(["plot", "character", "theme", "translation"]);

/** Literal message keys per kind: `tr` accepts the key union, not a template string. */
const KIND_KEYS = {
  reference: "annotations.kind.reference",
  institution: "annotations.kind.institution",
  term: "annotations.kind.term",
  language: "annotations.kind.language",
  touhou: "annotations.kind.touhou",
  plot: "annotations.kind.plot",
  character: "annotations.kind.character",
  theme: "annotations.kind.theme",
  translation: "annotations.kind.translation",
} as const;

type KindKey = keyof typeof KIND_KEYS;

export default function AnnotationPage() {
  const { pid = "" } = useParams();
  return <ProjectAnnotations key={pid} pid={pid} />;
}

function ProjectAnnotations({ pid }: { pid: string }) {
  const tr = useI18n().t;
  const qc = useQueryClient();
  const [selected, setSelected] = useState<string>();
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState(false);
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [sortBy, setSortBy] = useState<"chapter" | "kind">("chapter");
  const [batch, setBatch] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [instruction, setInstruction] = useState("");
  const [showRuns, setShowRuns] = useState(false);
  // Proposals come back from the model; the editor adopts them one by one.
  const [reworked, setReworked] = useState<Note[]>([]);

  const notes = useQuery({
    queryKey: ["annotations", pid],
    queryFn: () => api.listAllAnnotations(pid),
  });
  const issues = useQuery({
    queryKey: ["annotationIssues", pid],
    queryFn: () => api.listAnnotationIssues(pid),
  });
  const settings = useQuery({
    queryKey: ["annotationSettings", pid],
    queryFn: () => api.getAnnotationSettings(pid),
  });
  const runs = useQuery({
    queryKey: ["annotationRuns", pid],
    queryFn: () => api.listAnnotationRuns(pid),
    enabled: showRuns,
  });

  // Translation problems live in the issue section; showing them twice only confuses the list.
  const visible = useMemo<Note[]>(() => {
    const all = (notes.data ?? []).filter((item) => item.kind !== "translation");
    const filtered =
      kindFilter === "all" ? all : all.filter((item) => item.kind === kindFilter);
    const sorted = [...filtered];
    if (sortBy === "kind") {
      sorted.sort((a, b) => a.kind.localeCompare(b.kind) || a.chapter - b.chapter || a.number - b.number);
    } else {
      sorted.sort((a, b) => a.chapter - b.chapter || a.number - b.number);
    }
    return sorted;
  }, [notes.data, kindFilter, sortBy]);

  const current = visible.find((item) => item.id === selected);

  const save = useMutation({
    mutationFn: (payload: { id: string; note: string; chapter: number }) =>
      api.patchAnnotation(pid, payload.chapter, payload.id, { note: payload.note }),
    onSuccess: () => {
      toast.success(tr("annotations.saved"));
      qc.invalidateQueries({ queryKey: ["annotations", pid] });
    },
  });

  const setKind = useMutation({
    mutationFn: (payload: { id: string; chapter: number; kind: string }) =>
      api.setAnnotationKind(pid, payload.chapter, payload.id, payload.kind),
    onSuccess: () => {
      toast.success(tr("annotations.kindUpdated"));
      qc.invalidateQueries({ queryKey: ["annotations", pid] });
    },
  });

  const generate = useMutation({
    mutationFn: () => api.generateAnnotations(pid),
    onSuccess: () => {
      toast.success(tr("annotations.queued"));
      setPending(true);
    },
  });

  const project = useProjectQuery(pid);

  useEffect(() => {
    if (!pending) return;
    if (isProjectBusy(project.data?.status)) return;
    qc.invalidateQueries({ queryKey: ["annotations", pid] });
    qc.invalidateQueries({ queryKey: ["annotationIssues", pid] });
    qc.invalidateQueries({ queryKey: ["annotationRuns", pid] });
    setPending(false);
  }, [project.data, pending, pid, qc]);

  const remove = useMutation({
    mutationFn: (target: { id: string; chapter: number }) =>
      api.deleteAnnotation(pid, target.chapter, target.id),
    onSuccess: () => {
      toast.success(tr("annotations.removed"));
      setSelected(undefined);
      qc.invalidateQueries({ queryKey: ["annotations", pid] });
    },
  });

  const saveSettings = useMutation({
    mutationFn: (body: {
      include_plot?: boolean;
      include_optional?: boolean;
      fandom?: string;
    }) => api.patchAnnotationSettings(pid, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["annotationSettings", pid] });
    },
  });

  const rework = useMutation({
    mutationFn: () => api.reworkAnnotations(pid, [...picked], instruction),
    onSuccess: (proposals) => {
      if (!proposals.length) {
        toast.error(tr("annotations.reworkEmpty"));
        return;
      }
      toast.success(tr("annotations.reworkReady", { count: proposals.length }));
      setReworked(proposals);
    },
  });


  const pickAll = () =>
    setPicked(new Set(visible.filter((item) => item.kind !== "translation").map((item) => item.id)));

  const togglePick = (id: string) => {
    const next = new Set(picked);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setPicked(next);
  };

  const issueCount = issues.data?.length ?? 0;
  const includePlot = settings.data?.include_plot ?? false;
  const includeOptional = settings.data?.include_optional ?? false;
  // Mirrors exportable(): a translation problem never enters the book, and each class needs its
  // switch. Anything else here would make the count disagree with the file the reader gets.
  const inBookCount = (notes.data ?? []).filter((item) => {
    if (item.kind === "translation") return false;
    if (item.kind === "touhou") return includeOptional;
    if (ANALYSIS_KINDS.has(item.kind)) return includePlot;
    return true;
  }).length;
  const fandom = settings.data?.fandom ?? "";

  return (
    <>
      <PageHeader title={tr("annotations.title")} />
      <PageContainer className="mx-auto w-full max-w-6xl space-y-4">
        <ErrorNotice
          error={
            notes.error ||
            issues.error ||
            save.error ||
            remove.error ||
            generate.error ||
            settings.error ||
            saveSettings.error ||
            rework.error
          }
        />

        <Card>
          <CardContent className="space-y-3 p-4">
            <div className="flex flex-wrap items-end justify-between gap-3">
              <div className="space-y-1">
                <p className="text-sm text-muted-foreground">
                  {tr("annotations.summary", {
                    total: (notes.data ?? []).length,
                    reader: inBookCount,
                    issues: issueCount,
                  })}
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <Button onClick={() => generate.mutate()} disabled={generate.isPending}>
                    {generate.isPending
                      ? tr("annotations.generating")
                      : tr("annotations.generate")}
                  </Button>
                  {pending ? (
                    <span className="text-xs text-muted-foreground">
                      {tr("annotations.runningBook")}
                    </span>
                  ) : null}
                </div>
              </div>

              <div className="flex flex-wrap items-end gap-2">
                <div className="space-y-1">
                  <Label htmlFor="annotation-kind">{tr("annotations.filterKind")}</Label>
                  <select
                    id="annotation-kind"
                    className="h-9 rounded-md border border-border bg-transparent px-2 text-sm"
                    value={kindFilter}
                    onChange={(event) => setKindFilter(event.target.value)}
                  >
                    <option value="all">{tr("annotations.filterAll")}</option>
                    {KINDS.map((kind) => (
                      <option key={kind} value={kind}>
                        {tr(KIND_KEYS[kind as KindKey] ?? "annotations.kind.reference")}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="space-y-1">
                  <Label htmlFor="annotation-sort">{tr("annotations.sortBy")}</Label>
                  <select
                    id="annotation-sort"
                    className="h-9 rounded-md border border-border bg-transparent px-2 text-sm"
                    value={sortBy}
                    onChange={(event) => setSortBy(event.target.value as "chapter" | "kind")}
                  >
                    <option value="chapter">{tr("annotations.sortChapter")}</option>
                    <option value="kind">{tr("annotations.sortKind")}</option>
                  </select>
                </div>
                <Button
                  variant="secondary"
                  onClick={() => {
                    setBatch(!batch);
                    setPicked(new Set());
                    setReworked([]);
                  }}
                >
                  {batch ? tr("annotations.batchExit") : tr("annotations.batch")}
                </Button>
                <Button variant="secondary" onClick={() => setShowRuns(!showRuns)}>
                  {showRuns ? tr("annotations.hideRuns") : tr("annotations.showRuns")}
                </Button>
              </div>
            </div>

            <div className="grid gap-2 sm:grid-cols-2">
              <label className="flex items-center justify-between gap-3 rounded-md border border-border px-3 py-2">
                <span className="text-sm">{tr("annotations.includePlot")}</span>
                <Switch
                  checked={settings.data?.include_plot ?? false}
                  onCheckedChange={(checked) => saveSettings.mutate({ include_plot: checked })}
                />
              </label>
              <div className="flex items-center justify-between gap-3 rounded-md border border-border px-3 py-2">
                <div className="min-w-0 space-y-1">
                  <span className="block text-sm">
                    {fandom
                      ? tr("annotations.includeFandom", { fandom })
                      : tr("annotations.includeOptional")}
                  </span>
                  <input
                    className="w-full max-w-48 rounded border border-border bg-transparent px-2 py-1 text-xs"
                    placeholder={tr("annotations.fandomPlaceholder")}
                    defaultValue={fandom}
                    onBlur={(event) => {
                      const next = event.target.value.trim();
                      if (next !== fandom) saveSettings.mutate({ fandom: next });
                    }}
                  />
                </div>
                <Switch
                  checked={settings.data?.include_optional ?? false}
                  onCheckedChange={(checked) => saveSettings.mutate({ include_optional: checked })}
                />
              </div>
            </div>
            <p className="text-xs text-muted-foreground">{tr("annotations.hint")}</p>
          </CardContent>
        </Card>

        {showRuns ? (
          <Card>
            <CardContent className="p-0">
              <ul className="divide-y divide-subtle">
                {(runs.data ?? []).map((run) => (
                  <li key={run.run_id} className="flex items-center justify-between px-4 py-2 text-sm">
                    <span className="font-medium">{run.run_id}</span>
                    <span className="text-xs text-muted-foreground">
                      {tr("annotations.runLine", {
                        notes: run.notes,
                        accepted: run.accepted,
                        chapters: run.chapters,
                      })}
                    </span>
                  </li>
                ))}
                {!(runs.data ?? []).length ? (
                  <li className="p-4 text-center text-sm text-muted-foreground">
                    {tr("annotations.noRuns")}
                  </li>
                ) : null}
              </ul>
            </CardContent>
          </Card>
        ) : null}

        {batch ? (
          <Card>
            <CardContent className="space-y-2 p-4">
              <div className="flex flex-wrap items-center gap-2">
                <Button variant="secondary" onClick={pickAll}>
                  {tr("annotations.selectAll")}
                </Button>
                <Button variant="secondary" onClick={() => setPicked(new Set())}>
                  {tr("annotations.selectNone")}
                </Button>
                <span className="text-xs text-muted-foreground">
                  {tr("annotations.picked", { count: picked.size })}
                </span>
              </div>
              <Textarea
                className="min-h-20"
                placeholder={tr("annotations.reworkInstruction")}
                value={instruction}
                onChange={(event) => setInstruction(event.target.value)}
              />
              <div className="flex flex-wrap gap-2">
                <Button
                  onClick={() => rework.mutate()}
                  disabled={!picked.size || !instruction.trim() || rework.isPending}
                >
                  {rework.isPending ? tr("annotations.reworking") : tr("annotations.rework")}
                </Button>
                <span className="text-xs text-muted-foreground">{tr("annotations.reworkHint")}</span>
              </div>
              {reworked.length ? (
                <ul className="space-y-2 rounded-md border border-border p-3 text-sm">
                  {reworked.map((item) => (
                    <li key={item.id} className="space-y-1">
                      <p className="text-xs text-muted-foreground">
                        {tr("annotations.chapterShort", { chapter: item.chapter })} · {item.kind}
                      </p>
                      <p>{item.note}</p>
                      <Button
                        variant="secondary"
                        onClick={() =>
                          save.mutate({ id: item.id, note: item.note, chapter: item.chapter })
                        }
                      >
                        {tr("annotations.adopt")}
                      </Button>
                    </li>
                  ))}
                </ul>
              ) : null}
            </CardContent>
          </Card>
        ) : null}

        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
          <Card>
            <CardContent className="p-0">
              <ul className="max-h-[32rem] divide-y divide-subtle overflow-y-auto">
                {visible.map((item) => {
                  const active = item.id === selected;
                  const isReader = !ANALYSIS_KINDS.has(item.kind);
                  return (
                    <li key={item.id} className="flex items-start gap-2 px-2">
                      {batch ? (
                        <input
                          type="checkbox"
                          checked={picked.has(item.id)}
                          onChange={() => togglePick(item.id)}
                          onClick={(event) => event.stopPropagation()}
                          className="mt-4 shrink-0"
                          aria-label={item.excerpt || item.anchor}
                        />
                      ) : null}
                      <button
                        onClick={() => {
                          setSelected(item.id);
                          setDraft(item.note);
                        }}
                        className={cn(
                          "w-full px-2 py-3 text-left text-sm transition-colors",
                          active ? "bg-primary/10" : "hover:bg-hover",
                        )}
                      >
                        <span className="flex items-center justify-between gap-2">
                          <span className="font-medium">
                            {isReader && item.number ? `〔${item.number}〕` : "（分析）"}{" "}
                            {item.excerpt || item.anchor.slice(0, 24)}
                          </span>
                          <span className="shrink-0 text-xs text-muted-foreground">
                            {tr("annotations.chapterShort", { chapter: item.chapter })} · {item.kind}
                          </span>
                        </span>
                        <span className="mt-1 block text-xs text-muted-foreground line-clamp-2">
                          {item.note}
                        </span>
                      </button>
                    </li>
                  );
                })}
                {!visible.length ? (
                  <li className="p-6 text-center text-sm text-muted-foreground">
                    {tr("annotations.empty")}
                  </li>
                ) : null}
              </ul>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="space-y-3 p-4">
              {current ? (
                <>
                  <div>
                    <Label>{tr("annotations.anchor")}</Label>
                    <p className="mt-1 rounded-md bg-surface p-3 text-sm">
                      {current.excerpt || current.anchor}
                    </p>
                  </div>
                  <div>
                    <Label htmlFor="annotation-kind-field">{tr("annotations.kind")}</Label>
                    <select
                      id="annotation-kind-field"
                      className="mt-1 h-9 w-full rounded-md border border-border bg-transparent px-2 text-sm"
                      value={current.kind}
                      onChange={(event) =>
                        setKind.mutate({
                          id: current.id,
                          chapter: current.chapter,
                          kind: event.target.value,
                        })
                      }
                    >
                      {KINDS.map((kind) => (
                        <option key={kind} value={kind}>
                          {tr(KIND_KEYS[kind as KindKey] ?? "annotations.kind.reference")}
                        </option>
                      ))}
                    </select>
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
                      <p className="mt-1 text-muted-foreground">
                        {String(current.issue.detail ?? "")}
                      </p>
                      <p className="mt-1">{String(current.issue.suggestion ?? "")}</p>
                    </div>
                  ) : null}
                  <div className="flex flex-wrap gap-2">
                    <Button
                      onClick={() =>
                        save.mutate({
                          id: current.id,
                          note: draft,
                          chapter: current.chapter,
                        })
                      }
                    >
                      {tr("annotations.save")}
                    </Button>
                    <Button
                      variant="secondary"
                      onClick={() => remove.mutate({ id: current.id, chapter: current.chapter })}
                    >
                      {tr("annotations.delete")}
                    </Button>
                    {current.optional ? (
                      <Badge variant="info">{tr("annotations.optionalBadge")}</Badge>
                    ) : null}
                  </div>
                </>
              ) : (
                <p className="text-sm text-muted-foreground">{tr("annotations.pickOne")}</p>
              )}
            </CardContent>
          </Card>
        </div>

        <Card>
          <CardContent className="space-y-2 p-4">
            <p className="text-sm font-medium">{tr("annotations.issueSection")}</p>
            <p className="text-xs text-muted-foreground">{tr("annotations.issueHint")}</p>
            <ul className="space-y-2 text-sm">
              {(issues.data ?? []).map((issue) => (
                <li key={`${issue.chapter}-${issue.anchor}`} className="rounded-md border border-border p-3">
                  <p className="text-xs text-muted-foreground">
                    {tr("annotations.chapterShort", { chapter: issue.chapter })} ·{" "}
                    {issue.anchor.slice(0, 20)}
                  </p>
                  <p className="mt-1">{issue.detail}</p>
                  <p className="mt-1 text-muted-foreground">{issue.suggestion}</p>
                </li>
              ))}
            </ul>
            {!(issues.data ?? []).length ? (
              <p className="text-center text-sm text-muted-foreground">
                {tr("annotations.noIssues")}
              </p>
            ) : null}
          </CardContent>
        </Card>
      </PageContainer>
    </>
  );
}
