"""Apply the Wenyi local-relay fixes to a fresh upstream checkout.

Anchored to upstream main 2026-11-29. Every replacement asserts that its anchor
occurs exactly once, so an upstream change fails loudly instead of corrupting files.

Fixes: serial probes + transient retries (Retry-After aware); loopback endpoints
bypass the Windows system proxy; Chinese punctuation never invents em dashes;
tests adapted to the retrying sequential contract.

Usage (from the cloned repo root): python apply_fix.py
"""
import json
import sys
from pathlib import Path

CONNECTIVITY = Path('packages/core/wenyi_core/llm/connectivity.py')
COMPAT = Path('packages/core/wenyi_core/llm/providers/_openai_compatible.py')
TESTS = Path('packages/core/tests/test_llm_connectivity.py')
ZH = Path('packages/core/wenyi_core/i18n/data/languages/zh.json')

errors = []


def rep(text, old, new, label):
    n = text.count(old)
    if n != 1:
        errors.append(f"[{label}] expected exactly 1 match, found {n}")
        return text
    return text.replace(old, new, 1)


NEW_IMPORT = 'from .retrying import (\n    EmptyResponseError,\n    RetryReporter,\n    TruncatedResponseError,\n    provider_retry,\n)'

NEW_CONSTS = "# Connectivity checks must not hammer a shared upstream account pool in parallel.\n# Some gateways reject concurrent requests with transient 5xx even though each\n# request succeeds on its own. Sequential probes avoid that false negative while\n# still disabling the SDK's internal retries (no nested retries).\nMAX_PROBE_WORKERS = 1\n# Retries a probe performs for transient upstream failures (5xx, reset, timeout).\n# Permanent errors (401/403/404) still fail fast.\nPROBE_MAX_RETRIES = 3"

NEW_DOC = '    """Send one minimal probe per profile; results keep the input order.\n\n    Probes run sequentially and retry only transient upstream failures (bounded by\n    ``PROBE_MAX_RETRIES``) so a cooling account pool does not cause false negatives.\n    Each successful probe bills a few tokens. Usage is not recorded in any run ledger,\n    and failures are reduced to the provider-independent categories from\n    ``describe_provider_failure``.\n    """'

NEW_PROBE = '    reachable_without_text = False\n\n    def attempt_call() -> None:\n        nonlocal reachable_without_text\n        # An empty or truncated reply still proves connectivity; treat it as success\n        # so the retry helper never re-sends a reachable probe.\n        try:\n            adapter.generate(\n                [dict(message) for message in PROBE_MESSAGES],\n                request_model,\n                json_mode=False,\n                context=context,\n            )\n        except _REACHABLE_RESPONSES:\n            reachable_without_text = True\n\n    reporter = RetryReporter(\n        provider=route.provider,\n        profile=route.profile,\n        stage=route.operation,\n        max_attempts=PROBE_MAX_RETRIES + 1,\n        emit=lambda event, **data: None,\n    )\n\n    # provider_retry() waits via wait_for_provider_retry(), which prefers a server\n    # Retry-After header and otherwise uses exponential backoff with jitter. Pass it\n    # through unchanged: a gateway reporting an account-pool cooldown must be able to\n    # state how long that cooldown is. Only the probe\'s own timeout clamps the wait.\n    probe_deadline = time.monotonic() + timeout\n\n    def bounded_sleep(seconds: float) -> None:\n        remaining = probe_deadline - time.monotonic()\n        if remaining <= 0:\n            return\n        time.sleep(min(max(0.0, seconds), remaining))\n\n    guarded = provider_retry(\n        PROBE_MAX_RETRIES,\n        reporter,\n        sleep=bounded_sleep,\n    )(attempt_call)\n\n    started = time.monotonic()\n    try:\n        guarded()\n    except Exception as error:  # noqa: BLE001 - Every failure becomes a safe probe result.\n        failure = describe_provider_failure(error)\n        return result(\n            False,\n            failure.category,\n            failure.message,\n            status_code=failure.status_code,\n            latency_ms=_elapsed_ms(started),\n        )\n    if reachable_without_text:\n        return result(\n            True,\n            "reachable",\n            "The provider accepted the request; the reply was empty or truncated.",\n            latency_ms=_elapsed_ms(started),\n        )\n    return result(True, "ok", "The provider replied.", latency_ms=_elapsed_ms(started))'

