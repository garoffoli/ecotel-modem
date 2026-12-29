"""Half-duplex link: one transmitter and one receiver sharing a handset."""
from __future__ import annotations

import time

from .audio_io import DEFAULT, AudioError
from .modem_config import ModemConfig
from .rx_engine import RxEngine
from .tx_engine import TxEngine


class ModemLink:
    """Events from both engines arrive through ``on_event(kind, payload)``.

    tx-begin, tx-end, tx-job, rx-chars, status, warning, error.  They come
    from worker threads; a GUI must pass them through a queue.
    """

    def __init__(self, backend, config: ModemConfig, on_event,
                 input_device=DEFAULT, output_device=DEFAULT):
        self.backend = backend
        self._event = on_event
        self.mute_rx_during_tx = True
        self.echo_holdoff = 0.3        # seconds ignored after our own carrier drops
        self.wait_for_quiet = 1.0      # do not start talking within this time of an RX character
        self.rx = RxEngine(backend, config, input_device, self._from_rx)
        self.tx = TxEngine(backend, config, output_device, self._from_tx, self._receiving)
        self._config = config

    @property
    def config(self) -> ModemConfig:
        return self._config

    def configure(self, config: ModemConfig) -> None:
        self._config = config
        self.tx.config = config
        self.rx.configure(config)

    def set_devices(self, input_device: str, output_device: str) -> None:
        self.tx.device = output_device
        if input_device != self.rx.device:
            was_running = self.rx.running
            self.rx.stop()
            self.rx.device = input_device
            if was_running:
                self.rx.start()

    def use_backend(self, backend) -> None:
        """Move modem and receiver to another audio path (sound card or call)."""
        was_running = self.rx.running
        self.tx.cancel()
        self.rx.stop()
        self.backend = self.rx.backend = self.tx.backend = backend
        if was_running:
            self.rx.start()

    def close(self) -> None:
        self.tx.close()
        self.rx.stop()

    def _receiving(self) -> bool:
        return self.rx.running and time.monotonic() - self.rx.last_char_time < self.wait_for_quiet

    def _from_rx(self, kind, payload):
        self._event("rx-chars" if kind == "chars" else kind, payload)

    def _from_tx(self, kind, payload):
        if kind == "begin":
            if self.mute_rx_during_tx:
                self.rx.set_muted(True)
        elif kind == "end" and self.rx.muted:
            self.rx.set_muted(False, self.echo_holdoff)
        self._event("tx-" + kind if kind in ("begin", "end", "job") else kind, payload)


def make_backend():
    """PortAudio, or a stand-in that explains the problem when it is used."""
    from .audio_io import PortAudioBackend
    try:
        return PortAudioBackend(), ""
    except AudioError as exc:
        return _NoAudio(str(exc)), str(exc)


class _NoAudio:
    def __init__(self, reason):
        self._reason = reason

    def refresh(self):
        pass

    def devices(self):
        return []

    def open_output(self, *_):
        raise AudioError(self._reason)

    open_input = open_output
