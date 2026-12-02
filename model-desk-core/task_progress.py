"""Plain-language execution progress from an executor's own explicit marker line.

The operator-facing first screen must answer "what is this task doing now" in
words a person can read, without exposing tool names, commands, prompts, token
counts or per-step statistics.  The only authoritative source for that is a
short line the executor itself writes; inferring progress from tool names is
explicitly out of scope.

Protocol
--------

An executor that wants to report a stage writes one line whose first column is
the literal marker::

    [[进展]] 已定位事件流入口，正在补解析

The marker must open the line at column 0.  Anything that a chat client would
render as *someone else's text* is refused, because an agent explaining or
quoting this protocol would otherwise publish its own example as a real stage:

* a block-quote line (``> [[进展]] …``),
* a list item (``- [[进展]] …``, ``1. [[进展]] …``) or an indented line,
* any line inside a fenced code block,
* a commentary line that merely mentions the marker,
* a line carrying a second marker (a template, not a report).

Other rules, all enforced here instead of in the view:

* A report is a *complete line*.  Streamed text arrives in chunks, so a partial
  tail is buffered until its newline; text that never terminates is dropped.
* The body is trimmed, whitespace-collapsed and bounded.  An empty body, a body
  that is only punctuation, or a body over ``MAX_CHARS`` is refused (a truncated
  message would misstate the stage).
* Each accepted report keeps the source frame it came from — the desktop
  bridge's ``turn``/``step``/``attemptId`` and the text cursor of the page that
  delivered it — so a duplicate cannot be re-attributed or replayed into a
  resumed attempt.
* Only the newest ``MAX_ITEMS`` reports are kept, and each carries the time it
  was first recorded.  The view never invents a time.

The parser is pure: it never reads a file, a socket or a task record, so the
same rules are used by the live watcher and by the read path.
"""

from __future__ import annotations

import re

MARKER = '[[进展]]'
MAX_CHARS = 120
MIN_CHARS = 2
MAX_ITEMS = 6
MAX_BUFFER = MAX_CHARS * 4

# The marker must be the first thing on the line: no quote marker, no bullet, no
# indent.  ``\\ufeff`` is the only tolerated prefix (a file may start with BOM).
_LINE = re.compile(
    r'^[\ufeff]?' + re.escape(MARKER) + r'[ \t:：]*(?P<body>.*)$')
_PUNCTUATION = re.compile(r'^[^\w\u3400-\u9fff]+$')
_FENCE = re.compile(r'^ {0,3}(?:```|~~~)')
_DECORATION = re.compile(r'^[ \t>]|^[-*+\u2022]\s|^\d+[.)]\s')


def normalize_body(value):
    """Return the displayable stage text, or ``''`` when it is not usable."""
    if not isinstance(value, str):
        return ''
    body = ' '.join(value.split())
    if len(body) < MIN_CHARS or len(body) > MAX_CHARS:
        return ''
    if _PUNCTUATION.match(body):
        return ''
    if MARKER in body:
        # A second marker inside the body means the line is a template or an
        # explanation of the protocol, not a real report.
        return ''
    return body


def is_standalone(line):
    """True only for a marker line the executor wrote as its own statement."""
    if not isinstance(line, str):
        return False
    stripped = line.rstrip('\r\n')
    if not stripped:
        return False
    if _DECORATION.match(stripped):
        return False
    return _LINE.match(stripped) is not None


def parse_line(line):
    """Extract one report from one complete, standalone line."""
    if not is_standalone(line):
        return ''
    return normalize_body(_LINE.match(line.rstrip('\r\n')).group('body'))


class _FenceState:
    """Track fenced code blocks so a quoted example is never a report."""

    def __init__(self):
        self.in_fence = False

    def standalone(self, line):
        """Consume one complete line; True when it may carry a real report."""
        if _FENCE.match(line):
            self.in_fence = not self.in_fence
            return False
        return not self.in_fence


class ProgressCollector:
    """Collect bounded reports, each with the frame and cursor it came from.

    ``consume(batch)`` accepts the desktop bridge's ``events`` shape and returns
    a list of records.  The caller stores them; this class owns no persistence.

    Deduplication is scoped to one attempt: the bridge can re-deliver a page
    after a reconnect, and the same text must not appear twice, but a new
    attempt (same session, another account via quota fallback) legitimately
    starts a fresh timeline.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.source = None
        self.tail = ''
        self.feed = _FenceState()
        self.seen = []
        self.attempt = None

    def _scope(self, frame):
        return (frame.get('turn'), frame.get('step'), frame.get('attemptId'))

    def _accept(self, body, frame, cursor):
        if not body:
            return None
        attempt = frame.get('attemptId')
        if attempt != self.attempt:
            # A different attempt is a different timeline: prior pages cannot
            # duplicate it, so the de-dupe window starts over.
            self.attempt = attempt
            self.seen = []
        key = (frame.get('turn'), frame.get('step'), attempt, body)
        if key in self.seen:
            return None
        self.seen.append(key)
        del self.seen[:-MAX_ITEMS * 2]
        return {'text': body, 'turn': frame.get('turn'), 'step': frame.get('step'),
                'attempt': attempt, 'text_cursor': cursor}

    def consume(self, batch):
        if not isinstance(batch, dict):
            return []
        if batch.get('textGap'):
            # Delivered text skipped ahead, so a half line may be lost forever.
            self.source, self.tail, self.feed = None, '', _FenceState()
        batch_turn = batch.get('turn')
        produced = []
        for frame in batch.get('chunks') or []:
            if not isinstance(frame, dict) or not isinstance(frame.get('text'), str):
                continue
            # The bridge stamps every frame with the real stream cursor it was
            # read at.  Prefer it over the page cursor, and refuse a frame whose
            # turn contradicts the page: mixing them would attribute a stage to
            # a turn it never came from.
            if batch_turn is not None and frame.get('turn') is not None \
                    and frame.get('turn') != batch_turn:
                continue
            cursor = frame.get('cursor')
            if not isinstance(cursor, int):
                cursor = batch.get('textCursorBefore')
            source = self._scope(frame)
            if source != self.source:
                # A different turn/step/attempt starts its own line buffer; the
                # unfinished tail of the previous source can never be completed
                # by this source's bytes.
                self.source, self.tail, self.feed = source, '', _FenceState()
            text = self.tail + frame['text']
            self.tail = ''
            parts = text.split('\n')
            # The last part is an unfinished line: keep it for the next chunk.
            self.tail = parts.pop()
            for line in parts:
                if not self.feed.standalone(line):
                    continue
                entry = self._accept(parse_line(line), frame, cursor)
                if entry is not None:
                    produced.append(entry)
            # A runaway partial line can never become a report: drop it early so
            # the buffer stays bounded even if the executor never ends the line.
            if len(self.tail) > MAX_BUFFER:
                self.tail = ''
        return produced
