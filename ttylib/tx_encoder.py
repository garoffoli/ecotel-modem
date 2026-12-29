"""Phase-continuous FSK modulator with drift-free bit timing."""
from __future__ import annotations

import math

import numpy as np

from .modem_config import ModemConfig

RAMP_MS = 4.0  # carrier on/off fade; avoids clicks, never applied inside data


class Modulator:
    """Generates audio incrementally.

    Bit boundaries are tracked in exact (float) time and rounded to a sample
    only when emitted, so rounding never accumulates: at any point the error
    is at most half a sample.
    """

    def __init__(self, config: ModemConfig, rate: int):
        self.config = config
        self.rate = int(rate)
        self.frame = config.frame
        self._phase = 0.0
        self._exact = 0.0
        self._emitted = 0

    def _tone(self, hz: float, seconds: float) -> np.ndarray:
        self._exact += seconds * self.rate
        count = int(round(self._exact)) - self._emitted
        self._emitted += count
        step = 2.0 * math.pi * hz / self.rate
        out = self.config.amplitude * np.sin(self._phase + step * np.arange(count))
        self._phase = (self._phase + step * count) % (2.0 * math.pi)
        return out.astype(np.float32)

    def idle(self, ms: float) -> np.ndarray:
        return self._tone(self.config.mark_hz, ms / 1000.0)

    def start(self) -> np.ndarray:
        """Preamble: MARK carrier with a faded-in start."""
        out = self.idle(max(self.config.preamble_ms, RAMP_MS))
        n = min(len(out), int(self.rate * RAMP_MS / 1000))
        out[:n] *= np.linspace(0, 1, n, dtype=np.float32)
        return out

    def stop(self) -> np.ndarray:
        """Postamble: MARK carrier with a faded-out end."""
        out = self.idle(max(self.config.postamble_ms, RAMP_MS))
        n = min(len(out), int(self.rate * RAMP_MS / 1000))
        if n:
            out[-n:] *= np.linspace(1, 0, n, dtype=np.float32)
        return out

    def char(self, code: int) -> np.ndarray:
        cfg = self.config
        bit = 1.0 / cfg.baud
        parts = [self._tone(cfg.mark_hz if b else cfg.space_hz, bit) for b in self.frame.encode(code)]
        if cfg.char_gap_ms:
            parts.append(self.idle(cfg.char_gap_ms))
        return np.concatenate(parts)


def check_encodable(text: str, config: ModemConfig) -> None:
    limit = 1 << config.frame.data_bits
    bad = sorted({c for c in text if ord(c) >= limit})
    if bad:
        raise ValueError(f"Not representable in {config.framing}: {' '.join(map(repr, bad[:8]))}")


def encode_message(text: str, config: ModemConfig, rate: int = 44100) -> np.ndarray:
    """Whole message as one array (offline use, tests, WAV export)."""
    check_encodable(text, config)
    mod = Modulator(config, rate)
    return np.concatenate([mod.start(), *(mod.char(ord(c)) for c in text), mod.stop()])
