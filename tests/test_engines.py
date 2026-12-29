import threading
import time

import numpy as np
import pytest
from signals import PANGRAM, line, padded

from ttylib.analysis import analyse, self_test
from ttylib.audio_io import AudioError, SimulatedAudio
from ttylib.link import ModemLink
from ttylib.modem_config import ModemConfig
from ttylib.rx_decoder import decode_all, to_text
from ttylib.settings import Settings
from ttylib.wav_io import load_wav, save_wav


class Log:
    def __init__(self):
        self.events, self.cv = [], threading.Condition()

    def __call__(self, kind, payload):
        with self.cv:
            self.events.append((kind, payload))
            self.cv.notify_all()

    def of(self, kind):
        return [p for k, p in self.events if k == kind]

    @property
    def text(self):
        return "".join(to_text(c) for c in self.of("rx-chars"))

    def wait(self, test, timeout=10):
        with self.cv:
            return self.cv.wait_for(test, timeout)


@pytest.fixture
def rig():
    made = []

    def make(config=None, **kw):
        bus, log = SimulatedAudio(**kw), Log()
        link = ModemLink(bus, config or ModemConfig(baud=300), log)
        link.wait_for_quiet = 0
        made.append(link)
        return bus, link, log

    yield make
    for link in made:
        link.close()


def ended(log, n=1):
    return lambda: len(log.of("tx-end")) >= n


def test_transmit_is_heard_when_not_muted(rig):
    bus, link, log = rig(noise=0.01)
    link.mute_rx_during_tx = False
    link.rx.start()
    link.tx.send("HELLO FROM TX GA")
    assert log.wait(lambda: log.text == "HELLO FROM TX GA")


def test_own_transmission_is_ignored_then_reply_is_received(rig):
    bus, link, log = rig(noise=0.01)
    link.echo_holdoff = 0.05
    link.rx.start()
    link.tx.send("MY OWN VOICE")
    assert log.wait(ended(log))
    time.sleep(0.4)
    bus.feed(line("REPLY GA", link.config, bus.rate).astype("f4"))
    assert log.wait(lambda: log.text.endswith("GA"))
    assert log.text == "REPLY GA"


def test_queue_keeps_order_and_one_carrier(rig):
    bus, link, log = rig()
    jobs = [link.tx.send(t) for t in ("ONE ", "TWO ", "THREE")]
    assert all(j.finished.wait(10) for j in jobs) and log.wait(ended(log))
    assert [j.state for j in jobs] == ["done"] * 3
    played = np.concatenate(bus.played)
    assert to_text(decode_all(padded(played, bus.rate), bus.rate, link.config)[0]) == "ONE TWO THREE"


def test_cancel_stops_at_once(rig):
    bus, link, log = rig(realtime=True)
    job, queued = link.tx.send("X" * 2000), link.tx.send("NEVER")
    assert log.wait(lambda: job.sent > 3)
    t = time.monotonic()
    link.tx.cancel()
    assert job.finished.wait(1) and queued.finished.wait(1)
    assert time.monotonic() - t < 0.5
    assert (job.state, queued.state) == ("cancelled", "cancelled")
    assert log.wait(ended(log))
    link.tx.send("OK").finished.wait(5)  # still usable


def test_pause_and_resume_lose_nothing(rig):
    bus, link, log = rig(realtime=True)
    job = link.tx.send("0123456789" * 3)
    assert log.wait(lambda: job.sent >= 5)
    link.tx.pause()
    assert log.wait(ended(log))
    assert job.state == "paused"
    at = job.sent
    time.sleep(0.2)
    assert job.sent == at < job.total
    link.tx.resume()
    assert job.finished.wait(10) and log.wait(ended(log, 2))
    played = np.concatenate(bus.played)
    assert to_text(decode_all(padded(played, bus.rate), bus.rate, link.config)[0]) == "0123456789" * 3


def test_cancel_while_paused(rig):
    bus, link, log = rig(realtime=True)
    job = link.tx.send("A" * 500)
    assert log.wait(lambda: job.sent >= 2)
    link.tx.pause()
    assert log.wait(ended(log))
    link.tx.cancel()
    assert job.finished.wait(2) and job.state == "cancelled" and not link.tx.paused


def test_device_failure_is_reported_and_survivable(rig):
    bus, link, log = rig()
    bus.fail_after = 10
    job, later = link.tx.send(PANGRAM), link.tx.send("LATER")
    assert job.finished.wait(5) and later.finished.wait(5)
    assert job.state == later.state == "failed" and "device removal" in job.error
    assert log.wait(lambda: log.of("error"))
    bus.fail_after = None
    again = link.tx.send("BACK")
    assert again.finished.wait(5) and again.state == "done"