NEW_CLIENT = '    @staticmethod\n    def _is_loopback_endpoint(base_url: str | None) -> bool:\n        """True when the endpoint is a local relay on this machine."""\n        if not base_url:\n            return False\n        try:\n            host = urlsplit(base_url).hostname\n        except ValueError:\n            return False\n        if not host:\n            return False\n        if host.lower() in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:\n            return True\n        try:\n            return ipaddress.ip_address(host).is_loopback\n        except ValueError:\n            return False\n\n    def _ensure_client(self) -> Any:\n        with self._client_lock:\n            if self._client is None:\n                import httpx\n                from openai import OpenAI\n\n                self.validate_credentials()\n                api_key = self.api_key()\n                client_args: dict[str, Any] = {\n                    "api_key": api_key or "no-key",\n                    "base_url": self.base_url,\n                    "timeout": self.cfg.timeout,\n                    "max_retries": 0,\n                }\n                # A local relay must never be routed through a system HTTP proxy.\n                # httpx honours the Windows system proxy but ignores its bypass list,\n                # so an enabled proxy would send 127.0.0.1 requests to a remote node\n                # and fail with a 5xx that looks like an upstream outage. Loopback\n                # endpoints therefore bypass proxy discovery entirely.\n                if self._is_loopback_endpoint(self.base_url):\n                    client_args["http_client"] = httpx.Client(\n                        timeout=self.cfg.timeout, trust_env=False\n                    )\n                self._client = OpenAI(**client_args)\n        return self._client'

OLD_PROBE = '    started = time.monotonic()\n    try:\n        adapter.generate(\n            [dict(message) for message in PROBE_MESSAGES],\n            request_model,\n            json_mode=False,\n            context=context,\n        )\n    except _REACHABLE_RESPONSES:\n        return result(\n            True,\n            "reachable",\n            "The provider accepted the request; the reply was empty or truncated.",\n            latency_ms=_elapsed_ms(started),\n        )\n    except Exception as error:  # noqa: BLE001 - Every failure becomes a safe probe result.\n        failure = describe_provider_failure(error)\n        return result(\n            False,\n            failure.category,\n            failure.message,\n            status_code=failure.status_code,\n            latency_ms=_elapsed_ms(started),\n        )\n    return result(True, "ok", "The provider replied.", latency_ms=_elapsed_ms(started))'

OLD_CLIENT = '    def _ensure_client(self) -> Any:\n        with self._client_lock:\n            if self._client is None:\n                from openai import OpenAI\n\n                self.validate_credentials()\n                api_key = self.api_key()\n                self._client = OpenAI(\n                    api_key=api_key or "no-key",\n                    base_url=self.base_url,\n                    timeout=self.cfg.timeout,\n                    max_retries=0,\n                )\n        return self._client'

OLD_DOC = '    """Send one minimal, non-retried request per profile; results keep the input order.\n\n    Each probe bills a few tokens. Usage is not recorded in any run ledger, and failures are\n    reduced to the provider-independent categories from ``describe_provider_failure``.\n    """'

OLD_503 = 'def test_transient_failures_are_not_retried(sdk):\n    sdk.behaviors["big"] = _status_error(503)\n    [result] = probe_connections(_config(), ("translation.body",))\n    assert result.category == "provider_unavailable"\n    assert len(sdk.calls) == 1'

NEW_503 = 'def test_transient_failures_are_retried_then_reported(sdk):\n    sdk.behaviors["big"] = _status_error(503)\n    [result] = probe_connections(_config(), ("translation.body",))\n    assert result.category == "provider_unavailable"\n    assert len(sdk.calls) == PROBE_MAX_RETRIES + 1\n\n\ndef test_transient_5xx_then_success_is_reachable(sdk):\n    """A transient 5xx burst followed by a good reply must not fail the probe."""\n    state = {"n": 0}\n    good = _response()\n\n    def flaky(**kwargs):\n        state["n"] += 1\n        if state["n"] <= PROBE_MAX_RETRIES:\n            raise _status_error(503)\n        return good\n\n    sdk.behaviors["big"] = flaky\n    [result] = probe_connections(_config(), ("translation.body",))\n    assert result.ok and result.category == "ok"\n    assert state["n"] == PROBE_MAX_RETRIES + 1'

OLD_FIXTURE = '        if isinstance(behavior, Exception):\n            raise behavior\n        return behavior'

