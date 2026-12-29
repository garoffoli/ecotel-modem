"""Transmission queue: one worker thread, one audio stream, many jobs."""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from .audio_io import AudioError
from .modem_config import ModemConfig
from .tx_encoder import Modulator, check_encodable

QUEUED, ACTIVE, PAUSED, DONE, CANCELLED, FAILED = (
    "queued", "active", "paused", "done", "cancelled", "failed")


@dataclass
class TxJob:
    text: str
    label: str = ""
    page_chars: int = 0        # hold MARK after every N characters ...
    page_pause_ms: float = 0   # ... for this long
    state: str = QUEUED
    sent: int = 0
    error: str = ""
    finished: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def total(self) -> int:
        return len(self.text)

    def seconds_left(self, config: ModemConfig) -> float:
        left = self.total - self.sent
        pages = left // self.page_chars if self.page_chars else 0
        return left / config.chars_per_second + pages * self.page_pause_ms / 1000


class TxEngine:
    """``on_event(kind, payload)`` is called from the worker thread with

    ``begin``/``end`` (carrier on / audio fully played), ``job`` (state or
    progress change), ``warning`` and ``error`` (text).
    """

    def __init__(self, backend, config: ModemConfig, device: str, on_event, channel_busy=None):
        self.backend, self.config, self.device = backend, config, device
        self._event = on_event
        self._busy = channel_busy or (lambda: False)
        self.max_wait_busy = 15.0
        self._cv = threading.Condition()
        self._queue: deque[TxJob] = deque()
        self._current: TxJob | None = None
        self._paused = False
        self._closing = False
        self.transmitting = False
        self._thread = threading.Thread(target=self._run, name="fsk-tx", daemon=True)
        self._thread.start()

    # -- any thread ---------------------------------------------------------

    def send(self, text: str, label: str = "", **kw) -> TxJob:
        if not text:
            raise ValueError("Nothing to send.")
        check_encodable(text, self.config)
        job = TxJob(text, label, **kw)
        with self._cv:
            if self._closing:
                raise RuntimeError("Transmitter is closed.")
            self._queue.append(job)
            self._cv.notify_all()
        return job

    def cancel(self, job: TxJob | None = None) -> None:
        """Cancel one job, or everything when ``job`` is None."""
        with self._cv:
            jobs = [job] if job else [*self._queue, *([self._current] if self._current else [])]
            for j in jobs:
                if j.state in (QUEUED, ACTIVE, PAUSED):
                    j.state = CANCELLED
                    if j in self._queue:
                        self._queue.remove(j)
                        j.finished.set()
            if job is None:
                self._paused = False
            self._cv.notify_all()

    def pause(self) -> None:
        with self._cv:
            self._paused = True

    def resume(self) -> None:
        with self._cv:
            self._paused = False
            self._cv.notify_all()

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def pending_chars(self) -> int:
        with self._cv:
            cur = self._current
            return sum(j.total for j in self._queue) + (cur.total - cur.sent if cur else 0)

    def close(self) -> None:
        self.cancel()
        with self._cv:
            self._closing = True
            self._cv.notify_all()
        self._thread.join(3)

    # -- worker ---------------------------------------------------------------

    def _run(self):
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._closing or (self._queue and not self._paused))
                if self._closing:
                    return
            self._wait_clear()
            try:
                self._transmission()
            except Exception as exc:
                self._fail(exc)

    def _wait_clear(self):
        """Half duplex: let the other side finish typing before talking."""
        limit = time.monotonic() + self.max_wait_busy
        while self._busy() and time.monotonic() < limit:
            with self._cv:
                self._cv.wait(0.1)
                if self._closing or not self._queue:
                    return

    def _next(self) -> TxJob | None:
        with self._cv:
            self._current = None
            if self._queue and not self._paused and not self._closing:
                self._current = self._queue.popleft()
                self._current.state = ACTIVE
            return self._current

    def _transmission(self):
        """Carrier up, every queued job, carrier down."""
        job = self._next()
        if job is None:
            return
        config = self.config  # settings changed meanwhile apply to the next transmission
        self.transmitting = True
        self._event("begin", None)
        out = None
        try:
            out = self.backend.open_output(self.device)
            mod = Modulator(config, out.rate)
            self._write(out, mod.start())
            while job:
                clean = self._send_job(job, out, mod)
                if not clean:
                    return
                job = self._next()
            self._write(out, mod.stop())
            out.drain()
        finally:
            if out:
                out.close()
            self.transmitting = False
            self._event("end", None)

    def _write(self, out, samples):
        step = max(1, out.rate // 20)
        for i in range(0, len(samples), step):
            if out.write(samples[i:i + step]):
                self._event("warning", "Audio output underflow: a character may be damaged.")

    def _send_job(self, job, out, mod) -> bool:
        """True if the carrier is still up afterwards."""
        self._event("job", job)
        while job.sent < job.total:
            if job.state == CANCELLED:
                break
            if self._paused:
                with self._cv:  # keep the rest of the job for resume()
                    if job.state == ACTIVE:
                        job.state = PAUSED
                        self._queue.appendleft(job)
                    self._current = None
                self._write(out, mod.stop())
                out.drain()
                self._event("job", job)
                if job.state == CANCELLED:
                    job.finished.set()
                return False
            samples = mod.char(ord(job.text[job.sent]))
            if job.page_chars and (job.sent + 1) % job.page_chars == 0 and job.sent + 1 < job.total:
                samples = np.concatenate([samples, mod.idle(job.page_pause_ms)])
            self._write(out, samples)
            job.sent += 1
            self._event("job", job)
        if job.state == CANCELLED:
            out.abort()
            with self._cv:
                self._current = None
            job.finished.set()
            self._event("job", job)
            return False
        job.state = DONE
        job.finished.set()
        self._event("job", job)
        return True

    def _fail(self, exc):
        """A dead device fails the current job and drops the queue: never send half a conversation."""
        with self._cv:
            failed = [*([self._current] if self._current else []), *self._queue]
            self._queue.clear()
            self._current = None
        for j in failed:
            if j.state != CANCELLED:
                j.state, j.error = FAILED, str(exc)
            j.finished.set()
            self._event("job", j)
        self._event("error", str(exc) if isinstance(exc, AudioError) else f"Transmission failed: {exc!r}")
