"""Connects telephone calls to the modem, or to an ECOTEL in the coupler."""
from __future__ import annotations

import time

from ttylib.audio_io import AudioError

from .sip.client import CONNECTED, IDLE, INCOMING, SipClient
from .sip.message import SipError
from .sip.rtp import CallAudio, CouplerBridge

MODEM = "modem"      # a text telephone at the other end talks to this program
COUPLER = "coupler"  # the ECOTEL in the coupler talks to the other end


class Phone:
    """All methods belong to the GUI thread."""

    ANSWER_AFTER = 2.0  # let it ring briefly before answering automatically

    def __init__(self, link, sound_card, post, report):
        self.client = SipClient(lambda kind, payload: post("sip-" + kind, payload))
        self.link, self.sound_card, self._report = link, sound_card, report
        self.route = MODEM
        self.auto_answer = False
        self.status = "Telephone off"
        self.registration = "Off"
        self._bridge: CouplerBridge | None = None
        self._modem_on_call = False
        self._rx_was_running = False
        self._ring_since: float | None = None

    @property
    def call(self):
        return self.client.call

    def handle(self, kind, payload) -> None:
        if kind == "sip-registration":
            self.registration = payload[1]
        elif kind == "sip-call":
            state, call, text = payload
            self.status = text
            self._ring_since = time.monotonic() if state == INCOMING else None
            if state == CONNECTED and self.client.call is call:
                self._attach(call)
            elif state == IDLE:
                self._detach()

    def tick(self) -> None:
        if self.auto_answer and self._ring_since and time.monotonic() - self._ring_since > self.ANSWER_AFTER:
            self._ring_since = None
            try:
                self.client.answer()
            except SipError as exc:
                self._report(str(exc))

    def set_route(self, route: str) -> None:
        if route == self.route:
            return
        self.route = route
        call = self.client.call
        if call and call.state == CONNECTED:
            self._detach()
            self._attach(call)

    def _attach(self, call) -> None:
        if self._modem_on_call or self._bridge:
            return
        try:
            if self.route == COUPLER:
                rx, tx = self.link.rx.device, self.link.tx.device
                self._bridge = CouplerBridge(call.rtp, self.sound_card, rx, tx, self._report)
            else:
                self._rx_was_running = self.link.rx.running
                self._modem_on_call = True
                self.link.use_backend(CallAudio(call.rtp))
                self.link.rx.start()
        except AudioError as exc:
            self._report(f"The call has no sound: {exc}")

    def _detach(self) -> None:
        if self._bridge:
            self._bridge.close()
            self._bridge = None
        if self._modem_on_call:
            self._modem_on_call = False
            self.link.rx.stop()
            self.link.use_backend(self.sound_card)
            if self._rx_was_running:
                try:
                    self.link.rx.start()
                except AudioError as exc:
                    self._report(str(exc))

    def close(self) -> None:
        self.client.stop()
        self._detach()
