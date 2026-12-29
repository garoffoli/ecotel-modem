"""Continuous reception: audio callback -> queue -> decoder thread."""
from __future__ import annotations

import queue
import threading
import time

import numpy as np

from .audio_io import AudioError
from .modem_config import ModemConfig
from .rx_decoder import FskDecoder, RxStats
from .wav_io import WavRecorder


class RxEngine:
    """``on_event(kind, payload)`` is called from the worker thread with

    ``chars`` (list of RxChar), ``status``, ``warning`` and ``error`` (text).
    If the device disappears it is reopened automatically every few seconds.
    """

    RETRY_SECONDS = 3.0
    STALL_SECONDS = 2.0

    def __init__(self, backend, config: ModemConfig, device: str, on_event):
        self.backend, self.device = backend, device
        self._event = on_event
        self._config = config
        self._lock = threading.RLock()  # guards decoder and recorder
        self._blocks: queue.Queue = queue.Queue(maxsize=500)
        self._dropped = 0
        self._decoder: FskDecoder | None = None
        self._idle_stats = RxStats()
        self._stream = None
        self._recorder: WavRecorder | None = None
        self._muted = self._ignoring = False
        self._muted_until = 0.0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.last_char_time = 0.0
        self.rate = 0

    # -- control ----------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def connected(self) -> bool:
        return self.running and self._stream is not None

    def start(self) -> None:
        """Opens the device now, so that the caller sees any error."""
        if self.running:
            return
        self._stop.clear()
        self._open()
        self._thread = threading.Thread(target=self._run, name="fsk-rx", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(3)
        self._thread = None
        self._close_stream()
        self.stop_recording()

    def configure(self, config: ModemConfig) -> None:
        with self._lock:
            self._config = config
            if self.rate:
                self._decoder = FskDecoder(config, self.rate)

    def set_muted(self, muted: bool, holdoff: float = 0.0) -> None:
        """While muted, audio is measured and recorded but not decoded.

        Applies to the moment of capture: sound recorded while muted stays
        ignored even if it is still queued when muting ends."""
        if not muted:
            self._muted_until = time.monotonic() + holdoff
        self._muted = muted

    @property
    def muted(self) -> bool:
        return self._muted

    @property
    def stats(self) -> RxStats:
        return self._decoder.stats if self._decoder else self._idle_stats

    @property
    def queued_blocks(self) -> int:
        return self._blocks.qsize()

    def reset_counters(self) -> None:
        with self._lock:
            if self._decoder:
                self._decoder.reset_counters()

    # -- recording ----------------------------------------------------------------

    def start_recording(self, path) -> None:
        if not self.rate:
            raise AudioError("Start reception before recording.")
        with self._lock:
            self.stop_recording()
            self._recorder = WavRecorder(path, self.rate)

    def stop_recording(self) -> WavRecorder | None:
        with self._lock:
            rec, self._recorder = self._recorder, None
            if rec:
                rec.close()
            return rec

    @property
    def recording(self) -> WavRecorder | None:
        return self._recorder

    # -- internals ------------------------------------------------------------------

    def _open(self):
        while not self._blocks.empty():
            self._blocks.get_nowait()
        self._stream = self.backend.open_input(self.device, self._on_audio)
        with self._lock:
            if self._recorder and self._recorder.rate != self._stream.rate:
                self.stop_recording()
            self.rate = self._stream.rate
            self._decoder = FskDecoder(self._config, self.rate)

    def _close_stream(self):
        stream, self._stream = self._stream, None
        if stream:
            stream.close()

    def _on_audio(self, samples, status):
        """Audio thread: must never block."""
        try:
            ignore = self._muted or time.monotonic() < self._muted_until
            self._blocks.put_nowait((np.array(samples, dtype=np.float32), status, ignore))
        except queue.Full:
            self._dropped += 1

    def _emit(self, chars):
        if chars:
            self.last_char_time = time.monotonic()
            self._event("chars", chars)

    def _run(self):
        last_audio = time.monotonic()
        while not self._stop.is_set():
            try:
                block = self._blocks.get(timeout=0.25)
                last_audio = time.monotonic()
                self._process(*block)
            except queue.Empty:
                # Real inputs deliver silence too; no blocks at all means trouble.
                stalled = self._stream.paced and time.monotonic() - last_audio > self.STALL_SECONDS
                if self._stream.alive and not stalled:
                    continue
                self._reconnect()
                last_audio = time.monotonic()
            except Exception as exc:  # keep receiving whatever happens to one block
                self._event("error", f"Receiver error: {exc!r}")
        with self._lock:
            if self._decoder:
                self._emit(self._decoder.flush())

    def _process(self, samples, status, ignore):
        if status:
            self._event("warning", f"Audio input: {status}")
        if self._dropped:
            n, self._dropped = self._dropped, 0
            self._event("warning", f"Computer too busy: {n} audio blocks lost.")
        with self._lock:
            if self._recorder:
                self._recorder.write(samples)
            if ignore:
                if not self._ignoring:
                    self._emit(self._decoder.flush())  # finish what came before
                self._ignoring = True
                self._decoder.measure_level(samples)
                return
            self._ignoring = False
            self._emit(self._decoder.push(samples))

    def _reconnect(self):
        self._close_stream()
        self._event("error", "Audio input lost - trying to reconnect.")
        while not self._stop.wait(self.RETRY_SECONDS):
            try:
                self._open()
                self._event("status", "Audio input reconnected.")
                return
            except AudioError:
                continue
