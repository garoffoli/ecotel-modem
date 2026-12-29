"""Turn taking, and whole ELIZATTY conversations through simulated audio."""
import queue
import time

import numpy as np
import pytest
from signals import line, padded

from elizatty.conversation import Conversation
from elizatty.eliza_engine import Eliza
from test_eliza import SCRIPT, TALKS
from ttylib.audio_io import SimulatedAudio
from ttylib.link import ModemLink
from ttylib.modem_config import ModemConfig
from ttylib.rx_decoder import decode_all, to_text
from ttylib.tdd import TurnDetector, with_ga


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


@pytest.fixture
def det():
    clock = Clock()
    d = TurnDetector(1.5, clock)
    d.tick = lambda s: (setattr(clock, "t", clock.t + s), d.poll())[1]
    return d


def test_ga_split_over_any_blocks_and_pauses(det):
    for ch in "i feel fine g":
        assert det.feed(ch) == [] and det.tick(5) is None  # silence alone never ends a turn
    assert det.feed("a") == []
    assert det.tick(1.0) is None
    assert det.tick(1.0) == ("GA", "i feel fine")
    assert det.pending == ""


def test_ga_followed_by_delimiter_is_immediate(det):
    assert det.feed("HELLO GA\r\n") == [("GA", "HELLO")]
    assert det.feed("HELLO GA.") == [("GA", "HELLO")]


def test_words_containing_ga(det):
    assert det.feed("I LIKE MY GARDEN AND LADY GAGA AND YOGA") == []
    assert det.tick(10) is None
    assert det.feed(" GA") == [] and det.tick(2) == ("GA", "I LIKE MY GARDEN AND LADY GAGA AND YOGA")


def test_corrections_sk_and_force(det):
    det.feed("HELLP\bO G")
    det.feed("A")
    assert det.tick(2) == ("GA", "HELLO")
    det.feed("BYE SKSK")
    assert det.tick(2) == ("SK", "BYE")
    det.feed("I ASK")
    assert det.tick(2) is None
    assert det.force() == ("GA", "I ASK") and det.force() is None


def test_with_ga():
    assert with_ga("HELLO") == "HELLO GA" and with_ga("HELLO GA ") == "HELLO GA"
    assert with_ga("I LIKE YOGA") == "I LIKE YOGA GA"


class Call:
    """An ECOTEL user on the far side of a noisy simulated line."""

    def __init__(self, baud, framing="7E2"):
        self.audio = SimulatedAudio(noise=0.03)
        self.cfg = ModemConfig(baud=baud, framing=framing)
        self.q, self.lines = queue.Queue(), []
        self.link = ModemLink(self.audio, self.cfg, lambda k, p=None: self.q.put((k, p)))
        self.link.wait_for_quiet = self.link.echo_holdoff = 0
        self.talk = Conversation(self.link, Eliza(SCRIPT), lambda w, t: self.lines.append((w, t)))
        self.talk.turns.confirm_seconds = 0.15
        self.link.rx.start()

    def run(self, test, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                self.talk.handle(*self.q.get(timeout=0.02))
            except queue.Empty:
                pass
            self.talk.tick()
            if test():
                return True
        return False

    def say(self, *bursts):
        """Send text, one carrier burst per item; return what comes back."""
        self.audio.played.clear()
        n = sum(w == "eliza" for w, _ in self.lines)
        for b in bursts:
            s = line(b, self.cfg, self.audio.rate).astype("f4")
            for i in range(0, len(s), 700):
                self.audio.feed(s[i:i + 700])
        assert self.run(lambda: sum(w == "eliza" for w, _ in self.lines) > n and self.audio.played
                        and not self.link.tx.transmitting and not self.link.tx.pending_chars)
        return to_text(decode_all(padded(np.concatenate(self.audio.played), self.audio.rate),
                                  self.audio.rate, self.cfg)[0], "~")


@pytest.mark.parametrize("baud,framing", [(110, "7E2"), (300, "7E2"), (300, "7E1"), (300, "7N1")])
def test_published_conversation_over_the_line(baud, framing):
    call = Call(baud, framing)
    try:
        for said, reply in TALKS["cacm_1966"]:
            assert call.say(said.lower() + " ga") == " " + reply + " GA"
    finally:
        call.link.close()


def test_fragmented_turn_and_no_labels():
    call = Call(110)
    try:
        assert call.say("I FE", "EL FI", "NE G", "A") == " TELL ME MORE ABOUT SUCH FEELINGS GA"
        assert ("caller", "I FEEL FINE GA") in call.lines
        assert not any(x in str(call.audio.played) for x in ("ELIZA", "USER"))
    finally:
        call.link.close()


def test_text_without_ga_gets_no_answer():
    call = Call(300)
    try:
        call.audio.feed(line("I FEEL FINE", call.cfg, call.audio.rate).astype("f4"))
        assert call.run(lambda: call.talk.turns.pending == "I FEEL FINE")
        assert not call.run(lambda: call.audio.played, timeout=1)
        call.talk.force_turn()
        assert call.run(lambda: call.audio.played)
    finally:
        call.link.close()


def test_local_use_without_audio():
    call = Call(110)
    try:
        assert call.talk.local("I FEEL FINE", False) == "TELL ME MORE ABOUT SUCH FEELINGS"
        assert call.talk.local("I feel fine GA", False) == "DO YOU OFTEN FEEL FINE"
        assert not call.audio.played and call.talk.local("  ", False) == ""
    finally:
        call.link.close()
