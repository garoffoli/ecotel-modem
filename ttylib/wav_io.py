"""WAV reading, writing and live recording."""
from __future__ import annotations

import threading
import wave

import numpy as np


def _pcm16(samples) -> bytes:
    return (np.clip(np.asarray(samples), -1, 1) * 32767).astype("<i2").tobytes()


def save_wav(path, samples, rate: int) -> None:
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(int(rate))
        f.writeframes(_pcm16(samples))


def load_wav(path) -> tuple[np.ndarray, int]:
    """Mono float samples and sample rate.  PCM 8/16/24/32 bit; stereo is averaged."""
    with wave.open(str(path), "rb") as f:
        channels, width, rate = f.getnchannels(), f.getsampwidth(), f.getframerate()
        raw = f.readframes(f.getnframes())
    raw = raw[: len(raw) - len(raw) % (width * channels)]
    if width == 1:
        x = (np.frombuffer(raw, np.uint8).astype(np.float32) - 128) / 128
    elif width == 2:
        x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768
    elif width == 3:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        v = (b[:, 0] << 8 | b[:, 1] << 16 | b[:, 2] << 24) >> 8
        x = v.astype(np.float32) / 8388608
    elif width == 4:
        x = np.frombuffer(raw, "<i4").astype(np.float32) / 2147483648
    else:
        raise ValueError(f"Unsupported WAV sample width: {width} bytes.")
    return (x.reshape(-1, channels).mean(axis=1) if channels > 1 else x), rate


class WavRecorder:
    """Writes blocks to disk as they arrive.  Safe to stop from another thread."""

    def __init__(self, path, rate: int):
        self._lock = threading.Lock()
        self.path, self.rate, self.frames = str(path), int(rate), 0
        self._file = wave.open(self.path, "wb")
        self._file.setnchannels(1)
        self._file.setsampwidth(2)
        self._file.setframerate(self.rate)

    def write(self, samples) -> None:
        with self._lock:
            if self._file:
                self._file.writeframes(_pcm16(samples))
                self.frames += len(samples)

    def close(self) -> None:
        with self._lock:
            if self._file:
                self._file.close()
                self._file = None

    @property
    def seconds(self) -> float:
        return self.frames / self.rate
