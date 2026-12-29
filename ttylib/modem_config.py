"""One immutable description of the line, used by both transmitter and receiver."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace

from .serial_framing import Framing


@dataclass(frozen=True)
class ModemConfig:
    baud: float = 110
    mark_hz: float = 980.0
    space_hz: float = 1180.0
    framing: str = "7E2"
    amplitude: float = 0.25
    char_gap_ms: float = 0.0
    preamble_ms: float = 300.0
    postamble_ms: float = 300.0
    # Optional different tones for reception (0 = same as TX).  A full-duplex
    # V.21 device answers on 1650/1850 Hz while listening on 980/1180 Hz.
    rx_mark_hz: float = 0.0
    rx_space_hz: float = 0.0
    squelch_dbfs: float = -65.0
    # Fraction of in-band energy that must be explained by clean MARK/SPACE
    # tones for a frame to be believed.  See docs/MODEM.md.
    min_confidence: float = 0.62

    def __post_init__(self):
        self.validate()

    @property
    def frame(self) -> Framing:
        return Framing.parse(self.framing)

    @property
    def rx_tones(self) -> tuple[float, float]:
        return (self.rx_mark_hz or self.mark_hz, self.rx_space_hz or self.space_hz)

    @property
    def chars_per_second(self) -> float:
        return 1.0 / (self.frame.total_bits / self.baud + self.char_gap_ms / 1000.0)

    def validate(self):
        Framing.parse(self.framing)
        if not 45 <= self.baud <= 1200:
            raise ValueError("Baud rate must be between 45 and 1200.")
        for mark, space in ((self.mark_hz, self.space_hz), self.rx_tones):
            if not (300 <= mark <= 3400 and 300 <= space <= 3400):
                raise ValueError("MARK and SPACE must be between 300 and 3400 Hz.")
            if abs(mark - space) < 0.5 * self.baud:
                raise ValueError("MARK and SPACE are too close together for this baud rate.")
        if not 0.01 <= self.amplitude <= 0.95:
            raise ValueError("Amplitude must be between 0.01 and 0.95.")
        if not 0 <= self.char_gap_ms <= 2000:
            raise ValueError("Inter-character gap must be 0-2000 ms.")
        if not (0 <= self.preamble_ms <= 5000 and 0 <= self.postamble_ms <= 5000):
            raise ValueError("Preamble and postamble must be 0-5000 ms.")
        if not 0 < self.min_confidence < 1:
            raise ValueError("Minimum confidence must be between 0 and 1.")

    def with_(self, **changes) -> "ModemConfig":
        return replace(self, **changes)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ModemConfig":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in known})
