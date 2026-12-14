"""Place annotations into exported XHTML: superscript markers and per-chapter note pages.

Kept separate from the writers so every format can reuse it. The EPUB path calls it after the
chapter documents exist; a future HTML or DOCX path can call the same functions with its own
markup.

Three rules the implementation follows, all learned from building this by hand:

  * a marker goes immediately after the paragraph text, inside the same block, so a reader's eye
    stays on the sentence the note explains;
  * note pages are numbered per chapter, restarting at 1, because a reader thinks in chapters;
  * identifiers are prefixed with the chapter, since three pages each holding a note "1" is an
    invalid document.
"""

from __future__ import annotations

import html
import re
from typing import Any

from ...review.annotations import Annotation, AnnotationSet, squash

MARKER_CLASS = "annotation-ref"
NOTE_CLASS = "annotation-note"
NOTES_CLASS = "annotation-notes"

CHAPTER_CSS = (
    "body{font-family:serif;line-height:1.7;margin:1.1em}"
    "h2{font-size:1.05em;margin:0 0 1em;border-bottom:1px solid #bbb;padding-bottom:.35em}"
    f".{NOTE_CLASS}{{margin:0 0 1.1em}}"
    f".{NOTE_CLASS} .n{{font-weight:bold;margin:0;font-size:.85em;color:#666}}"
    f".{NOTE_CLASS} p{{margin:0;text-indent:0;font-size:.95em}}"
    f".{MARKER_CLASS}{{font-size:.7em;vertical-align:super;text-decoration:none}}"
    ".back{font-size:.8em;text-decoration:none;color:#888}"
    # The end-of-chapter note block: a rule separates it from the prose, and the list keeps the
    # numbers aligned with the superscripts.
    f".{NOTES_CLASS}{{margin-top:2.4em;padding-top:.9em;border-top:1px solid #999;font-size:.9em}}"
    f".{NOTES_CLASS} h3{{font-size:1em;margin:0 0 .6em;letter-spacing:.1em}}"
    f".{NOTES_CLASS} ol{{margin:0;padding-left:1.6em}}"
    f".{NOTES_CLASS} li{{margin:0 0 .5em;line-height:1.75}}"
)


def _paragraph_text(inner: str) -> str:
    """Visible text of an element, for matching against an anchor."""
    return squash(re.sub(r"<[^>]+>", "", inner))


def _insert_after_anchor(markup_inner: str, anchor: str, marker: str) -> str | None:
    """Insert ``marker`` right after the anchor inside raw markup, or return None.

    ``anchor`` is stored squashed — NFKC, case-folded, whitespace removed — while the markup keeps
    its original characters, so a plain substring search never matches. Walk the visible characters
    instead, counting the same way ``squash`` does, and drop the marker once the anchor's last
    character has been passed. That survives fullwidth forms, case differences, intervening spaces
    and inline tags wrapping part of the anchor.
    """
    target = squash(anchor)
    if not target:
        return None

    visible = squash(re.sub(r"<[^>]+>", "", markup_inner))
    position = visible.find(target)
    if position < 0:
        return None
    end = position + len(target)

    seen = 0
    depth = 0
    index = 0
    while index < len(markup_inner):
        char = markup_inner[index]
        if char == "<":
            depth += 1
            index += 1
            continue
        if char == ">":
            depth = max(0, depth - 1)
            index += 1
            continue
        if depth == 0:
            count = len(squash(char))
            if count:
                seen += count
                if seen >= end:
                    return markup_inner[: index + 1] + marker + markup_inner[index + 1:]
        index += 1
    return None


