import queue
import socket
import threading
import time

import pytest
from signals import line
from test_terminal import BBS

from ecotel_studio.session import Session
from ecotel_studio.telnet_client import (DO, DONT, ECHO, IAC, NAWS, SB, SE, SGA, TTYPE, WILL, WONT,
                                         TelnetProtocol)
from ttylib.audio_io import SimulatedAudio
from ttylib.modem_config import ModemConfig


def proto():
    out = []
    return TelnetProtocol(out.append, 40, 24), out


def test_negotiation_answers():
    p, out = proto()
    p.receive(bytes([IAC, WILL, ECHO, IAC, DO, 99, IAC, WILL, 99]))
    assert out == [bytes([IAC, DO, ECHO]), bytes([IAC, WONT, 99]), bytes([IAC, DONT, 99])]
    assert p.server_echoes


def test_no_negotiation_loop():
    p, out = proto()
    p.receive(bytes([IAC, WILL, SGA]) * 3 + bytes([IAC, DO, SGA]) * 3 + bytes([IAC, DONT, 99, IAC, WONT, 99]))
    assert out == [bytes([IAC, DO, SGA]), bytes([IAC, WILL, SGA])]


def test_window_size_and_terminal_type():
    p, out = proto()
    p.receive(bytes([IAC, DO, NAWS, IAC, DO, TTYPE, IAC, SB, TTYPE, 1, IAC, SE]))
    assert out == [bytes([IAC, WILL, NAWS]), bytes([IAC, SB, NAWS, 0, 40, 0, 24, IAC, SE]),
                   bytes([IAC, WILL, TTYPE]), bytes([IAC, SB, TTYPE, 0]) + b"ANSI" + bytes([IAC, SE])]


def test_every_split_gives_the_same_data():
    data = b"A" + bytes([IAC, WILL, ECHO]) + b"B" + bytes([IAC, SB, 42, IAC, IAC, 7, IAC, SE]) + b"C\r\0D" + \
        bytes([IAC, IAC, IAC, 241]) + b"\r\nE"
    for cut in range(len(data) + 1):
        p, out = proto()
        assert p.receive(data[:cut]) + p.receive(data[cut:]) == b"AB" + b"C\rD\xff\r\nE"
        assert out == [bytes([IAC, DO, ECHO])]


def test_outgoing_encoding():
    p, _ = proto()
    assert p.encode(b"HI\r\xff") == b"HI\r\n\xff\xff"


class Bbs:
    """A small BBS on a real TCP socket."""

    def __init__(self):
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        self.got = queue.Queue()
        threading.Thread(target=self.run, daemon=True).start()

    @staticmethod
    def receive(c):
        try:
            return c.recv(100)
        except OSError:  # Windows, after the test has shut the socket down
            return b""

    def run(self):
        c, _ = self.srv.accept()
        self.c = c
        p = TelnetProtocol(lambda b: None)
        c.sendall(bytes([IAC, WILL, ECHO, IAC, WILL, SGA, IAC, DO, NAWS]))
        for i in range(0, len(BBS), 7):  # deliberately fragmented
            c.sendall(BBS[i:i + 7].encode())
        while data := self.receive(c):
            text = p.receive(data)
            if text:
                self.got.put(text)
                c.sendall(text.replace(b"\r\n", b"\r").replace(b"\r", b"\r\nYou chose it.\r\nCommand: "))


@pytest.fixture
def bridge():
    bbs, events = Bbs(), queue.Queue()
    audio = SimulatedAudio()
    ses = Session(audio, ModemConfig(baud=300), lambda k, p=None: events.put((k, p)))
    ses.link.wait_for_quiet = ses.link.echo_holdoff = 0
    ses.IDLE_FLUSH = 0.1

    def run_until(test, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                ses.handle(*events.get(timeout=0.02))
            except queue.Empty:
                pass
            ses.tick()
            if test():
                return True
        return False

    yield bbs, audio, ses, run_until
    ses.close()
    bbs.srv.close()


def silent(link):
    """Everything is sent and the receiver listens again."""
    return not (link.tx.pending_chars or link.tx.transmitting or link.rx.muted)


def heard(audio, config):
    """What a real display would show: decode everything that was played."""
    import numpy as np
    from signals import padded

    from ttylib.rx_decoder import decode_all, to_text
    x = padded(np.concatenate(audio.played), audio.rate) if audio.played else np.zeros(10)
    return to_text(decode_all(x, audio.rate, config)[0], "~")


def test_bbs_to_ecotel_and_back(bridge):
    bbs, audio, ses, run_until = bridge
    ses.link.rx.start()
    ses.telnet.connect("127.0.0.1", bbs.port)
    assert run_until(lambda: ses.feed.shown == "Command: " and silent(ses.link))
    text = heard(audio, ses.link.config)
    assert text[40:80] == "|   RETRO BBS     Node 1   300 baud    |" and text.endswith("Command: ")
    assert len(text) == 5 * 40 + 9
    # The ECOTEL user answers: audio -> modem -> telnet -> BBS -> echo -> terminal
    audio.feed(line("m\r", ses.link.config, audio.rate).astype("f4"))
    assert run_until(lambda: ses.terminal.line(8).startswith("You chose it."))
    sent = b""
    while not bbs.got.empty():
        sent += bbs.got.get()
    assert sent == b"m\r\n"
    assert run_until(lambda: ses.feed.shown == "Command: " and silent(ses.link))
    after = heard(audio, ses.link.config)[len(text):]
    assert after.split() == ["You", "chose", "it.", "Command:"]  # the "m" is not sent back


def test_line_mode_with_ga(bridge):
    bbs, audio, ses, run_until = bridge
    ses.line_mode, ses.turns.confirm_seconds = True, 0.2
    ses.link.rx.start()
    ses.telnet.connect("127.0.0.1", bbs.port)
    assert run_until(lambda: ses.feed.shown == "Command: " and silent(ses.link))
    audio.feed(line("files ga", ses.link.config, audio.rate).astype("f4"))
    assert run_until(lambda: not bbs.got.empty())
    assert bbs.got.get() == b"files\r\n"


def test_pc_keyboard_window_change_and_disconnect(bridge):
    bbs, audio, ses, run_until = bridge
    ses.bbs_to_ecotel = False
    ses.telnet.connect("127.0.0.1", bbs.port)
    assert run_until(lambda: ses.terminal.current_text() == "Command: ")
    ses.type_to_host("q\r")
    assert run_until(lambda: ses.terminal.line(8).startswith("You chose it."))
    assert not audio.played
    ses.set_host_rows(2)
    bbs.c.shutdown(socket.SHUT_RDWR)
    assert run_until(lambda: not ses.telnet.busy)
    assert not ses.telnet.connected and ses.telnet.send(b"x") is False


def test_connection_refused_is_reported():
    s = socket.create_server(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    events = queue.Queue()
    ses = Session(SimulatedAudio(), ModemConfig(), lambda k, p=None: events.put((k, p)))
    ses.telnet.connect("127.0.0.1", port)
    kind, text = events.get(timeout=5)
    assert kind == "telnet-closed" and "Cannot connect" in text
    ses.close()


def test_disconnect_works_even_if_shutdown_wakes_nobody(bridge, monkeypatch):
    bbs, _audio, ses, run_until = bridge                 # as on Windows
    ses.telnet.connect("127.0.0.1", bbs.port)
    assert run_until(lambda: ses.terminal.current_text() == "Command: ")
    monkeypatch.setattr(socket.socket, "shutdown", lambda *a: None)
    ses.telnet.disconnect()
    assert run_until(lambda: not ses.telnet.busy, 3) and not ses.telnet.connected
