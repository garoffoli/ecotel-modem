"""Offline analysis of recordings: try the plausible line settings and rank them."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .modem_config import ModemConfig
from .rx_decoder import RxStats, decode_all, to_text
from .tx_encoder import encode_message

TONE_PAIRS = ((980.0, 1180.0), (1650.0, 1850.0), (1270.0, 1070.0), (2225.0, 2025.0))
PAIR_NAMES = {980.0: "V.21 originate", 1650.0: "V.21 answer", 1270.0: "Bell 103 originate",
              2225.0: "Bell 103 answer", 1180.0: "V.21 originate, inverted"}


@dataclass
class Candidate:
    config: ModemConfig
    stats: RxStats
    text: str
    score: float

    def describe(self) -> str:
        m, s = self.config.rx_tones
        return (f"{self.config.baud:g} baud {self.config.framing} {m:.0f}/{s:.0f} Hz "
                f"({PAIR_NAMES.get(m, 'custom')})")


def analyse(samples, rate, base: ModemConfig, progress=None) -> list[Candidate]:
    """Best first.  7E2 and 7E1 are indistinguishable to a receiver, so 7E1
    stands for both; the same is true of 7N2 and 7N1."""
    pairs = [base.rx_tones, *(p for p in TONE_PAIRS if p != base.rx_tones), (1180.0, 980.0)]
    combos = [(p, b, f) for p in dict.fromkeys(pairs) for b in (110, 300) for f in ("7E1", "7N1", "8N1")]
    out = []
    for i, ((mark, space), baud, framing) in enumerate(combos):
        if progress:
            progress(i, len(combos))
        if max(mark, space) >= rate / 2:
            continue
        cfg = base.with_(baud=baud, framing=framing, rx_mark_hz=mark, rx_space_hz=space)
        chars, st = decode_all(samples, rate, cfg)
        if not chars:
            continue
        text = to_text(chars, "?")
        printable = sum(c.parity_ok and (32 <= c.code < 127 or c.code in (7, 8, 10, 12, 13)) for c in chars)
        bad = len(chars) - printable + st.framing_errors
        # Parity that keeps matching is evidence for parity; otherwise ties go
        # to the framing with fewer assumptions.
        score = (printable - 2 * bad) * (st.confidence or 0) * (1.05 if framing == "7E1" else 1.0)
        out.append(Candidate(cfg, st, text, score))
    return sorted(out, key=lambda c: -c.score)


def self_test(config: ModemConfig, noise_db: float = 15.0, rate: int = 44100):
    """Software loopback: modulate, add noise, demodulate.  Proves nothing about hardware."""
    text = "THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG 0123456789 GA"
    s = encode_message(text, config.with_(preamble_ms=300), rate)
    s = np.concatenate([np.zeros(rate // 2), s, np.zeros(rate // 2)])
    sigma = config.amplitude / np.sqrt(2) / 10 ** (noise_db / 20)
    s = s + np.random.default_rng(0).normal(0, sigma, len(s))
    m, sp = config.mark_hz, config.space_hz
    chars, stats = decode_all(s, rate, config.with_(rx_mark_hz=m, rx_space_hz=sp))
    got = to_text(chars, "?")
    return got == text, text, got, stats