def test_waits_for_the_other_side_to_finish(rig):
    bus, link, log = rig()
    link.wait_for_quiet = 0.6
    link.rx.start()
    bus.feed(line("STILL TYPING", link.config, bus.rate).astype("f4"))
    assert log.wait(lambda: log.text.endswith("G"))
    heard = link.rx.last_char_time
    link.tx.send("REPLY")
    assert log.wait(lambda: log.of("tx-begin"))
    assert time.monotonic() - heard >= 0.55


def test_receiver_reconnects(rig):
    bus, link, log = rig()
    link.rx.RETRY_SECONDS = 0.05
    link.rx.start()
    bus.inputs[0].close()  # unplugged
    assert log.wait(lambda: log.of("status"), 5)
    bus.feed(line("AGAIN", link.config, bus.rate).astype("f4"))
    assert log.wait(lambda: log.text == "AGAIN")


def test_recording_can_be_decoded_again(rig, tmp_path):
    bus, link, log = rig(noise=0.02)
    link.rx.start()
    link.rx.start_recording(tmp_path / "r.wav")
    s = line("RECORDED GA", link.config, bus.rate).astype("f4")
    for i in range(0, len(s), 640):
        bus.feed(s[i:i + 640])
    assert log.wait(lambda: log.text == "RECORDED GA")
    rec = link.rx.stop_recording()
    x, rate = load_wav(rec.path)
    assert (rate, len(x)) == (bus.rate, rec.frames)
    assert to_text(decode_all(x, rate, link.config)[0]) == "RECORDED GA"


def test_change_of_speed_while_running(rig):
    bus, link, log = rig()
    link.rx.start()
    link.configure(ModemConfig(baud=110))
    bus.feed(line("SLOW", link.config, bus.rate).astype("f4"))
    assert log.wait(lambda: log.text == "SLOW")


def test_wav_formats(tmp_path):
    import wave
    x = np.sin(np.linspace(0, 100, 5000)) * 0.5
    save_wav(tmp_path / "a.wav", x, 8000)
    assert np.allclose(load_wav(tmp_path / "a.wav")[0], x, atol=1e-4)
    with wave.open(str(tmp_path / "b.wav"), "wb") as f:  # stereo, 24 bit
        f.setnchannels(2)
        f.setsampwidth(3)
        f.setframerate(8000)
        v = (x * 8388607).astype("<i4")
        f.writeframes(np.repeat(v, 2).astype("<i4").view("u1").reshape(-1, 4)[:, :3].tobytes())
    assert np.allclose(load_wav(tmp_path / "b.wav")[0], x, atol=1e-4)


@pytest.mark.parametrize("cfg", [ModemConfig(baud=110), ModemConfig(baud=300, mark_hz=1650, space_hz=1850),
                                 ModemConfig(baud=300, framing="7N1", mark_hz=1180, space_hz=980)])
def test_analysis_finds_the_settings(cfg):
    s = line("HELLO THIS IS A TEST GA", cfg, 16000, snr_db=12)
    best = analyse(s, 16000, ModemConfig())[0]
    assert best.text == "HELLO THIS IS A TEST GA"
    assert best.config.baud == cfg.baud and best.config.rx_tones == (cfg.mark_hz, cfg.space_hz)


def test_self_test_and_missing_audio():
    assert self_test(ModemConfig())[0] and self_test(ModemConfig(baud=300))[0]
    from ttylib.link import _NoAudio
    with pytest.raises(AudioError, match="reason"):
        _NoAudio("the reason").open_input("", None)


def test_config_and_settings(tmp_path, monkeypatch):
    c = ModemConfig(baud=300, framing="7N1")
    assert ModemConfig.from_dict({**c.to_dict(), "unknown": 1}) == c
    for bad in (dict(baud=5), dict(amplitude=2), dict(mark_hz=1180), dict(char_gap_ms=-1)):
        with pytest.raises(ValueError):
            ModemConfig(**bad)
    monkeypatch.setenv("TTYLIB_SETTINGS", str(tmp_path))
    s = Settings("T", {"a": 1, "b": "x"})
    s["a"] = 5
    assert s.save() == "" and Settings("T", {"a": 1, "b": "x"})["a"] == 5
    s.path.write_text("{broken")
    assert Settings("T", {"a": 1})["a"] == 1 and Settings("T", {"a": 1}).problem
