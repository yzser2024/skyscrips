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

CHAPTER_CSS = (
    "body{font-family:serif;line-height:1.7;margin:1.1em}"
    "h2{font-size:1.05em;margin:0 0 1em;border-bottom:1px solid #bbb;padding-bottom:.35em}"
    f".{NOTE_CLASS}{{margin:0 0 1.1em}}"
    f".{NOTE_CLASS} .n{{font-weight:bold;margin:0;font-size:.85em;color:#666}}"
    f".{NOTE_CLASS} p{{margin:0;text-indent:0;font-size:.95em}}"
    f".{MARKER_CLASS}{{font-size:.7em;vertical-align:super;text-decoration:none}}"
    ".back{font-size:.8em;text-decoration:none;color:#888}"
)


def _paragraph_text(inner: str) -> str:
    """Visible text of an element, for matching against an anchor."""
    return squash(re.sub(r"<[^>]+>", "", inner))


def insert_markers(
    document: str,
    annotations: list[Annotation],
    *,
    chapter_key: str,
) -> tuple[str, list[Annotation]]:
    """Add superscript markers, grouping notes that share a paragraph.

    Running one substitution per note produced back-to-back markers (``¹²``) whenever two notes
    pointed into the same paragraph, because the stripped text still matched after the first
    insertion. Walking the paragraphs once and emitting every marker for a paragraph together
    keeps the markers in note order and readable.
    """
    by_paragraph: dict[str, list[Annotation]] = {}
    for annotation in annotations:
        needle = squash(annotation.anchor)
        if not needle or not annotation.number:
            continue
        by_paragraph.setdefault(needle, []).append(annotation)

    placed: list[Annotation] = []
    used: set[str] = set()

    def repl(match: re.Match[str]) -> str:
        inner = match.group(1)
        text_only = _paragraph_text(inner)
        hits: list[Annotation] = []
        for needle, group in by_paragraph.items():
            if needle in text_only and needle not in used:
                hits.extend(group)
                used.add(needle)
        if not hits:
            return match.group(0)
        hits.sort(key=lambda a: a.number)
        # A thin separator keeps adjacent markers legible as two numbers rather than one.
        markers = "".join(
            f'<sup><a class="{MARKER_CLASS}" href="#note-{chapter_key}-{a.number}" '
            f'id="ref-{chapter_key}-{a.number}">{a.number}</a></sup>'
            + (f'<span class="marker-gap"> </span>' if i < len(hits) - 1 else '')
            for i, a in enumerate(hits)
        )
        placed.extend(hits)
        return f"<p>{inner}{markers}</p>"

    updated = re.sub(r"<p>(.*?)</p>", repl, document, flags=re.S)
    return updated, placed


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
    """Assign reading order and return only the notes that reach the book."""
    value.renumber(paragraphs)
    ordered = sorted(
        value.reader_notes(), key=lambda a: a.number or 10**6
    )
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
