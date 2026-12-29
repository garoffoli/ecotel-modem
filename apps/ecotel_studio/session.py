"""Everything ECOTEL Modem Studio does, without any GUI."""
from __future__ import annotations

import codecs
import time

from ttylib.link import ModemLink
from ttylib.rx_decoder import to_text
from ttylib.tdd import TurnDetector

from .ecotel_feed import EcotelFeed
from .telnet_client import TelnetClient
from .phone import Phone
from .terminal import VirtualTerminal
from .text_prep import to_ascii


class Session:
    """Routes data between BBS, virtual terminal, PC keyboard and ECOTEL.

    All methods must be called from one thread (the GUI's).  Worker-thread
    events are handed to ``post`` and come back through ``handle``.
    """

    IDLE_FLUSH = 0.5  # quiet time after which an unfinished row is a prompt

    def __init__(self, backend, config, post, input_device="Default", output_device="Default",
                 host_rows=24):
        self.link = ModemLink(backend, config, post, input_device, output_device)
        self.telnet = TelnetClient(lambda k, p: post("telnet-" + k, p), 40, host_rows)
        self.terminal = VirtualTerminal(40, host_rows)
        self.feed = EcotelFeed(self.terminal, self._to_ecotel)
        self.terminal.on_reply = lambda s: self.telnet.send(s.encode("ascii"))
        self.on_error = lambda text: None
        self.phone = Phone(self.link, backend, post, lambda text: self.on_error(text))
        self.turns = TurnDetector()
        self.bbs_to_ecotel = True
        self.ecotel_to_bbs = True
        self.line_mode = False        # collect ECOTEL text until CR or GA, then send the line
        self.bad_char = "?"           # shown in place of a character with wrong parity
        self.encoding = "cp437"
        self._decoder = codecs.getincrementaldecoder("cp437")("replace")
        self._last_host_data = None

    def set_host_rows(self, rows: int) -> None:
        self.terminal = VirtualTerminal(40, rows)
        old = self.feed
        self.feed = EcotelFeed(self.terminal, self._to_ecotel, old.line_ending, old.skip_blank)
        self.terminal.on_reply = lambda s: self.telnet.send(s.encode("ascii"))
        self.telnet.cols, self.telnet.rows = 40, rows
        if self.telnet.connected:
            self.telnet.protocol.rows = rows
            self.telnet.protocol.send_window_size()

    def set_encoding(self, name: str) -> None:
        self._decoder = codecs.getincrementaldecoder(name)("replace")
        self.encoding = name

    # -- events ---------------------------------------------------------------

    def handle(self, kind, payload) -> str:
        """Process one event; returns text received from the ECOTEL, if any."""
        if kind == "telnet-connected":
            self._decoder.reset()
            self.terminal.reset()
            self.feed.reset()
            self.turns.clear()
        elif kind == "telnet-data":
            self.feed.enabled = self.bbs_to_ecotel
            self.write_screen(self._decoder.decode(payload))
            self._last_host_data = time.monotonic()
        elif kind.startswith("sip-"):
            self.phone.handle(kind, payload)
        elif kind == "rx-chars":
            text = to_text(payload, self.bad_char)
            self._from_ecotel(text)
            return text
        return ""

    def write_screen(self, text: str) -> None:
        self.terminal.write(to_ascii(text)[0])

    def tick(self) -> None:
        """Call a few times per second."""
        self.phone.tick()
        if self._last_host_data and time.monotonic() - self._last_host_data > self.IDLE_FLUSH:
            self._last_host_data = None
            self.feed.flush_partial()
        if self.line_mode and self.telnet.connected:
            turn = self.turns.poll()
            if turn:
                self._send_line(turn[1])

    # -- ECOTEL side ------------------------------------------------------------

    def _to_ecotel(self, text: str) -> None:
        try:
            self.link.tx.send(text, "BBS")
        except (ValueError, RuntimeError) as exc:
            self.on_error(str(exc))

    def _from_ecotel(self, text: str) -> None:
        if not (self.telnet.connected and self.ecotel_to_bbs):
            self.feed.enabled = False  # already on the ECOTEL's own display
            self.terminal.write(text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n"))
            self.feed.enabled = self.bbs_to_ecotel
            return
        self.feed.typed_on_ecotel(text)
        if not self.line_mode:
            self.telnet.send(self._encode(text.replace("\r\n", "\r").replace("\n", "\r")))
            return
        for ch in text:
            if ch in "\r\n":
                forced = self.turns.force()
                self._send_line(forced[1] if forced else "")
            else:
                for _marker, message in self.turns.feed(ch):
                    self._send_line(message)

    def _send_line(self, line: str) -> None:
        self.telnet.send(self._encode(line + "\r"))

    def _encode(self, text: str) -> bytes:
        return text.encode(self.encoding, "replace")

    # -- PC side ------------------------------------------------------------------

    def type_to_host(self, text: str) -> None:
        """PC keyboard to the BBS.  The BBS echoes; without ECHO we do it."""
        self.telnet.send(self._encode(text))
        if not self.telnet.protocol.server_echoes:
            self.write_screen(text.replace("\r", "\r\n"))

    def send_to_ecotel(self, text: str, label="PC", show=True, **kw):
        clean, _lost = to_ascii(text)
        job = self.link.tx.send(clean, label, **kw)
        if show:
            self.feed.enabled = False
            self.write_screen(clean.replace("\r\n", "\n").replace("\n", "\r\n"))
            self.feed.enabled = self.bbs_to_ecotel
            self.feed.typed_on_ecotel(clean)  # it is on the display already
        return job

    def close(self) -> None:
        self.telnet.disconnect()
        self.phone.close()
        self.link.close()
