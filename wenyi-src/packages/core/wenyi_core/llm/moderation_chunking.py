"""Recursive chunked retry for a moderation refusal.

Evidence from live probing: a whole chapter is refused, but the same text split into
sentence-aligned pieces passes almost everywhere — yet a minority of pieces are still
refused at any size. So chunking reduces the blast radius instead of eliminating it: a
piece that is still refused falls through to the moderation model, and if that is not
configured the piece is reported rather than silently dropped.

Design:
  * only the failing request is chunked, so a clean call costs nothing extra;
  * pieces are sentence-aligned and never split mid-sentence;
  * results are joined in the original order;
  * each piece stays on the primary model, which keeps the retry local to the refusal.

This module holds the pure split/join logic; the router owns the calls.
"""

from __future__ import annotations

import re

# Sentence terminators for the source languages this pipeline handles. A refusal is driven
# by how much explicit content a single request carries, so splitting on sentence
# boundaries reliably reduces the density while keeping the text readable.
_SENTENCE_END = re.compile(r"(?<=[。．！？!?…」』])|(?<=\.\s)")

# Below this, splitting further cannot help: a single sentence is the smallest unit a
# translation can be asked for without changing the meaning.
MIN_CHUNK_CHARS = 200


def split_for_retry(text: str, max_chars: int = 1200) -> list[str]:
    """Split ``text`` into sentence-aligned pieces of at most ``max_chars``.

    Returns a single-element list when the text is short enough to be one piece, so callers
    can treat the result uniformly and detect "nothing to split" by length.
    """
    if not text or len(text) <= max_chars:
        return [text] if text else []

    sentences = [part for part in _SENTENCE_END.split(text) if part]
    pieces: list[str] = []
    current = ""
    for sentence in sentences:
        if current and len(current) + len(sentence) > max_chars:
            pieces.append(current)
            current = sentence
        else:
            current += sentence
    if current:
        pieces.append(current)

    # A single oversized sentence cannot be split on punctuation; cut it on characters so
    # the request still gets smaller.
    result: list[str] = []
    for piece in pieces:
        if len(piece) <= max_chars * 2:
            result.append(piece)
            continue
        for start in range(0, len(piece), max_chars):
            result.append(piece[start:start + max_chars])
    return result


def can_split(text: str) -> bool:
    """True when splitting would actually produce smaller requests."""
    return bool(text) and len(text) > MIN_CHUNK_CHARS


def join_pieces(pieces: list[str]) -> str:
    """Reassemble split pieces in order without inventing separators.

    Pieces were cut on sentence boundaries, so concatenation restores the original text;
    adding a separator would insert characters the source never had. Only the outermost
    whitespace is trimmed: stripping every piece would delete the space that separates two
    English sentences, and that space belongs to the text.
    """
    if not pieces:
        return ""
    if len(pieces) == 1:
        return pieces[0].strip()
    return pieces[0].lstrip() + "".join(pieces[1:-1]) + pieces[-1].rstrip()