NEW_FIXTURE = '        if isinstance(behavior, Exception):\n            raise behavior\n        # A callable behaviour models a stateful/flaky endpoint across retries.\n        if callable(behavior):\n            return behavior(**kwargs)\n        return behavior'

NEW_RULE = "Unless another explicit task format requires otherwise, preserve the structural role of punctuation and symbols. Ordinary stops and commas may follow Chinese word order. Do not omit quotation marks, brackets, questions, exclamations, colons, semicolons, ellipses, middle dots, tildes, slashes, asterisks, musical notes or other special symbols. Preserve their position, hierarchy, count, repetition and pairing. Use mainland Simplified Chinese full-width punctuation: ，。！？：；、, quotation marks “”‘’, and ellipses ……. Preserve ellipses …… exactly where the source uses them: Japanese uses them for trailing off and interrupted speech, and that is the author's voice, so keep them and never replace them with dashes or periods. Em dashes are not a free-standing stylistic choice in Chinese: write —— only when the source paragraph itself contains a dash (—, ―, –, or a doubled form). When the source has no dash, never introduce one. Where a dash would feel natural, restructure instead: split into two sentences with 。, join with ， or 、, or start a new sentence. Never use a dash to mark an omission, a jump, an interruption you invented, or a summary of the source. Exception for drawn-out sounds: when the source uses the Japanese long-vowel mark ー inside dialogue to stretch a sound, render the stretch with a dash (——) or a repeated vowel; that is faithful sound rendering, not an added dash. Do not retain half-width punctuation, Japanese 「」『』 or straight English quotes."

# ---- 1) connectivity.py ----
c = CONNECTIVITY.read_text(encoding="utf-8")
c = rep(c, "from .retrying import EmptyResponseError, TruncatedResponseError", NEW_IMPORT, "import")
c = rep(c, "MAX_PROBE_WORKERS = 8", NEW_CONSTS, "constants")
c = rep(c, OLD_DOC, NEW_DOC, "docstring")
c = rep(c, OLD_PROBE, NEW_PROBE, "probe body")
CONNECTIVITY.write_text(c, encoding="utf-8")
print("patched", CONNECTIVITY)

# ---- 2) _openai_compatible.py ----
p = COMPAT.read_text(encoding="utf-8")
p = rep(p, "import json\nfrom abc import abstractmethod",
        "import ipaddress\nimport json\nfrom abc import abstractmethod", "ipaddress")
p = rep(p, "from typing import Any, Generic, TypeVar",
        "from typing import Any, Generic, TypeVar\nfrom urllib.parse import urlsplit", "urlsplit")
p = rep(p, OLD_CLIENT, NEW_CLIENT, "client")
COMPAT.write_text(p, encoding="utf-8")
print("patched", COMPAT)

# ---- 3) zh.json ----
data = json.loads(ZH.read_text(encoding="utf-8"))
data["punctuation_rule"] = NEW_RULE
ZH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("patched", ZH)

# ---- 4) tests ----
t = TESTS.read_text(encoding="utf-8")
t = rep(t, "from wenyi_core.llm.connectivity import (\n    PROBE_OUTPUT_TOKENS,",
        "from wenyi_core.llm.connectivity import (\n    PROBE_MAX_RETRIES,\n    PROBE_OUTPUT_TOKENS,",
        "tests import")
t = rep(t, OLD_FIXTURE, NEW_FIXTURE, "fixture")
t = rep(t, OLD_503, NEW_503, "503 test")

for name in (
    "test_probe_sends_one_minimal_request_per_profile",
    "test_profile_probes_cover_unrouted_profiles_in_registry_order",
):
    old = ('@pytest.mark.parametrize("sdk", [False, True], indirect=True, ids=["normal", "reversed"])\n'
           f"def {name}(sdk):")
    new = ("# Probes are sequential (MAX_PROBE_WORKERS = 1); the reversed concurrency\n"
           "# variant asserted a second probe started before the first, which no longer holds.\n"
           '@pytest.mark.parametrize("sdk", [False], indirect=True, ids=["normal"])\n'
           f"def {name}(sdk):")
    if old in t:
        t = t.replace(old, new, 1)
    else:
        errors.append(f"[{name}] parametrize anchor missing")

TESTS.write_text(t, encoding="utf-8")
print("patched", TESTS)

# ---- 5) glossary extraction throttle ------------------------------------
CFG = Path('packages/core/wenyi_core/config.py')
TRANS = Path('packages/core/wenyi_core/pipeline/translate/translation.py')

