"""Telephone audio: G.711, RTP, and the audio back end the modem uses during a call."""
from __future__ import annotations

import random
import socket
import struct
import threading
import time

import numpy as np

from ttylib.audio_io import AudioError

RATE = 8000
FRAME = 160  # 20 ms


# -- G.711 ------------------------------------------------------------------------------


def _ulaw_table():
    c = ~np.arange(256) & 0xFF
    mag = (((c & 15) << 3) + 0x84 << ((c >> 4) & 7)) - 0x84
    return np.where(c & 0x80, -mag, mag) / 32768.0


def _alaw_table():
    c = np.arange(256) ^ 0x55
    seg, m = (c >> 4) & 7, (c & 15) << 4
    mag = np.where(seg == 0, m + 8, (m + 0x108) << np.maximum(seg - 1, 0))
    return np.where(c & 0x80, mag, -mag) / 32768.0


_TABLES = {0: _ulaw_table(), 8: _alaw_table()}


def _encoder(table):
    """Nearest decision for every 16-bit value: rounding to the closest code word."""
    order = np.argsort(table, kind="stable")
    levels = table[order]
    x = np.arange(-32768, 32768) / 32768.0
    return order[np.searchsorted((levels[1:] + levels[:-1]) / 2, x)].astype(np.uint8)


_ENCODERS = {k: _encoder(t) for k, t in _TABLES.items()}
SILENCE = {0: 0xFF, 8: 0xD5}


def g711_encode(samples, payload_type: int) -> bytes:
    i = np.clip(np.round(np.asarray(samples) * 32768.0), -32768, 32767).astype(np.int32) + 32768
    return _ENCODERS[payload_type][i].tobytes()


def g711_decode(data: bytes, payload_type: int) -> np.ndarray:
    return _TABLES[payload_type][np.frombuffer(data, np.uint8)].astype(np.float32)


# -- reception order ------------------------------------------------------------------------


class Depacketizer:
    """Puts packets back in order and returns a gap-free sample stream.

    A modem needs constant timing far more than low delay, so nothing is ever
    stretched or skipped: a missing packet becomes silence of the same length.
    """

    WAIT_PACKETS = 5      # a missing packet is given up after this many later ones
    MAX_GAP = RATE        # longer jumps are a new stream, not a loss

    def __init__(self):
        self.received = self.lost = self.late = 0
        self._ssrc = None

    def _restart(self, ssrc, seq, ts):
        self._ssrc, self._next_ts, self._last_seq = ssrc, ts, (seq - 1) & 0xFFFF
        self._held: dict[int, tuple[int, np.ndarray]] = {}

    def push(self, ssrc: int, seq: int, ts: int, samples: np.ndarray) -> list[np.ndarray]:
        self.received += 1
        if ssrc != self._ssrc:
            self._restart(ssrc, seq, ts)
        ahead = ((ts - self._next_ts + 0x80000000) & 0xFFFFFFFF) - 0x80000000
        if ahead < -self.MAX_GAP or ahead > 4 * self.MAX_GAP:
            self._restart(ssrc, seq, ts)
        elif ahead < 0 and len(samples):
            self.late += 1
            return []
        if len(samples):
            self._held[ts] = (seq, samples)
        elif seq == (self._last_seq + 1) & 0xFFFF:
            self._last_seq = seq  # comfort noise or key press: no audio of its own
        out = []
        while self._held:
            ts = min(self._held, key=lambda t: (t - self._next_ts) & 0xFFFFFFFF)
            gap = (ts - self._next_ts) & 0xFFFFFFFF
            seq, data = self._held[ts]
            if gap and seq != (self._last_seq + 1) & 0xFFFF:
                if len(self._held) < self.WAIT_PACKETS:
                    break
                self.lost += max(1, ((seq - self._last_seq) & 0xFFFF) - 1)
            if gap:
                out.append(np.zeros(gap, np.float32))
            out.append(data)
            del self._held[ts]
            self._last_seq = seq
            self._next_ts = (ts + len(data)) & 0xFFFFFFFF
        return out


# -- the media stream --------------------------------------------------------------------------


