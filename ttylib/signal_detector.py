"""Streaming front end: audio -> decimated complex baseband -> tone correlators."""
from __future__ import annotations

import math

import numpy as np

SAMPLES_PER_BIT = 16


class ToneFrontEnd:
    """Shifts the MARK/SPACE pair to DC, low-pass filters and decimates.

    State is carried between calls, so splitting the audio at any point gives
    exactly the same output as processing it in one piece.
    """

    def __init__(self, mark_hz: float, space_hz: float, baud: float, rate: float):
        self.rate = float(rate)
        self.centre = (mark_hz + space_hz) / 2.0
        half = abs(mark_hz - space_hz) / 2.0
        cutoff = half + 1.2 * baud + 60.0
        if self.centre + half >= rate / 2:
            raise ValueError("Sample rate too low for these tones.")
        self.decim = max(1, int(rate // max(SAMPLES_PER_BIT * baud, 2.6 * cutoff)))
        self.out_rate = rate / self.decim
        # Stop band must begin before both the aliases created by decimation and
        # the mixing image, which sits at -2*centre.
        image = 2.0 * self.centre - half - 1.2 * baud
        transition = max(80.0, min(self.out_rate - 2.0 * cutoff, image - cutoff))
        taps = int(3.3 * rate / transition) | 1
        n = np.arange(taps) - (taps - 1) / 2
        fc = (cutoff + transition / 2) / rate
        fc = min(fc, 0.5 * self.out_rate / rate)
        h = 2 * fc * np.sinc(2 * fc * n) * np.hamming(taps)
        self._h = h / h.sum()
        self.bandwidth = 2 * fc * rate
        self._n = 0  # absolute index of the next input sample
        self._skip = 0
        self._hist = np.zeros(taps - 1, dtype=np.complex128)

    def push(self, x: np.ndarray) -> np.ndarray:
        n = self._n + np.arange(len(x), dtype=np.float64)
        self._n += len(x)
        z = x * np.exp(-2j * math.pi * np.mod(self.centre / self.rate * n, 1.0)) * 2.0
        buf = np.concatenate([self._hist, z])
        taps = len(self._h)
        self._hist = buf[len(buf) - (taps - 1):]
        avail = len(buf) - taps + 1
        if avail <= self._skip:
            self._skip -= max(avail, 0)
            return np.zeros(0, dtype=np.complex128)
        view = np.lib.stride_tricks.sliding_window_view(buf, taps)[self._skip:avail:self.decim]
        self._skip = self._skip + len(view) * self.decim - avail
        return view @ self._h


class CumulativeCorrelator:
    """Running integrals of the signal against each tone.

    The matched-filter output of ANY window [a, b) - fractional limits
    included - is a difference of two interpolated values, which makes
    searching over bit timing cheap.  The same is done for a frequency
    discriminator, whose sharp transitions locate the bit edges.
    """

    def __init__(self, mark_off: float, space_off: float, rate: float, bit: float):
        self._w = np.array([mark_off, space_off]) / rate
        self.base = 0  # absolute index of cum[..., 0]
        self._cum = np.zeros((4, 1), dtype=np.complex128)
        # Delay-and-multiply frequency discriminator: +power on MARK, -power on SPACE.
        half = abs(mark_off - space_off) / 2
        self.lag = max(1, int(min(0.127 * rate / half, bit / 5)))
        self._gain = 1.0 / np.sin(2 * math.pi * mark_off * self.lag / rate)
        self._tail = np.zeros(self.lag, dtype=np.complex128)

    @property
    def end(self) -> int:
        return self.base + self._cum.shape[1] - 1

    def push(self, z: np.ndarray) -> None:
        n = self.end + np.arange(len(z), dtype=np.float64)
        rot = np.exp(-2j * math.pi * np.mod(self._w[:, None] * n, 1.0))
        joined = np.concatenate([self._tail, z])
        self._tail = joined[len(joined) - self.lag:]
        freq = (joined[self.lag:] * np.conj(joined[:len(z)])).imag * self._gain
        rows = np.vstack([z * rot, np.abs(z) ** 2, freq])
        self._cum = np.hstack([self._cum, self._cum[:, -1:] + np.cumsum(rows, axis=1)])

    def trim(self, before: float) -> None:
        k = int(before) - self.base
        if k > 4096:
            # Re-zero the integrals so rounding error cannot grow over hours.
            self._cum = self._cum[:, k:] - self._cum[:, k:k + 1]
            self.base += k

    def _at(self, t: np.ndarray) -> np.ndarray:
        t = np.clip(np.asarray(t, dtype=np.float64) - self.base, 0, self._cum.shape[1] - 1)
        i = np.minimum(t.astype(np.int64), max(self._cum.shape[1] - 2, 0))
        f = t - i
        j = np.minimum(i + 1, self._cum.shape[1] - 1)
        return self._cum[:, i] * (1 - f) + self._cum[:, j] * f

    def window(self, a, b) -> np.ndarray:
        """Integrals over [a, b): row 0 MARK, row 1 SPACE (complex), row 2 energy."""
        return self._at(b) - self._at(a)

    def frequency(self, a, b) -> np.ndarray:
        """Discriminator integral over [a, b), compensated for its own delay."""
        d = self.lag / 2.0
        return (self._at(np.asarray(b) + d)[3] - self._at(np.asarray(a) + d)[3]).real