NEW_CFG_BLOCK = '    # Note generation requires an opted-in workflow runner.\n    glossary_note_workers: int = Field(default=0, ge=0, le=16)\n    # Minimum newly translated source tokens before another batch glossary extraction runs.\n    # 0 keeps the historical behaviour (extract after every batch). A shared account pool\n    # bills one request per extraction, so raising this trades term latency for far fewer\n    # calls: 1800-token batches against a 0 threshold issue one extraction per batch, which\n    # dominates wall time on long books. Chapter-end extraction still runs regardless.\n    glossary_extract_every_tokens: int = Field(default=0, ge=0)'
OLD_CFG_BLOCK = '    # Note generation requires an opted-in workflow runner.\n    glossary_note_workers: int = Field(default=0, ge=0, le=16)'
NEW_IMPORT_BLOCK = 'from ...glossary.store import GlossaryStore\nfrom ...ingest.tokens import count_tokens\nfrom ...markup.contexts import annotation_contexts_for_segments'
OLD_IMPORT_BLOCK = 'from ...glossary.store import GlossaryStore\nfrom ...markup.contexts import annotation_contexts_for_segments'
NEW_COUNTER = "        seg_base = 0  # Chapter-local index of this batch's first paragraph, used to map local issue indices.\n        # Glossary extraction is billed per call, so it is throttled by newly translated\n        # source volume. A chapter-end extraction always runs, so skipping mid-chapter\n        # rounds cannot leave a chapter without terms.\n        glossary_pending_tokens = 0\n        glossary_every = self._runtime.config.pipeline.glossary_extract_every_tokens\n        for b in batches:"
OLD_COUNTER = "        seg_base = 0  # Chapter-local index of this batch's first paragraph, used to map local issue indices.\n        for b in batches:"
NEW_CALL = '            done += len(b)\n            seg_base += len(b)\n            report_progress()\n            # Persist targets before glossary extraction so interruption cannot leave terms ahead of text.\n            # Count this batch against the extraction budget; refresh the term snapshot only\n            # when extraction actually ran, so a skipped round cannot make later batches read\n            # a stale snapshot they believe is fresh.\n            glossary_pending_tokens += count_tokens("\\n".join(s.source for s in b))\n            if glossary_every <= 0 or glossary_pending_tokens >= glossary_every:\n                self.extract_batch_glossary(\n                    glossary,\n                    store,\n                    ci,\n                    batch_start,\n                    b,\n                    translation_history,\n                    source_corpus,\n                    admission=notes,\n                )\n                glossary_pending_tokens = 0\n                # The glossary may have changed; refresh before the next real translation.\n                term_snapshot_stale = True\n            else:\n                store.log_event(\n                    "batch_glossary_deferred",\n                    chapter=ci,\n                    start_index=batch_start,\n                    count=len(b),\n                    pending_tokens=glossary_pending_tokens,\n                    threshold=glossary_every,\n                )\n            if notes is not None:\n                covered_notes.update(notes.maintain(ci, batch_start, b))\n            self.update_translation_history(translation_history, ci, batch_start, b)\n            glossary_checkpoints.add(glossary_key)\n            # Persist each batch\'s usage immediately so a crash between batches keeps completed work billed.\n            self._runtime.usage.flush(store, scope="batch")'
OLD_CALL = '            done += len(b)\n            seg_base += len(b)\n            report_progress()\n            # Persist targets before glossary extraction so interruption cannot leave terms ahead of text.\n            self.extract_batch_glossary(\n                glossary,\n                store,\n                ci,\n                batch_start,\n                b,\n                translation_history,\n                source_corpus,\n                admission=notes,\n            )\n            if notes is not None:\n                covered_notes.update(notes.maintain(ci, batch_start, b))\n            self.update_translation_history(translation_history, ci, batch_start, b)\n            glossary_checkpoints.add(glossary_key)\n            # The glossary may have changed; refresh before the next real translation, not after the final batch.\n            term_snapshot_stale = True\n            # Persist each batch\'s usage immediately so a crash between batches keeps completed work billed.\n            self._runtime.usage.flush(store, scope="batch")'

cfg = CFG.read_text(encoding="utf-8")
cfg = rep(cfg, OLD_CFG_BLOCK, NEW_CFG_BLOCK, "config field")
CFG.write_text(cfg, encoding="utf-8")
print("patched", CFG)

