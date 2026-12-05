import type { components } from "@wenyi/shared-schema";
import { platform, type ProjectSource } from "../platform";
import type {
  Output, ProjectInput, ExportOptions, Project, ProjectDetail, ChapterSummary,
  ChapterSegments, SegmentRevision, PrecisionDrafts, Term, TermPage, Conflict,
  ChapterWindow, ReaderSegment, ParagraphUpdate,
  StrategyTemplate, ExportOut, EventOut, JobEnqueued, Capabilities, GlobalConfig,
  GlobalConfigInput, DraftModelPingRequest, ModelPingResult, ModelListResult, ModelListRequest,
  ProjectConfig, ReviewRun, UploadPreview, AnalysisPayload,
  GlossaryExportFormat,
} from "./types";

const request = <T>(path: string, init?: RequestInit) => platform().request<T>(path, init);
const download = (path: string, fallback: string) => platform().download(path, fallback);
const apiBase = () => platform().apiBase();
export const setAuthToken = (token: string | null) => platform().setAuthToken(token);

// API calls.
export const api = {
  getGlobalConfig: () => request<GlobalConfig>("/settings"),
  saveGlobalConfig: (body: GlobalConfigInput) =>
    request<GlobalConfig>("/settings", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  pingDraftModels: (body: DraftModelPingRequest) =>
    request<ModelPingResult[]>("/settings/models/ping/draft", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listModels: (body: ModelListRequest) =>
    request<ModelListResult>("/settings/models/list", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getWorkflow: (pid: string) =>
    request<Output<"WorkflowOut">>(`/projects/${pid}/workflow`),
  capabilities: () => request<Capabilities>("/capabilities"),
  getPreview: (pid: string) =>
    request<UploadPreview>(`/projects/${pid}/preview`),
  getConfig: (pid: string) => request<ProjectConfig>(`/projects/${pid}/config`),
  saveConfig: (pid: string, yaml: string) =>
    request<ProjectConfig>(`/projects/${pid}/config`, {
      method: "PUT",
      body: JSON.stringify({ yaml }),
    }),
  modelRoutes: (pid: string) => request<unknown>(`/projects/${pid}/models`),
  checkModels: (
    pid: string,
    workflow: "prepare" | "translate" | "review" = "translate",
  ) =>
    request<unknown>(`/projects/${pid}/models/check`, {
      method: "POST",
      body: JSON.stringify({ workflow }),
    }),
  getStats: (pid: string) =>
    request<Output<"ProjectStats">>(`/projects/${pid}/stats`),
  listReviewRuns: (pid: string) =>
    request<ReviewRun[]>(`/projects/${pid}/review/runs`),
  getReviewRun: (pid: string, rid: string) =>
    request<ReviewRun>(
      `/projects/${pid}/review/runs/${encodeURIComponent(rid)}`,
    ),
  listProjects: () => request<Project[]>("/projects"),
  createProject: (
    body: ProjectInput,
    file: ProjectSource,
  ) => {
    if ("upload" in file) return file.upload(body);
    const form = new FormData();
    form.append("project", JSON.stringify(body));
    form.append("file", file);
    return request<ProjectDetail>("/projects", {
      method: "POST",
      body: form,
    });
  },
  getProject: (pid: string) => request<ProjectDetail>(`/projects/${pid}`),
  deleteProject: (pid: string) =>
    request<{ message: string }>(`/projects/${pid}`, { method: "DELETE" }),
  importProject: (path: string) =>
    request<ProjectDetail>("/desktop/projects/import", {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  admitProjectLocation: (path: string) =>
    request<{ path: string }>("/desktop/library/admit", {
      method: "POST",
      body: JSON.stringify({ path }),
    }).then((answer) => answer.path),
  translate: (pid: string, strategy?: Record<string, unknown>) =>
    request<JobEnqueued>(`/projects/${pid}/translate`, {
      method: "POST",
      body: JSON.stringify({ strategy }),
    }),
  pause: (pid: string) =>
    request<{ message: string }>(`/projects/${pid}/pause`, { method: "POST" }),
  resume: (pid: string) =>
    request<JobEnqueued>(`/projects/${pid}/resume`, {
      method: "POST",
    }),

  listChapters: (pid: string) =>
    request<ChapterSummary[]>(`/projects/${pid}/chapters`),
  translateChapter: (pid: string, ci: number) =>
    request<JobEnqueued>(`/projects/${pid}/chapters/${ci}/translate`, {
      method: "POST",
    }),

  listTermsPage: (
    pid: string,
    params: { q?: string; type?: string; offset: number; limit: number },
    signal?: AbortSignal,
  ) => {
    const s = new URLSearchParams();
    if (params.q) s.set("q", params.q);
    if (params.type) s.set("type", params.type);
    s.set("offset", String(params.offset));
    s.set("limit", String(params.limit));
    return request<TermPage>(`/projects/${pid}/glossary/terms/page?${s}`, { signal });
  },
  lookupTerms: (pid: string, sources: string[]) =>
    request<Term[]>(`/projects/${pid}/glossary/terms/lookup`, {
      method: "POST",
      body: JSON.stringify({ sources }),
    }),
  addTerm: (pid: string, body: Partial<Term>) =>
    request<Term>(`/projects/${pid}/glossary/terms`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateTerm: (pid: string, source: string, body: Partial<Term>) =>
    request<Term>(
      `/projects/${pid}/glossary/terms/${encodeURIComponent(source)}`,
      { method: "PUT", body: JSON.stringify(body) },
    ),
  deleteTerm: (pid: string, source: string) =>
    request<{ message: string }>(
      `/projects/${pid}/glossary/terms/${encodeURIComponent(source)}`,
      { method: "DELETE" },
    ),
  listConflicts: (pid: string) =>
    request<Conflict[]>(`/projects/${pid}/glossary/conflicts`),
  resolveConflict: (
    pid: string,
    cid: number,
    body: { decision: string; target?: string },
  ) =>
    request<{ message: string }>(
      `/projects/${pid}/glossary/conflicts/${cid}/resolve`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  exportGlossaryUrl: (pid: string, format: GlossaryExportFormat) =>
    `${apiBase()}/projects/${pid}/glossary/export?format=${format}`,
  importGlossary: (pid: string, body: string) =>
    request<{ imported: number }>(`/projects/${pid}/glossary/import`, {
      method: "POST",
      body,
    }),

  getReview: (pid: string, ci: number, signal?: AbortSignal) =>
    request<ChapterSegments>(`/projects/${pid}/review/${ci}`, { signal }),
  chapterWindow: (
    pid: string, ci: number, offset: number, limit: number,
    around?: number, signal?: AbortSignal,
  ) => {
    const query = new URLSearchParams({ offset: String(offset), limit: String(limit) });
    if (around !== undefined) query.set("around", String(around));
    return request<ChapterWindow>(`/projects/${pid}/chapters/${ci}/window?${query}`, { signal });
  },
  chapterUpdates: (
    pid: string, ci: number, segments: Pick<ReaderSegment, "index" | "revision">[],
    signal?: AbortSignal,
  ) => request<ParagraphUpdate[]>(`/projects/${pid}/chapters/${ci}/updates`, {
    method: "POST", body: JSON.stringify({ segments }), signal,
  }),
  chapterIssues: (pid: string, ci: number) =>
    request<Record<string, unknown>[]>(`/projects/${pid}/chapters/${ci}/issues`),
  updateChapterTitle: (
    pid: string,
    ci: number,
    body: components["schemas"]["ChapterTitleUpdate"],
  ) =>
    request<Output<"ChapterTitleOut">>(
      `/projects/${pid}/chapters/${ci}/title`,
      {
        method: "PUT",
        body: JSON.stringify(body),
      },
    ),
  segmentHistory: (pid: string, ci: number, segIdx: number) =>
    request<SegmentRevision[]>(
      `/projects/${pid}/review/${ci}/segments/${segIdx}/history`,
    ),
  precisionDrafts: (pid: string, ci: number, segIdx: number) =>
    request<PrecisionDrafts>(
      `/projects/${pid}/chapters/${ci}/segments/${segIdx}/precision-drafts`,
    ),
  editSegment: (
    pid: string,
    ci: number,
    segIdx: number,
    target: string,
    expectedTarget: string | null,
    issueIds: string[] = [],
  ) =>
    request<{ ok: boolean }>(
      `/projects/${pid}/review/${ci}/segments/${segIdx}`,
      {
        method: "PUT",
        body: JSON.stringify({
          target,
          expected_target: expectedTarget,
          issue_ids: issueIds,
        }),
      },
    ),
  fixIssue: (pid: string, rid: string, issueKey: string, instructions: string) =>
    request<{
      before: string;
      after: string;
      chapter: number;
      index: number;
      original: string;
    }>(
      `/projects/${encodeURIComponent(pid)}/review/runs/${encodeURIComponent(rid)}`
        + `/issues/${encodeURIComponent(issueKey)}/fix`,
      { method: "POST", body: JSON.stringify({ instructions }) },
    ),
  runAiReview: (pid: string) =>
    request<JobEnqueued>(`/projects/${pid}/review/run`, {
      method: "POST",
      body: JSON.stringify({}),
    }),

  getAnalysis: (pid: string) =>
    request<AnalysisPayload>(`/projects/${pid}/analysis`),
  updateDigest: (pid: string, ci: number, digest: string) =>
    request<{ ok: boolean }>(`/projects/${pid}/chapter-digests/${ci}`, {
      method: "PUT",
      body: JSON.stringify({ digest }),
    }),
  updateAnalysis: (pid: string, analysis: Record<string, unknown>) =>
    request<{ ok: boolean }>(`/projects/${pid}/analysis`, {
      method: "PUT",
      body: JSON.stringify({ analysis }),
    }),

  listExports: (pid: string) =>
    request<ExportOut[]>(`/projects/${pid}/exports`),
  createExport: (
    pid: string,
    body: ExportOptions,
  ) =>
    request<Output<"AssembleEnqueued">>(`/projects/${pid}/exports`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  downloadExport: (pid: string, id: number) =>
    download(`/projects/${pid}/exports/${id}/download`, "translation"),
  downloadGlossary: (pid: string, format: GlossaryExportFormat) =>
    download(
      `/projects/${pid}/glossary/export?format=${format}`,
      `glossary.${format}`,
    ),
  downloadExportUrl: (pid: string, id: number) =>
    `${apiBase()}/projects/${pid}/exports/${id}/download`,

  listEvents: (pid: string, type?: string) => {
    const s = new URLSearchParams();
    if (type) s.set("type", type);
    return request<EventOut[]>(`/projects/${pid}/events?${s}`);
  },

  listTemplates: () => request<StrategyTemplate[]>("/strategies/templates"),
  // ------------------------------------------------------------ annotations
  listAnnotations: (pid: string, chapter: number) =>
    request<{
      chapter: number;
      annotations: {
        id: string;
        chapter: number;
        anchor: string;
        excerpt: string;
        kind: string;
        note: string;
        number: number;
        issue: Record<string, unknown> | null;
      }[];
    }>(`/projects/${pid}/annotations/${chapter}`),
  createAnnotation: (
    pid: string,
    chapter: number,
    body: { anchor: string; note: string; kind?: string; excerpt?: string },
  ) =>
    request(`/projects/${pid}/annotations/${chapter}`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  patchAnnotation: (
    pid: string,
    chapter: number,
    id: string,
    body: { note?: string; kind?: string },
  ) =>
    request(`/projects/${pid}/annotations/${chapter}/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteAnnotation: (pid: string, chapter: number, id: string) =>
    request(`/projects/${pid}/annotations/${chapter}/${id}`, { method: "DELETE" }),
  listAnnotationIssues: (pid: string) =>
    request<
      {
        annotation_id: string;
        chapter: number;
        anchor: string;
        detail: string;
        suggestion: string;
        note: string;
      }[]
    >(`/projects/${pid}/annotations/issues`),
  listAnnotationReview: (pid: string, chapters?: number[]) =>
    request<{
      total: number;
      by_chapter: { chapter: number; count: number }[];
      items: {
        issue_key: string;
        chapter: number;
        index: number;
        annotation_id: string;
        anchor: string;
        detail: string;
        suggestion: string;
        note: string;
        source: string;
        current_target: string;
      }[];
    }>(
      `/projects/${pid}/annotations/review/items${
        chapters?.length ? `?chapters=${chapters.join(",")}` : ""
      }`,
    ),

  generateAnnotations: (pid: string) =>
    request<{
      job_id: string | null;
      project_id: string | null;
      kind: string;
      status: string;
    }>(`/projects/${pid}/annotations/generate`, { method: "POST" }),  listAllAnnotations: (pid: string) =>
    request<
      {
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
      }[]
    >(`/projects/${pid}/annotations/all`),
  getAnnotationSettings: (pid: string) =>
    request<{ include_plot: boolean; include_optional: boolean; fandom: string }>(
      `/projects/${pid}/annotations/settings`,
    ),

  patchAnnotationSettings: (
    pid: string,
    body: { include_plot?: boolean; include_optional?: boolean; fandom?: string },
  ) =>
    request<{ include_plot: boolean; include_optional: boolean; fandom: string }>(
      `/projects/${pid}/annotations/settings`,
      { method: "PATCH", body: JSON.stringify(body) },
    ),

  listAnnotationRuns: (pid: string) =>
    request<
      {
        run_id: string;
        created_at: string;
        chapters: number;
        accepted: number;
        rejected: number;
        notes: number;
      }[]
    >(`/projects/${pid}/annotations/runs`),

  reworkAnnotations: (pid: string, ids: string[], instruction: string) =>
    request<
      {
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
      }[]
    >(`/projects/${pid}/annotations/rework`, {
      method: "POST",
      body: JSON.stringify({ ids, instruction }),
    }),

  setAnnotationKind: (pid: string, chapter: number, id: string, kind: string) =>
    request<{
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
    }>(`/projects/${pid}/annotations/${chapter}/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ kind }),
    }),


};

export const ACTIVE_STATUSES = [
  "parsing",
  "queued",
  "preparing",
  "translating",
  "reviewing",
  "autofixing",
  "postprocessing",
  "pausing",
  "annotating",
];

export const isProjectBusy = (status?: string) =>
  ACTIVE_STATUSES.includes(status || "");
