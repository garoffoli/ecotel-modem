"""Audio back ends: PortAudio for real use, SimulatedAudio for tests.

A back end provides ``devices()``, ``open_output(name)`` and
``open_input(name, callback)``.  Output objects have ``write`` (blocking,
returns True on underflow), ``drain``, ``abort`` and ``close``; input objects
have ``rate``, ``alive`` and ``close``.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np

DEFAULT = "Default"


class AudioError(RuntimeError):
    pass


@dataclass(frozen=True)
class AudioDevice:
    index: int
    name: str
    hostapi: str
    inputs: int
    outputs: int

    @property
    def label(self) -> str:
        # The same sound card is listed once per Windows audio API, so the
        # API is part of the identity.
        return f"{self.name} [{self.hostapi}]"


class PortAudioBackend:
    BLOCK_SECONDS = 0.04

    def __init__(self):
        try:
            import sounddevice
        except (ImportError, OSError) as exc:  # OSError: PortAudio DLL missing
            raise AudioError(f"Audio support is not installed ({exc}). "
                             "Run: py -m pip install -r requirements.txt") from exc
        self._sd = sounddevice

    def refresh(self) -> None:
        """Rescan hardware.  Only valid while no stream is open."""
        try:
            self._sd._terminate()
            self._sd._initialize()
        except Exception as exc:
            raise AudioError(f"Cannot rescan audio devices: {exc}") from exc

    def devices(self) -> list[AudioDevice]:
        try:
            apis = self._sd.query_hostapis()
            return [AudioDevice(i, d["name"], apis[d["hostapi"]]["name"],
                                d["max_input_channels"], d["max_output_channels"])
                    for i, d in enumerate(self._sd.query_devices())]
        except Exception as exc:
            raise AudioError(f"Cannot list audio devices: {exc}") from exc

    def _resolve(self, label: str, kind: str):
        if label in ("", DEFAULT):
            index = None
        else:
            index = next((d.index for d in self.devices()
                          if d.label == label and getattr(d, kind + "s")), None)
            if index is None:
                raise AudioError(f"Audio {kind} device not found: {label}")
        try:
            info = self._sd.query_devices(index, kind)
        except Exception as exc:
            raise AudioError(f"No usable audio {kind} device: {exc}") from exc
        return index, info

    def _open(self, factory, info, channels_key, **kw):
        """Try the device's own rate first: WASAPI refuses anything else."""
        rates = dict.fromkeys([int(info["default_samplerate"]), 48000, 44100])
        error = None
        for rate in rates:
            for channels in dict.fromkeys([1, min(2, info[channels_key])]):
                try:
                    stream = factory(samplerate=rate, channels=channels, dtype="float32",
                                     blocksize=int(rate * self.BLOCK_SECONDS), **kw)
                    stream.start()
                    return stream, rate, channels
                except Exception as exc:
                    error = exc
        raise AudioError(f"Cannot open {info['name']}: {error}")

    def open_output(self, label: str):
        index, info = self._resolve(label, "output")
        return _PaOutput(*self._open(self._sd.OutputStream, info, "max_output_channels",
                                     device=index, latency="high"))

    def open_input(self, label: str, callback):
        index, info = self._resolve(label, "input")

        def on_audio(data, _frames, _time, status):
            callback(data.mean(axis=1), str(status) if status else "")

        return _PaInput(*self._open(self._sd.InputStream, info, "max_input_channels",
                                    device=index, latency="high", callback=on_audio)[:2])


class _PaOutput:
    def __init__(self, stream, rate, channels):
        self._s, self.rate, self._ch = stream, rate, channels

    def write(self, samples) -> bool:
        data = np.repeat(np.asarray(samples, np.float32)[:, None], self._ch, axis=1)
        try:
            return bool(self._s.write(data))
        except Exception as exc:
            raise AudioError(f"Playback failed: {exc}") from exc

    def drain(self):
        try:
            self._s.stop()  # returns when everything written has been played
        except Exception as exc:
            raise AudioError(f"Playback failed: {exc}") from exc

    def abort(self):
        try:
            self._s.abort()
        except Exception:
            pass  # the device is gone; there is nothing left to silence

    def close(self):
        try:
            self._s.close()
        except Exception:
            pass


class _PaInput:
    paced = True  # delivers blocks continuously, even in silence

    def __init__(self, stream, rate):
        self._s, self.rate = stream, rate

    @property
    def alive(self) -> bool:
        try:
            return bool(self._s.active)
        except Exception:
            return False

    def close(self):
        try:
            self._s.abort()
            self._s.close()
        except Exception:
            pass


class SimulatedAudio:
    """An 'acoustic path' in memory: whatever is played reaches every open input."""

    def __init__(self, rate=16000, noise=0.0, realtime=False, seed=0):
        self.rate, self.noise, self.realtime = rate, noise, realtime
        self.inputs: list[_SimInput] = []
        self.fail_after = None  # raise AudioError after this many writes
        self.played: list[np.ndarray] = []
        self._rng = np.random.default_rng(seed)

    def refresh(self):
        pass

    def devices(self):
        return [AudioDevice(0, "Simulated line", "Test", 1, 1)]

    def feed(self, samples):
        x = np.asarray(samples, np.float32)
        if self.noise:
            x = x + self._rng.normal(0, self.noise, len(x)).astype(np.float32)
        for i in list(self.inputs):
            i.callback(x, "")

    def open_output(self, _label):
        return _SimOutput(self)

    def open_input(self, _label, callback):
        i = _SimInput(self, callback)
        self.inputs.append(i)
        return i


class _SimInput:
    paced = False

    def __init__(self, bus, callback):
        self.bus, self.callback, self.rate, self.alive = bus, callback, bus.rate, True

    def close(self):
        self.alive = False
        if self in self.bus.inputs:
            self.bus.inputs.remove(self)


class _SimOutput:
    def __init__(self, bus):
        self.bus, self.rate, self.aborted = bus, bus.rate, False

    def write(self, samples):
        if self.bus.fail_after is not None:
            self.bus.fail_after -= 1
            if self.bus.fail_after < 0:
                raise AudioError("Playback failed: simulated device removal")
        if self.aborted:
            raise AudioError("Playback failed: stream aborted")
        self.bus.played.append(np.array(samples))
        self.bus.feed(samples)
        if self.bus.realtime:
            time.sleep(len(samples) / self.rate)
        return False

    def drain(self):
        pass

    def abort(self):
        self.aborted = True

    def close(self):
        pass