tr = TRANS.read_text(encoding="utf-8")
tr = rep(tr, OLD_IMPORT_BLOCK, NEW_IMPORT_BLOCK, "translation import")
tr = rep(tr, OLD_COUNTER, NEW_COUNTER, "translation counter")
tr = rep(tr, OLD_CALL, NEW_CALL, "translation extraction call")
TRANS.write_text(tr, encoding="utf-8")
print("patched", TRANS)

# ---- 6) review page: inline arbitration + apply suggestion ---------------
REVIEW = Path('packages/ui/src/features/review/ReviewItemDetails.tsx')
ZH_LOCALE = Path('packages/ui/src/i18n/locales/zh-CN.ts')
EN_LOCALE = Path('packages/ui/src/i18n/locales/en.ts')

REVIEW_OLD_HEAD = 'import { Link } from "react-router-dom";\nimport { useI18n } from "../../i18n";\nimport type { ReviewItem, ReviewLocation } from "../../api/types";\nimport { Badge } from "../../components/ui/badge";\nimport { StructuredData } from "../../components/ui/data";\nimport { text } from "./reviewData";\n\n'
REVIEW_NEW_HEAD = 'import { useState } from "react";\nimport { Link } from "react-router-dom";\nimport { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";\nimport { useI18n } from "../../i18n";\nimport type { Conflict, ReviewItem, ReviewLocation } from "../../api/types";\nimport { api } from "../../api/client";\nimport { Badge } from "../../components/ui/badge";\nimport { Button } from "../../components/ui/button";\nimport { StructuredData } from "../../components/ui/data";\nimport { errorMessage } from "../../lib/error-codes";\nimport { toast } from "../../lib/toast";\nimport { text } from "./reviewData";\n\n/** A terminology issue names a term; find the unresolved glossary conflict for it. */\nfunction conflictFor(item: ReviewItem, conflicts: Conflict[]): Conflict | undefined {\n  if (!conflicts.length) return undefined;\n  // The issue payload carries the source term under one of these keys.\n  const issue = item.issue || {};\n  const candidates = ["source", "term", "source_term", "existing", "source_text"]\n    .map((key) => issue[key])\n    .filter((value): value is string => typeof value === "string" && !!value.trim());\n  if (!candidates.length) return undefined;\n  for (const candidate of candidates) {\n    const hit = conflicts.find((conflict) => conflict.source === candidate);\n    if (hit) return hit;\n  }\n  return undefined;\n}\n\n/** Inline glossary-conflict arbitration, so evidence and decision live together. */\nfunction ConflictDecision({\n  pid,\n  conflict,\n  onResolved,\n}: {\n  pid: string;\n  conflict: Conflict;\n  onResolved?: () => void;\n}) {\n  const { t } = useI18n();\n  const qc = useQueryClient();\n  const resolve = useMutation({\n    mutationFn: (decision: "current" | "proposed") =>\n      api.resolveConflict(pid, conflict.id, { decision }),\n    onSuccess: () => {\n      toast.success(t("glossary.conflictResolved"));\n      void qc.invalidateQueries({ queryKey: ["review-runs", pid] });\n      void qc.invalidateQueries({ queryKey: ["conflicts", pid] });\n      onResolved?.();\n    },\n    onError: (error) => toast.error(errorMessage(error, t)),\n  });\n  return (\n    <div className="space-y-2 rounded-md border border-warning/40 bg-warning/10 p-3">\n      <p className="text-xs text-muted-foreground">{t("review.terminologyDecision")}</p>\n      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">\n        <span className="font-medium select-text">{conflict.source}</span>\n        <span className="text-muted-foreground">\n          {t("glossary.current")}\n          <span className="ml-1 select-text text-foreground">\n            {conflict.existing_target || "—"}\n          </span>\n        </span>\n        <span className="text-muted-foreground">\n          {t("glossary.aiSuggestion")}\n          <span className="ml-1 select-text text-foreground">\n            {conflict.proposed_target || "—"}\n          </span>\n        </span>\n        <span className="ml-auto flex gap-2">\n          <Button\n            size="sm"\n            variant="outline"\n            disabled={resolve.isPending}\n            onClick={() => resolve.mutate("current")}\n          >\n            {t("glossary.keepCurrent")}\n          </Button>\n          <Button\n            size="sm"\n            variant="outline"\n            disabled={resolve.isPending}\n            onClick={() => resolve.mutate("proposed")}\n          >\n            {t("glossary.acceptSuggestion")}\n          </Button>\n        </span>\n      </div>\n    </div>\n  );\n}\n\n/** Apply a review item\'s suggested translation back into the formal chapter text.\n\nOne click writes the suggestion verbatim; the editable path pre-fills the same\nsuggestion so the reviewer can adjust it first. Both go through the manual-edit\nendpoint, which keeps revision history and requires the expected current text so\na concurrent change cannot be overwritten.\n*/\nfunction ApplySuggestion({\n  pid,\n  item,\n}: {\n  pid: string;\n  item: ReviewItem;\n}) {\n  const { t } = useI18n();\n  const qc = useQueryClient();\n  const [editing, setEditing] = useState(false);\n  const suggestion = text(item.changes?.[0]?.suggested_target);\n  const [draft, setDraft] = useState(suggestion);\n  const chapter = item.location?.chapter;\n  const segmentIndex = item.location?.segment_index;\n  const current = text(item.location?.current_target);\n  const applicable =\n    !!suggestion &&\n    typeof chapter === "number" &&\n    typeof segmentIndex === "number" &&\n    item.status !== "fixed";\n  const apply = useMutation({\n    mutationFn: (target: string) =>\n      api.editSegment(pid, chapter as number, segmentIndex as number, target, current || null),\n    onSuccess: () => {\n      toast.success(t("review.applySucceeded"));\n      setEditing(false);\n      void qc.invalidateQueries({ queryKey: ["review-runs", pid] });\n      void qc.invalidateQueries({ queryKey: ["chapters", pid] });\n      void qc.invalidateQueries({ queryKey: ["workflow", pid] });\n    },\n    onError: (error) => toast.error(errorMessage(error, t)),\n  });\n  if (!applicable) return null;\n  return (\n    <div className="space-y-2 rounded-md border border-subtle bg-surface p-3">\n      <p className="text-xs text-muted-foreground">{t("review.applySuggestionHint")}</p>\n      <div className="flex flex-wrap items-center gap-2">\n        <Button\n          size="sm"\n          disabled={apply.isPending || !suggestion}\n          onClick={() => apply.mutate(suggestion)}\n        >\n          {t("review.applySuggestion")}\n        </Button>\n        <Button\n          size="sm"\n          variant="outline"\n          disabled={apply.isPending}\n          onClick={() => {\n            setDraft(suggestion);\n            setEditing((open) => !open);\n          }}\n        >\n          {editing ? t("review.applyEditCancel") : t("review.applyEdit")}\n        </Button>\n      </div>\n      {editing && (\n        <div className="space-y-2">\n          <textarea\n            className="min-h-24 w-full resize-y rounded-md border border-subtle bg-background p-2 text-sm [overflow-wrap:anywhere]"\n            value={draft}\n            onChange={(event) => setDraft(event.target.value)}\n            aria-label={t("review.applyEditLabel")}\n          />\n          <div className="flex flex-wrap gap-2">\n            <Button\n              size="sm"\n              disabled={apply.isPending || !draft.trim() || draft === current}\n              onClick={() => apply.mutate(draft)}\n            >\n              {t("review.applyEditSave")}\n            </Button>\n            <Button\n              size="sm"\n              variant="outline"\n              disabled={apply.isPending}\n              onClick={() => {\n                setDraft(suggestion);\n              }}\n            >\n              {t("review.applyEditReset")}\n            </Button>\n          </div>\n        </div>\n      )}\n    </div>\n  );\n}\n\n'
REVIEW_OLD_SIG = 'export function ReviewItemDetails({\n  pid,\n  item,\n}: {\n  pid: string;\n  item: ReviewItem;\n}) {\n  const { t } = useI18n();\n'
REVIEW_NEW_SIG = 'export function ReviewItemDetails({\n  pid,\n  item,\n}: {\n  pid: string;\n  item: ReviewItem;\n}) {\n  const { t } = useI18n();\n  const conflicts = useQuery({\n    queryKey: ["conflicts", pid],\n    queryFn: () => api.listConflicts(pid),\n    enabled: (item.type || "").toLowerCase() === "terminology",\n  });\n  const conflict = conflictFor(item, conflicts.data || []);\n'
REVIEW_OLD_MOUNT = '  return (\n    <div className="mt-4 space-y-5 text-sm">\n      {item.location && ('
REVIEW_NEW_MOUNT = '  return (\n    <div className="mt-4 space-y-5 text-sm">\n      {conflict && <ConflictDecision pid={pid} conflict={conflict} />}\n      <ApplySuggestion pid={pid} item={item} />\n      {item.location && ('
ZH_LOCALE_ANCHOR = '  "review.pending": "待处理",'
ZH_LOCALE_LINES = '  "review.applySuggestion": "一键采用此修正",\n  "review.applySuggestionHint": "把建议译文写入该段落，保留修订历史。",\n  "review.applyEdit": "编辑后采用",\n  "review.applyEditCancel": "取消编辑",\n  "review.applyEditLabel": "修改后的译文",\n  "review.applyEditSave": "保存并采用",\n  "review.applyEditReset": "恢复建议原文",\n  "review.applySucceeded": "译文已更新",\n  "review.terminologyDecision": "这个词有冲突译法，选择后全书统一：",'
EN_LOCALE_ANCHOR = '  "review.pending": "Needs attention",'
EN_LOCALE_LINES = '  "review.applySuggestion": "Apply this fix",\n  "review.applySuggestionHint": "Write the suggested translation into this paragraph, keeping revision history.",\n  "review.applyEdit": "Edit then apply",\n  "review.applyEditCancel": "Cancel editing",\n  "review.applyEditLabel": "Edited translation",\n  "review.applyEditSave": "Save and apply",\n  "review.applyEditReset": "Restore suggestion",\n  "review.applySucceeded": "Translation updated",\n  "review.terminologyDecision": "This term has conflicting translations. Pick one to unify the book:",'

