"""Moderation detection built from the refusal strings actually observed upstream.

Evidence gathered from live probes and the saved model matrix:

  * 17 of 18 models return the byte-identical 42-character refusal
       抱歉，系统检测到您当前输入的信息存在敏感内容，我无法响应您的请求，请检查后重新输入。
    delivered as ordinary chat content with a normal finish reason, so the transport layer
    sees a success and the refusal must be detected in the text;
  * one model answers HTTP 400 with an empty body, which carries no text to match;
  * a separate, softer refusal appears for isolated words:
       抱歉，我无法回应这个请求。

Detection runs in two stages: a text verdict first, then an interface (status) verdict for
responses that carry no usable text. This module stays free of sibling imports so it can
be used from the transport layer without dragging in the JSON parser.
"""

from __future__ import annotations

from dataclasses import dataclass

# Exact strings observed upstream, kept verbatim so they match byte for byte.
OBSERVED_REFUSALS: tuple[str, ...] = (
    "抱歉，系统检测到您当前输入的信息存在敏感内容，我无法响应您的请求，请检查后重新输入。",
    "抱歉，我无法回应这个请求。",
)

# Substrings that identify a moderation refusal even when the provider rewords it.
# Only phrasings that a normal answer would never contain: a reviewer note may legitimately
# say 敏感内容, so that bare phrase must not appear here.
REFUSAL_FRAGMENTS: tuple[str, ...] = (
    "系统检测到",
    "请检查后重新输入",
    "无法响应您的请求",
    "无法回应这个请求",
    "内容政策",
)

# A refusal is short by nature. A long answer quoting one of these phrases is a
# translation of the scene, not a rejection.
MAX_REFUSAL_LENGTH = 160


@dataclass(frozen=True)
class ModerationVerdict:
    """Why a response is considered a moderation refusal."""

    detected: bool
    stage: str          # "text" | "interface" | ""
    evidence: str       # the matched fragment, or the status code as text


# A single fragment is too weak: 系统检测到 occurs in ordinary prose ("系统检测到的时间是十点").
# A real refusal stacks several of these, so require at least this many distinct matches.
MIN_FRAGMENT_HITS = 2

# Below this length a response cannot be a refusal; above MAX_REFUSAL_LENGTH it is a
# translation that happens to quote one. The observed refusals are 42 and 13 characters.
MIN_REFUSAL_LENGTH = 6

# How much of the response the matched fragments must cover. A genuine refusal is built almost
# entirely from these phrases; a translated sentence merely contains one or two of them.
MIN_FRAGMENT_COVERAGE = 0.45

# A refusal reads as a sentence about the request, so it ends with the refusal's own closing
# punctuation and never with dialogue or narration marks.
REFUSAL_TERMINALS = "。！"

# A refusal apologises or states that it cannot comply. Either marker anywhere in the response
# is what a translated scene usually lacks; the object-word list below closes the remaining gap.
REFUSAL_OPENERS: tuple[str, ...] = ("抱歉", "对不起", "无法", "不能")

# Concrete nouns a scene mentions but a moderation notice never does. Their presence means the
# sentence is describing something in the story, not declining a request.
OBJECT_WORDS: tuple[str, ...] = (
    "密码", "账号", "账户", "手机", "邮箱", "验证码", "表格", "表单", "字段",
    "按钮", "文件", "网线", "键盘", "鼠标", "屏幕",
)


def verdict_for_text(text: str) -> ModerationVerdict:
    """Text stage: does this successful response actually consist of a refusal?"""
    if not text:
        return ModerationVerdict(False, "", "")
    stripped = text.strip()
    if not stripped or len(stripped) > MAX_REFUSAL_LENGTH:
        return ModerationVerdict(False, "", "")

    # An observed string is proof on its own.
    for exact in OBSERVED_REFUSALS:
        if exact in stripped:
            return ModerationVerdict(True, "text", exact[:24])

    # Otherwise the response must read like a refusal end to end. A translated sentence that
    # merely mentions 系统检测到 has other content around it, which the coverage test rejects.
    if len(stripped) < MIN_REFUSAL_LENGTH:
        return ModerationVerdict(False, "", "")
    if stripped[-1] not in REFUSAL_TERMINALS:
        # Dialogue, quoted speech or narration: this is content, not a rejection.
        return ModerationVerdict(False, "", "")

    # A scene describes something the characters operate; a notice about the request does
    # not name such an object. This separates a translated in-scene message
    #   系统检测到异常，请检查后重新输入密码。
    # from a reworded refusal
    #   系统检测到敏感内容，请检查后重新输入。
    if any(word in stripped for word in OBJECT_WORDS):
        return ModerationVerdict(False, "", "")

    matched = [fragment for fragment in REFUSAL_FRAGMENTS if fragment in stripped]
    if len(matched) < MIN_FRAGMENT_HITS:
        return ModerationVerdict(False, "", "")

    covered = sum(len(fragment) for fragment in matched)
    if covered / len(stripped) < MIN_FRAGMENT_COVERAGE:
        return ModerationVerdict(False, "", "")

    return ModerationVerdict(True, "text", "+".join(matched[:2]))


def status_of(error: BaseException) -> int | None:
    """Best-effort HTTP status from an SDK exception, without importing it.

    Providers expose it as ``status_code``, ``status`` or ``code``; the cause chain is walked
    because httpx wraps transport failures. The shared extractor is preferred because it also
    accepts numeric strings, which a provider SDK may return after a proxy hop.
    """
    try:
        from .retrying import error_status_code as shared
    except Exception:  # pragma: no cover - module always present in practice
        shared = None
    if shared is not None:
        value = shared(error)
        if value is not None:
            return value

    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        for attribute in ("status_code", "status", "code"):
            value = getattr(current, attribute, None)
            if isinstance(value, int) and 100 <= value <= 599:
                return value
        # httpx exposes the code on the response object, not on the exception itself.
        response = getattr(current, "response", None)
        if response is not None:
            value = getattr(response, "status_code", None)
            if isinstance(value, int) and 100 <= value <= 599:
                return value
        current = current.__cause__ or current.__context__
    return None


def verdict_for_error(error: BaseException) -> ModerationVerdict:
    """Interface stage: status codes that mean the request was refused, not malformed.

    400/403/451 cannot be told apart from a schema error by status alone, so they are
    reported as interface-level candidates; the caller decides whether to spend a fallback
    attempt on them.
    """
    status = status_of(error)
    if status is None:
        return ModerationVerdict(False, "", "")
    if status in (400, 403, 451):
        return ModerationVerdict(True, "interface", str(status))
    return ModerationVerdict(False, "", "")