def insert_markers(
    document: str,
    annotations: list[Annotation],
    *,
    chapter_key: str,
) -> tuple[str, list[Annotation]]:
    """Add superscript markers, grouping notes that share a paragraph.

    Three behaviours matter here, each learned from a failing case:

    * notes pointing into the same paragraph are emitted together, in note order, so a reader
      sees 1 2 rather than a pair of markers glued into one glyph;
    * one anchor yields one marker even if two notes were filed against it, because a second
      number on the same clause tells the reader nothing;
    * a paragraph that already carries a marker is left alone, so re-running over a rendered
      document cannot stack duplicates. The anchor still matches after tags are stripped, which
      is exactly why this guard is needed.

    The marker goes straight after the anchored words, so a superscript sits on the phrase the note
    explains rather than at the end of the paragraph.
    """
    by_anchor: dict[str, Annotation] = {}
    for annotation in annotations:
        needle = squash(annotation.anchor)
        if not needle or not annotation.number:
            continue
        by_anchor.setdefault(needle, annotation)

    placed: list[Annotation] = []
    used: set[str] = set()

    def marker_html(annotation: Annotation) -> str:
        return (
            f'<sup><a class="{MARKER_CLASS}" href="#note-{chapter_key}-{annotation.number}" '
            f'id="ref-{chapter_key}-{annotation.number}">{annotation.number}</a></sup>'
        )

    def repl(match: re.Match[str]) -> str:
        inner = match.group(1)
        if MARKER_CLASS in inner:
            # Already marked by an earlier pass; adding another would duplicate the numbering.
            return match.group(0)
        text_only = _paragraph_text(inner)
        hits = [
            annotation
            for needle, annotation in by_anchor.items()
            if needle in text_only and needle not in used
        ]
        if not hits:
            return match.group(0)
        hits.sort(key=lambda a: a.number)
        for annotation in hits:
            used.add(squash(annotation.anchor))

        working = inner
        for annotation in hits:
            marker = marker_html(annotation)
            positioned = _insert_after_anchor(working, annotation.anchor, marker)
            # When the anchor cannot be located the marker still goes in, at the end of the
            # paragraph: a note at the paragraph it explains beats losing the note entirely.
            working = positioned if positioned is not None else working + marker

        placed.extend(hits)
        return f"<p>{working}</p>"

    updated = re.sub(r"<p>(.*?)</p>", repl, document, flags=re.S)
    return updated, placed


def build_chapter_notes(
    *,
    title: str,
    annotations: list[Annotation],
    chapter_key: str,
) -> str:
    """One chapter's notes as a block appended to the chapter, not a separate page.

    The block sits at the end of the chapter, so the notes appear before the next chapter begins
    and the reader never leaves the text to look one up.
    """
    items = "".join(
        f'<li id="note-{chapter_key}-{a.number}">{html.escape(a.note)}'
        f' <a href="#ref-{chapter_key}-{a.number}" class="back">↩</a></li>'
        for a in annotations
    )
    return (
        f'<section class="{NOTES_CLASS}">'
        f"<h3>{html.escape(title)}</h3>"
        f"<ol>{items}</ol>"
        f"</section>"
    )


def build_notes_page(
    *,
    title: str,
    annotations: list[Annotation],
    chapter_key: str,
    lang: str = "zh-Hans",
) -> str:
    """One chapter's notes, as a standalone XHTML document."""
    items = []
    for annotation in annotations:
        uid = f"{chapter_key}-{annotation.number}"
        items.append(
            f'<div class="{NOTE_CLASS}" id="note-{uid}">'
            f'<p class="n">〔{annotation.number}〕'
            f' <a href="#ref-{uid}" class="back">↩</a></p>'
            f"<p>{html.escape(annotation.note)}</p>"
            f"</div>"
        )
    body = "".join(items)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" '
        f'lang="{lang}" xml:lang="{lang}"><head>'
        f"<title>{html.escape(title)} · 注释</title>"
        f"<style>{CHAPTER_CSS}</style></head><body>"
        f"<h2>{html.escape(title)} · 注释</h2>{body}"
        "</body></html>"
    )


def renumber_for(paragraphs: list[str], value: AnnotationSet) -> list[Annotation]:
    """Assign reading order to whatever the caller already chose.

    The caller ran ``exportable()`` to decide which notes belong in the book, so filtering again
    here would silently undo that decision — the analysis kinds are exactly the ones
    ``include_plot`` lets through, and ``reader_notes()`` would drop them again.
    """
    value.renumber(paragraphs)
    ordered = sorted(value.annotations, key=lambda a: a.number or 10**6)
    return [a for a in ordered if a.number]


def collect_issues(value: AnnotationSet) -> list[dict[str, Any]]:
    """Translation problems raised while writing these notes."""
    result = []
    for annotation in value.annotations:
        issue = annotation.issue
        if not isinstance(issue, dict) or issue.get("origin") != "annotation":
            continue
        result.append(
            {
                "chapter": annotation.chapter,
                "anchor": annotation.anchor,
                "note": annotation.note,
                "detail": str(issue.get("detail") or ""),
                "suggestion": str(issue.get("suggestion") or ""),
            }
        )
    return result
