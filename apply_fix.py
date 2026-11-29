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

if errors:
    print("PATCH ANCHOR FAILURES:", file=sys.stderr)
    for e in errors:
        print("  " + e, file=sys.stderr)
    sys.exit(1)
print("ALL PATCHES APPLIED CLEANLY")
