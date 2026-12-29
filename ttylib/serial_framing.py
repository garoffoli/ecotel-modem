"""Asynchronous character framing.  The ONLY definition of a frame, for TX and RX."""
from __future__ import annotations

from dataclasses import dataclass

COMMON_FRAMINGS = ("7E2", "7E1", "7N1", "7N2", "7O1", "7O2", "8N1", "8N2", "8E1", "8O1")


@dataclass(frozen=True)
class Framing:
    data_bits: int = 7
    parity: str = "E"
    stop_bits: int = 2

    def __post_init__(self):
        if self.data_bits not in (7, 8):
            raise ValueError("Data bits must be 7 or 8.")
        if self.parity not in ("N", "E", "O"):
            raise ValueError("Parity must be N, E or O.")
        if self.stop_bits not in (1, 2):
            raise ValueError("Stop bits must be 1 or 2.")

    @classmethod
    def parse(cls, text: str) -> "Framing":
        text = text.strip().upper()
        if len(text) != 3 or not (text[0].isdigit() and text[2].isdigit()):
            raise ValueError(f"Invalid framing {text!r}; expected something like 7E2.")
        return cls(int(text[0]), text[1], int(text[2]))

    def __str__(self):
        return f"{self.data_bits}{self.parity}{self.stop_bits}"

    @property
    def parity_bits(self) -> int:
        return 0 if self.parity == "N" else 1

    @property
    def total_bits(self) -> int:
        return 1 + self.data_bits + self.parity_bits + self.stop_bits

    def parity_of(self, code: int) -> int:
        ones = bin(code).count("1") & 1
        return ones if self.parity == "E" else 1 - ones

    def encode(self, code: int) -> list[int]:
        """Line bits (1 = MARK, 0 = SPACE): start, data LSB first, parity, stop."""
        if not 0 <= code < (1 << self.data_bits):
            raise ValueError(f"Character code {code} does not fit in {self.data_bits} bits.")
        bits = [0] + [(code >> i) & 1 for i in range(self.data_bits)]
        if self.parity != "N":
            bits.append(self.parity_of(code))
        return bits + [1] * self.stop_bits

    def decode(self, bits) -> tuple[int, bool]:
        """(code, parity_ok) from the bits that follow the start bit."""
        code = sum(int(b) << i for i, b in enumerate(bits[: self.data_bits]))
        ok = self.parity == "N" or int(bits[self.data_bits]) == self.parity_of(code)
        return code, ok
