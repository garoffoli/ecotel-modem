"""The TTY exchange between a caller and ELIZA, without any GUI."""
from __future__ import annotations

import time

from ttylib.rx_decoder import to_text
from ttylib.tdd import TurnDetector, with_ga

LEAD_IN = {"space": " ", "crlf": "\r\n", "none": ""}


class Conversation:
    """``on_line(who, text)`` receives transcript entries; who is ``caller``,
    ``eliza`` or ``note``."""

    def __init__(self, link, eliza, on_line, clock=time.monotonic):
        self.link, self.eliza, self._line = link, eliza, on_line
        self.turns = TurnDetector(clock=clock)
        self.lead_in = "space"   # keeps the reply apart from the caller's own "GA"
        self.bad_char = "?"

    def handle(self, kind, payload) -> None:
        if kind == "rx-chars":
            for turn in self.turns.feed(to_text(payload, self.bad_char)):
                self._turn(*turn)

    def tick(self) -> None:
        turn = self.turns.poll()
        if turn:
            self._turn(*turn)

    def force_turn(self) -> None:
        turn = self.turns.force()
        if turn:
            self._turn(*turn)

    def greet(self) -> None:
        self._line("eliza", self.eliza.hello)
        self._transmit(self.eliza.hello)

    def local(self, text: str, transmit: bool) -> str:
        """Typed on the PC.  A final GA is accepted but not needed."""
        detector = TurnDetector()
        done = detector.feed(text + " ")
        message = done[0][1] if done else text.strip()
        if not message:
            return ""
        self._line("caller", message)
        return self._answer(message, transmit)

    def clear(self) -> None:
        self.link.tx.cancel()
        self.turns.clear()
        self.eliza.reset()

    def _turn(self, marker, message):
        if message:
            self._line("caller", f"{message} {marker}")
        if marker == "SK":
            self._line("note", "Caller ended the conversation (SK).")
            self.eliza.reset()
        elif message:
            self._answer(message, True)

    def _answer(self, message, transmit) -> str:
        reply = self.eliza.respond(message)
        self._line("eliza", reply)
        if transmit:
            self._transmit(reply)
        return reply

    def _transmit(self, text):
        try:
            clean = text.encode("ascii", "replace").decode("ascii")
            self.link.tx.send(LEAD_IN[self.lead_in] + with_ga(clean), "ELIZA")
        except (ValueError, RuntimeError) as exc:
            self._line("note", f"Not transmitted: {exc}")
