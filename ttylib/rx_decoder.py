"""Continuous FSK receiver.

Every audio sample is processed exactly once and every decision is tied to an
absolute sample position, so characters cannot be duplicated by overlapping
windows nor lost when a character straddles two audio blocks.

For each candidate start bit the decoder evaluates a small grid of start
instants and bit lengths, correlating every bit of the hypothetical character
against both tones over the *whole* bit, and keeps the best-fitting
hypothesis.  This recovers bit timing afresh for every character.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .modem_config import ModemConfig
from .signal_detector import CumulativeCorrelator, ToneFrontEnd

_EPS = 1e-20
EDGE_WEIGHT = 3.0   # both weights chosen by measurement, see docs/MODEM.md
CLOCK_PRIOR = 40.0


@dataclass(frozen=True)
class RxChar:
    code: int
    parity_ok: bool
    confidence: float  # 0..1, share of in-band energy explained by the tones
    time: float        # seconds since the decoder was created (start bit)

    @property
    def char(self) -> str:
        return chr(self.code)


@dataclass
class RxStats:
    valid_frames: int = 0
    parity_errors: int = 0
    framing_errors: int = 0
    noise_rejected: int = 0
    carrier: bool = False
    rms_dbfs: float = -120.0
    peak_dbfs: float = -120.0
    snr_db: float | None = None
    confidence: float | None = None
    mark_hz: float | None = None
    space_hz: float | None = None
    baud: float | None = None
    buffered_ms: float = 0.0

    @property
    def invalid_frames(self) -> int:
        return self.parity_errors + self.framing_errors

    @property
    def valid_percent(self) -> float | None:
        total = self.valid_frames + self.invalid_frames
        return 100.0 * self.valid_frames / total if total else None


def _db(value: float) -> float:
    return 20.0 * math.log10(max(value, 1e-6))


class FskDecoder:
    STRETCH = np.array([-0.036, -0.024, -0.012, 0.0, 0.012, 0.024, 0.036])

    def __init__(self, config: ModemConfig, rate: float):
        self.config = config
        self.rate = float(rate)
        self.frame = config.frame
        self.stats = RxStats()
        self._mark, self._space = config.rx_tones
        self._time0 = 0.0
        self._clock = 1.0         # tracked bit length of the sender, relative
        self._start_dsp()

    def _start_dsp(self):
        self._fe = ToneFrontEnd(self._mark, self._space, self.config.baud, self.rate)
        fs = self._fe.out_rate
        self._cor = CumulativeCorrelator(self._mark - self._fe.centre, self._space - self._fe.centre, fs, fs / self.config.baud)
        self._T = fs / self.config.baud
        self._pos = 0.0           # next instant to examine
        self._need_mark = False   # after a bad frame: wait for MARK first
        f = self.frame
        # Hypothesis grid, in bit units relative to a coarse start candidate.
        t0 = np.arange(-0.2, 1.15, 1 / 16)
        self._grid_t0, self._grid_st = (g.ravel() for g in np.meshgrid(t0, 1 + self.STRETCH))
        k = np.arange(f.total_bits)
        self._edge_a = self._grid_t0[:, None] + k[None, :] * self._grid_st[:, None]
        self._edge_b = self._edge_a + self._grid_st[:, None]
        self._reach = float(self._edge_b.max()) + 0.05
        self._stop1 = 1 + f.data_bits + f.parity_bits

    # -- public -----------------------------------------------------------

    def push(self, samples: np.ndarray) -> list[RxChar]:
        """Feed any amount of mono float audio; returns the characters completed by it."""
        x = np.asarray(samples, dtype=np.float64).reshape(-1)
        if not len(x):
            return []
        x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
        self.measure_level(x)
        self._cor.push(self._fe.push(x))
        return self._search()

    def flush(self) -> list[RxChar]:
        """End of audio: complete a character that is still in the filters, then restart."""
        pad = int(self.rate * (self.frame.total_bits + 3) / self.config.baud) + len(self._fe._h)
        self._cor.push(self._fe.push(np.zeros(pad)))
        out = self._search()
        self.reset()
        return out

    def reset(self) -> None:
        """Forget buffered audio but keep the counters."""
        self._time0 += self._fe._n / self.rate
        self._start_dsp()
        self.stats.carrier = False
        self.stats.buffered_ms = 0.0

    def reset_counters(self) -> None:
        self.stats = RxStats(carrier=self.stats.carrier)

    # -- internals --------------------------------------------------------

    def measure_level(self, x):
        """Update the level meters only (used on its own while muted)."""
        x = np.asarray(x, dtype=np.float64)
        s = self.stats
        s.rms_dbfs = _db(float(np.sqrt(np.mean(x * x))))
        s.peak_dbfs = _db(float(np.max(np.abs(x))))

    def _mag(self, a, b):
        """(mark, space, energy, length) with tone magnitudes."""
        w = self._cor.window(a, b)
        return np.abs(w[0]), np.abs(w[1]), w[2].real, np.asarray(b) - np.asarray(a)

    def _update_carrier(self):
        end, T = self._cor.end, self._T
        if end - self._cor.base < 3 * T:
            return
        a = end - T * np.array([3.0, 2.5, 2.0, 1.5, 1.0])
        m, s, e, n = self._mag(a, a + T)
        coh = float(np.mean(np.maximum(m, s) ** 2 / (n * e + _EPS)))
        level = _db(math.sqrt(max(float(np.mean(e / n)), 0.0) / 2))
        self.stats.carrier = coh > 0.65 and level > self.config.squelch_dbfs

    def _search(self) -> list[RxChar]:
        out = []
        T = self._T
        cor = self._cor
        while True:
            last = cor.end - T
            if self._pos > last:
                break
            grid = np.arange(self._pos, last + 1e-9, max(1.0, T / 16))
            m, s, e, n = self._mag(grid, grid + T)
            if self._need_mark:
                hit = np.flatnonzero(m > s)
                if not len(hit):
                    self._pos = grid[-1] + max(1.0, T / 16)
                    break
                self._need_mark = False
                self._pos = grid[hit[0]]
                continue
            hit = np.flatnonzero((s > m) & (s * s > 0.35 * n * e) & (e > _EPS))
            if not len(hit):
                self._pos = grid[-1] + max(1.0, T / 16)
                break
            cand = float(grid[hit[0]])
            if cand + self._reach * T > cor.end:
                self._pos = cand  # wait for the rest of the character
                break
            char = self._try_frame(cand)
            if char:
                out.append(char)
        self._update_carrier()
        cor.trim(self._pos - 2 * T)
        self.stats.buffered_ms = 1000.0 * max(0.0, cor.end - self._pos) / self._fe.out_rate
        return out

    def _try_frame(self, cand: float) -> RxChar | None:
        T, f = self._T, self.frame
        a, b = cand + self._edge_a * T, cand + self._edge_b * T
        m, s, e, n = self._mag(a, b)
        q = self._stop1
        # Tone coherence says how well each hypothesis explains the signal, but
        # it is nearly flat around the true timing when the tones are closer
        # than the baud rate (300 baud).  The discriminator pins the edges.
        coherence = np.maximum(m, s).sum(axis=1)
        d = self._cor.frequency(a, b)
        edges = -d[:, 0] + np.abs(d[:, 1:q]).sum(axis=1) + d[:, q]
        if f.stop_bits == 2:
            edges += np.abs(d[:, q + 1])
        edges += self._cor.frequency(a[:, 0] - T / 2, a[:, 0])
        power = float(e.sum() / n.sum()) + _EPS
        score = coherence / math.sqrt(power) + EDGE_WEIGHT * edges / power
        score = score / self._grid_st - CLOCK_PRIOR * T * np.abs(self._grid_st - self._clock)
        i = int(np.argmax(score))
        m, s, e, n = m[i], s[i], e[i], n[i]
        bit = T * self._grid_st[i]
        t0 = a[i, 0]

        coh = float(np.mean(np.maximum(m, s) ** 2 / (n * e + _EPS)))
        level = _db(math.sqrt(max(float(e.sum() / n.sum()), 0.0) / 2))
        bits = (m > s).astype(int)
        st = self.stats

        # The start bit must be a genuine SPACE tone of the same transmission.
        # Without this, the last bit-time of room noise before the carrier
        # comes up passes for a start bit and produces a garbage character.
        amp = np.maximum(m, s) / n
        start_ok = (bits[0] == 0 and s[0] ** 2 > 0.35 * n[0] * e[0]
                    and amp[0] > 0.25 * float(np.median(amp[1:])))

        if coh < self.config.min_confidence or level < self.config.squelch_dbfs or not start_ok:
            # Not something a modem sent: neither a character nor an "error".
            st.noise_rejected += 1
            self._pos = cand + T / 2
            return None
        if bits[self._stop1] != 1:
            st.framing_errors += 1
            self._pos = t0 + bit
            self._need_mark = True
            return None

        code, parity_ok = f.decode(bits[1:self._stop1])
        # Resume inside the last stop bit that really was MARK, so a sender
        # that runs fast, or sends one stop bit instead of two, is followed.
        stops = 2 if f.stop_bits == 2 and bits[-1] == 1 else 1
        self._pos = max(t0 + (self._stop1 + stops - 0.5) * bit, cand + T)
        if parity_ok:
            st.valid_frames += 1
        else:
            st.parity_errors += 1
        self._clock += 0.2 * (float(self._grid_st[i]) - self._clock)
        self._measure(t0, bit, bits, coh)
        when = self._time0 + max(0.0, t0 / self._fe.out_rate - (len(self._fe._h) - 1) / 2 / self.rate)
        return RxChar(code, parity_ok, coh, when)

    def _measure(self, t0, bit, bits, coh):
        """Slowly averaged tone frequency, speed and SNR read-outs."""
        st, k = self.stats, np.arange(len(bits))
        lo, mid, hi = t0 + (k + 0.15) * bit, t0 + (k + 0.5) * bit, t0 + (k + 0.85) * bit
        first, second = self._cor.window(lo, mid), self._cor.window(mid, hi)

        def smooth(old, new):
            return new if old is None else old + 0.1 * (new - old)

        for row, value, nominal, name in ((0, 1, self._mark, "mark_hz"), (1, 0, self._space, "space_hz")):
            sel = bits == value
            if sel.any():
                turn = np.sum(second[row][sel] * np.conj(first[row][sel]))
                off = np.angle(turn) / (2 * math.pi) * self._fe.out_rate / (0.35 * bit)
                setattr(st, name, smooth(getattr(st, name), nominal + off))
        w = self._cor.window(lo, hi)
        tone = np.abs(np.where(bits == 1, w[0], w[1])) ** 2 / (0.7 * bit)
        noise = max(float((w[2].real - tone).sum()), 1e-6 * float(tone.sum()) + _EPS)
        st.snr_db = smooth(st.snr_db, 10 * math.log10(max(float(tone.sum()) / noise, 1e-3)))
        st.confidence = smooth(st.confidence, coh)
        st.baud = smooth(st.baud, self._fe.out_rate / bit)


def decode_all(samples, rate, config: ModemConfig, block: int = 4096):
    """Decode a complete recording; returns (characters, stats)."""
    dec = FskDecoder(config, rate)
    out: list[RxChar] = []
    for i in range(0, len(samples), block):
        out += dec.push(samples[i:i + block])
    out += dec.flush()
    return out, dec.stats


def to_text(chars, bad: str = "") -> str:
    """Text of received characters; parity failures become ``bad``."""
    return "".join(c.char if c.parity_ok else bad for c in chars)
