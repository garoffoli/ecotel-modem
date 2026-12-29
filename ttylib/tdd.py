"""TTY/TDD turn taking: the textual GA (go ahead) and SK (stop keying) markers."""
from __future__ import annotations

import re
import time

_MARK = re.compile(r"(?:^|(?<=[^A-Z0-9]))(GA|SK(?:[\s]*SK)*)([^A-Z0-9]*)$")


class TurnDetector:
    """Assembles received characters into turns.

    A turn ends only when the *word* GA (or SK) is the last thing received.
    How the characters were split into audio blocks is irrelevant because the
    text accumulates here.

    "GA" may also be the beginning of a word (GARDEN, GAVE).  The marker is
    therefore accepted at once when a delimiter follows it, and otherwise
    after ``confirm_seconds`` without another character.  Silence alone never
    ends a turn: with no GA the text simply keeps waiting.
    """

    def __init__(self, confirm_seconds: float = 1.5, clock=time.monotonic):
        self.confirm_seconds = confirm_seconds
        self._clock = clock
        self._text = ""
        self._last = 0.0

    @property
    def pending(self) -> str:
        return self._text

    def feed(self, text: str) -> list[tuple[str, str]]:
        """Returns completed turns as (marker, message)."""
        turns = []
        for ch in text:
            self._last = self._clock()
            if ch in "\b\x7f":
                self._text = self._text[:-1]
                continue
            if ch in "\r\n\t\f":
                ch = " "
            if ord(ch) < 32:
                continue
            self._text += ch
            m = _MARK.search(self._text.upper())
            if m and m.group(2):
                turns.append(self._take(m))
        return turns

    def poll(self) -> tuple[str, str] | None:
        """Call regularly; confirms a marker that nothing has followed."""
        m = _MARK.search(self._text.upper())
        if m and self._clock() - self._last >= self.confirm_seconds:
            return self._take(m)
        return None

    def force(self) -> tuple[str, str] | None:
        """The operator decides the turn is over (e.g. the GA was garbled)."""
        text, self._text = self._text.strip(), ""
        return ("GA", text) if text else None

    def clear(self) -> None:
        self._text = ""

    def _take(self, m) -> tuple[str, str]:
        message, self._text = self._text[: m.start(1)].strip(), ""
        return ("GA" if m.group(1) == "GA" else "SK", message)


def with_ga(text: str) -> str:
    """Outgoing turn, ended by exactly one GA."""
    text = text.rstrip()
    return text if re.search(r"(?:^|[^A-Z0-9])GA$", text.upper()) else (text + " GA").strip()