class RtpSession:
    """One call's audio.  Sends continuously: silence when there is nothing to
    say, because gaps make gateways adjust delays, which would break the tones."""

    def __init__(self, local_ip="0.0.0.0"):
        self._sock = None
        for _ in range(50):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.bind((local_ip, random.randrange(10000, 60000, 2)))
                self._sock = sock
                break
            except OSError:
                sock.close()
        if not self._sock:
            raise AudioError("No free network port for call audio.")
        self.port = self._sock.getsockname()[1]
        self._sock.settimeout(0.2)
        self._cv = threading.Condition()
        self._fifo = np.zeros(0, np.float32)
        self._busy = False       # a transmission is in progress
        self.underflows = 0
        self._listeners: list = []
        self.depacketizer = Depacketizer()
        self.payload_type = 8
        self.remote = None
        self._source = None
        self.sending = True      # False while the other side has put us on hold
        self.last_packet = 0.0
        self._open = True
        self._threads: list[threading.Thread] = []

    @property
    def open(self) -> bool:
        return self._open

    def start(self, host: str, port: int, payload_type: int) -> None:
        """Begin, or change the destination during the call."""
        with self._cv:
            if self.remote != (host, port):
                self._source = None
            self.remote, self.payload_type = (host, port), payload_type
            if not self._threads and self._open:
                self.last_packet = time.monotonic()
                self._threads = [threading.Thread(target=f, name=n, daemon=True)
                                 for f, n in ((self._send_loop, "rtp-tx"), (self._recv_loop, "rtp-rx"))]
                for t in self._threads:
                    t.start()

    def close(self) -> None:
        with self._cv:
            self._open = False
            self._cv.notify_all()
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(1)
        self._sock.close()

    def add_listener(self, fn):
        self._listeners.append(fn)

    def remove_listener(self, fn):
        if fn in self._listeners:
            self._listeners.remove(fn)

    # sending

    def write(self, samples, limit: int = RATE // 5) -> bool:
        """Queue audio; blocks while more than ``limit`` samples are waiting."""
        with self._cv:
            before, self._busy = self.underflows, True
            self._fifo = np.concatenate([self._fifo, np.asarray(samples, np.float32)])
            self._cv.wait_for(lambda: len(self._fifo) <= limit or not self._open)
            if not self._open:
                raise AudioError("The call has ended.")
            return self.underflows != before

    def push(self, samples, keep: int = RATE // 4) -> None:
        """Queue live audio without blocking; the oldest is dropped if it piles up.

        A microphone does not deliver to the millisecond.  After running empty
        a head start is added, or silence would be cut into the characters."""
        with self._cv:
            if not len(self._fifo):
                self._fifo = np.zeros(max(480, 2 * len(samples)), np.float32)
            self._fifo = np.concatenate([self._fifo, np.asarray(samples, np.float32)])[-keep:]

    def drain(self) -> None:
        with self._cv:
            self._busy = False
            if not self._cv.wait_for(lambda: not len(self._fifo) or not self._open, timeout=5) or not self._open:
                raise AudioError("The call has ended.")

    def discard(self) -> None:
        with self._cv:
            self._fifo, self._busy = self._fifo[:0], False
            self._cv.notify_all()

    def _take(self) -> np.ndarray:
        with self._cv:
            block, self._fifo = self._fifo[:FRAME], self._fifo[FRAME:]
            if len(block) < FRAME:
                if self._busy:
                    self.underflows += 1
                block = np.concatenate([block, np.zeros(FRAME - len(block), np.float32)])
            self._cv.notify_all()
            return block

    def _send_loop(self):
        seq, ts, ssrc = random.getrandbits(16), random.getrandbits(32), random.getrandbits(32)
        marker, due = 0x80, time.perf_counter()
        while self._open:
            due += FRAME / RATE
            wait = due - time.perf_counter()
            if wait > 0:
                time.sleep(wait)
            elif wait < -0.5:
                due = time.perf_counter()  # the PC was suspended: do not send a burst
            block = self._take()
            if self.sending:
                pt = self.payload_type
                packet = struct.pack("!BBHII", 0x80, marker | pt, seq, ts, ssrc) + g711_encode(block, pt)
                marker, seq = 0, (seq + 1) & 0xFFFF
                try:
                    self._sock.sendto(packet, self._source or self.remote)
                except OSError:
                    pass  # e.g. ICMP unreachable; the silence timer in the client decides
            ts = (ts + FRAME) & 0xFFFFFFFF

    # receiving

    def _recv_loop(self):
        while self._open:
            try:
                data, source = self._sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                if self._open:
                    time.sleep(0.01)  # Windows reports ICMP errors here
                continue
            parsed = parse_rtp(data)
            if parsed is None:
                continue
            # The sender's real address may differ from the announced one (NAT).
            # Lock on to the first source, preferring the announced host.
            if self._source is None or (source[0] == self.remote[0] != self._source[0]):
                self._source = source
            if source != self._source:
                continue
            self.last_packet = time.monotonic()
            pt, seq, ts, ssrc, payload = parsed
            audio = g711_decode(payload, pt) if pt in _TABLES else np.zeros(0, np.float32)
            for block in self.depacketizer.push(ssrc, seq, ts, audio):
                for fn in list(self._listeners):
                    fn(block, "")


def parse_rtp(data: bytes):
    """(payload type, sequence, timestamp, ssrc, payload) or None."""
    if len(data) < 12 or data[0] >> 6 != 2:
        return None
    first, second, seq, ts, ssrc = struct.unpack("!BBHII", data[:12])
    start = 12 + 4 * (first & 15)
    if first & 0x10:
        if len(data) < start + 4:
            return None
        start += 4 + 4 * struct.unpack("!H", data[start + 2:start + 4])[0]
    end = len(data) - (data[-1] if first & 0x20 else 0)
    if start > end or 72 <= second & 0x7F <= 76:  # malformed, or RTCP
        return None
    return second & 0x7F, seq, ts, ssrc, data[start:end]


class CallAudio:
    """Audio back end (see ttylib.audio_io) whose 'sound card' is a telephone call."""

    def __init__(self, rtp: RtpSession):
        self.rtp = rtp

    def refresh(self):
        pass

    def devices(self):
        return []

    def open_output(self, _label):
        if not self.rtp.open:
            raise AudioError("The call has ended.")
        return _CallOutput(self.rtp)

    def open_input(self, _label, callback):
        if not self.rtp.open:
            raise AudioError("The call has ended.")
        return _CallInput(self.rtp, callback)


class _CallOutput:
    rate = RATE

    def __init__(self, rtp):
        self._rtp = rtp

    def write(self, samples):
        return self._rtp.write(samples)

    def drain(self):
        self._rtp.drain()

    def abort(self):
        self._rtp.discard()

    def close(self):
        pass


class _CallInput:
    rate = RATE
    paced = False  # the other side may legitimately send nothing
    alive = True   # the end of a call is not a fault: nothing to reconnect

    def __init__(self, rtp, callback):
        self._rtp, self._callback = rtp, callback
        rtp.add_listener(callback)

    def close(self):
        self._rtp.remove_listener(self._callback)


# -- ECOTEL in the coupler: sound card <-> call ----------------------------------------------------


class Resampler:
    """Streaming band-limited sample-rate conversion (windowed sinc)."""

    def __init__(self, rate_in: float, rate_out: float, zeros: int = 8):
        self.step = rate_in / rate_out
        self._scale = min(1.0, rate_out / rate_in) * 0.92
        self._half = int(np.ceil(zeros / self._scale))
        self._buf = np.zeros(2 * self._half)
        self._pos = float(self._half)

    def push(self, x) -> np.ndarray:
        self._buf = np.concatenate([self._buf, x])
        t = np.arange(self._pos, len(self._buf) - self._half, self.step)
        if not len(t):
            return np.zeros(0, np.float32)
        base = t.astype(np.int64)
        idx = base[:, None] + np.arange(-self._half + 1, self._half + 1)
        d = t[:, None] - idx
        h = np.sinc(d * self._scale) * self._scale * (0.5 + 0.5 * np.cos(np.pi * d / (self._half + 1)))
        out = (self._buf[idx] * h).sum(axis=1)
        self._pos = t[-1] + self.step
        drop = max(0, min(int(self._pos) - self._half, len(self._buf)))
        self._buf, self._pos = self._buf[drop:], self._pos - drop
        return out.astype(np.float32)


class CouplerBridge:
    """Passes sound between the sound card and the call, unprocessed.

    While the other side is sending, the microphone is not passed on, so that
    the remote text telephone does not receive its own tones back."""

    GATE_LEVEL = 0.006   # about -44 dBFS
    HANG_SECONDS = 0.25

    def __init__(self, rtp, backend, input_label, output_label, on_warning):
        self._rtp, self._warn = rtp, on_warning
        self._gate_until = 0.0
        self._cv = threading.Condition()
        self._play = np.zeros(0, np.float32)
        self._open = True
        self._out = backend.open_output(output_label)
        try:
            self._in = backend.open_input(input_label, self._from_mic)
        except AudioError:
            self._out.close()
            raise
        self._up = Resampler(RATE, self._out.rate)
        self._down = Resampler(self._in.rate, RATE)
        rtp.add_listener(self._from_call)
        self._thread = threading.Thread(target=self._player, name="call-play", daemon=True)
        self._thread.start()

    def _from_mic(self, samples, _status):
        down = getattr(self, "_down", None)
        if down is None or not self._open:
            return
        audio = down.push(np.asarray(samples, np.float64))
        if time.monotonic() < self._gate_until:
            audio = np.zeros_like(audio)
        self._rtp.push(audio)

    def _from_call(self, samples, _status):
        if len(samples) and float(np.sqrt(np.mean(samples ** 2))) > self.GATE_LEVEL:
            self._gate_until = time.monotonic() + self.HANG_SECONDS
        with self._cv:
            # Bounded: a sound card slower than the network must not add delay for ever.
            self._play = np.concatenate([self._play, samples])[-RATE // 2:]
            self._cv.notify_all()

    def _player(self):
        starved = True
        try:
            while self._open:
                with self._cv:
                    ready = self._cv.wait_for(lambda: len(self._play) >= FRAME * 2 or not self._open, 0.1)
                    block, self._play = self._play, self._play[:0]
                if not self._open:
                    return
                if not ready:
                    starved = True
                if len(block):
                    if starved:  # head start that absorbs network jitter
                        block = np.concatenate([np.zeros(RATE // 8, np.float32), block])
                        starved = False
                    self._out.write(self._up.push(block))
        except AudioError as exc:
            self._warn(f"Call audio: {exc}")

    def close(self):
        self._open = False
        with self._cv:
            self._cv.notify_all()
        self._rtp.remove_listener(self._from_call)
        self._in.close()
        self._thread.join(2)
        self._out.abort()
        self._out.close()
