"""Keeps the ECOTEL's display in step with the virtual terminal.

The ECOTEL is treated as what it is known to be: a display that shows
characters one after another and starts a new row after 40 of them.  It is
NOT assumed to understand cursor addressing.  Screens are therefore sent row
by row, as rows are completed, with their inner spacing intact.
"""
from __future__ import annotations

LINE_ENDINGS = {"pad": "Pad with spaces to 40", "crlf": "CR LF", "cr": "CR", "lf": "LF"}


def end_of_line(line: str, mode: str, cols: int = 40) -> str:
    """What moves the display from the end of ``line`` to the next row."""
    used = len(line) % cols
    if line and used == 0:
        return ""  # a full row has already wrapped
    if mode == "pad":
        return " " * (cols - used)
    return {"crlf": "\r\n", "cr": "\r", "lf": "\n"}[mode]


class EcotelFeed:
    """Connects a VirtualTerminal to ``send(text)``.

    ``row_left`` handles completed rows; ``flush_partial`` is called after the
    host has been quiet for a moment and sends an unfinished row (a prompt).
    ``typed_on_ecotel`` records characters the ECOTEL's own user typed: they
    are already on its display, so the host's echo is not sent back.
    """

    def __init__(self, terminal, send, line_ending="pad", skip_blank=True):
        self.t, self.send = terminal, send
        self.line_ending, self.skip_blank = line_ending, skip_blank
        self.shown = ""  # what the ECOTEL shows on its current row
        self.enabled = True
        terminal.on_row_left = self.row_left

    def reset(self):
        self.shown = ""

    def typed_on_ecotel(self, text: str) -> None:
        for ch in text:
            if ch in "\r\n":
                continue
            self.shown = self.shown[:-1] if ch in "\b\x7f" else self.shown + ch
        self.shown = self.shown[-self.t.cols:]

    def _missing(self, row: str) -> str:
        """Text to send so that the current ECOTEL row reads ``row``."""
        a, b = self.shown.casefold(), row.casefold()  # the ECOTEL shows lower case
        if b.startswith(a):
            return row[len(self.shown):]
        if a.rstrip().startswith(b.rstrip()):
            return ""
        lead = end_of_line(self.shown, self.line_ending, self.t.cols) if self.shown else ""
        self.shown = ""
        return lead + row

    def row_left(self, row: str) -> None:
        if not self.enabled:
            return
        if not row and not self.shown and self.skip_blank:
            return
        out = self._missing(row)
        final = self.shown if len(self.shown) > len(row) else row
        out += end_of_line(final, self.line_ending, self.t.cols)
        self.shown = ""
        if out:
            self.send(out)

    def flush_partial(self) -> None:
        if not self.enabled or not self.t.current_dirty:
            return
        row = self.t.current_text()
        if not row.strip():
            return
        out = self._missing(row)
        if out:
            self.shown = row
            self.send(out)
        if len(self.shown) >= self.t.cols:
            self.shown = ""  # wrapped: the ECOTEL is on a fresh row