rv = REVIEW.read_text(encoding="utf-8")
rv = rep(rv, REVIEW_OLD_HEAD, REVIEW_NEW_HEAD, "review imports and helpers")
rv = rep(rv, REVIEW_OLD_SIG, REVIEW_NEW_SIG, "review hooks")
rv = rep(rv, REVIEW_OLD_MOUNT, REVIEW_NEW_MOUNT, "review mounts")
REVIEW.write_text(rv, encoding="utf-8")
print("patched", REVIEW)

for path, anchor, block, label in (
    (ZH_LOCALE, ZH_LOCALE_ANCHOR, ZH_LOCALE_LINES, "zh locale"),
    (EN_LOCALE, EN_LOCALE_ANCHOR, EN_LOCALE_LINES, "en locale"),
):
    txt = path.read_text(encoding="utf-8")
    if "review.applySuggestion" in txt:
        print("already present", path)
        continue
    if anchor not in txt:
        errors.append(f"[{label}] anchor missing")
        continue
    path.write_text(txt.replace(anchor, anchor + "\n" + block, 1), encoding="utf-8")
    print("patched", path)

# ---- 7) build.rs: re-embed frontend assets when dist changes -------------
BUILD_RS = Path('apps/desktop/build.rs')
BUILD_RS_OLD = '    for file in String::from_utf8_lossy(&tracked.stdout).split(\'\\0\') {\n        if !file.is_empty() {\n            println!("cargo:rerun-if-changed={}", root.join(file).display());\n        }\n    }'
BUILD_RS_NEW = '    for file in String::from_utf8_lossy(&tracked.stdout).split(\'\\0\') {\n        if !file.is_empty() {\n            println!("cargo:rerun-if-changed={}", root.join(file).display());\n        }\n    }\n    // `generate_context!` embeds frontendDist at compile time, but the directory is\n    // not tracked by git (dist/ is ignored). Without an explicit watch, a warm target\n    // tree reuses the previous embedded bundle and ships a stale interface even though\n    // the freshly built assets are correct. Watch the directory so any rebuilt asset\n    // forces tauri-build to re-embed it.\n    println!(\n        "cargo:rerun-if-changed={}",\n        root.join("apps/desktop/frontend/dist").display()\n    );'

if BUILD_RS.exists():
    rs = BUILD_RS.read_text(encoding="utf-8")
    if "apps/desktop/frontend/dist" in rs:
        print("already patched", BUILD_RS)
    else:
        rs = rep(rs, BUILD_RS_OLD, BUILD_RS_NEW, "build.rs dist watch")
        BUILD_RS.write_text(rs, encoding="utf-8")
        print("patched", BUILD_RS)
else:
    errors.append("[build.rs] file missing")

if errors:
    print("PATCH ANCHOR FAILURES:", file=sys.stderr)
    for e in errors:
        print("  " + e, file=sys.stderr)
    sys.exit(1)
print("ALL PATCHES APPLIED CLEANLY")
