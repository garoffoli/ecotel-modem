"""Drives both real windows with simulated audio.  Skipped without a display."""
import time

import pytest

tk = pytest.importorskip("tkinter")
from signals import line  # noqa: E402
from test_telnet import Bbs  # noqa: E402

from ttylib.audio_io import SimulatedAudio  # noqa: E402
from ttylib.modem_config import ModemConfig  # noqa: E402


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("TTYLIB_SETTINGS", str(tmp_path))
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    apps = []

    def make(cls):
        audio = SimulatedAudio(noise=0.01)
        app = cls(root, audio)
        app.pump.on_error = lambda text: pytest.fail(text)
        app.link.wait_for_quiet = app.link.echo_holdoff = 0
        apps.append(app)
        return app, audio

    def until(test, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            root.update()
            if test():
                return True
            time.sleep(0.01)
        return False

    yield make, until
    for a in apps:
        a.close()


def idle(app):
    return lambda: not app.link.tx.transmitting and not app.link.tx.pending_chars


def test_elizatty(window):
    from elizatty.app import App
    make, until = window
    app, audio = make(App)
    app.entry.insert(0, "I FEEL FINE")
    app._send()
    until(lambda: False, 0.2)
    assert app.paper.get("1.0", "end").split("\n")[:2] == ["I FEEL FINE", "TELL ME MORE ABOUT SUCH FEELINGS"]
    assert not audio.played  # local test does not transmit unless asked
    app._adopt(ModemConfig(baud=300))
    app._toggle()
    audio.feed(line("my father ga", app.link.config, audio.rate).astype("f4"))
    assert until(lambda: "WHO ELSE" in (t := app.paper.get("1.0", "end")) or "FAMILY" in t)
    assert until(idle(app)) and audio.played
    assert app.diag._values["ok"].cget("text").startswith("12")
    app._clear()
    assert app.paper.get("1.0", "end").strip() == ""


def test_studio(window, tmp_path):
    from ecotel_studio.app import App
    make, until = window
    app, audio = make(App)
    app._adopt(ModemConfig(baud=300))
    app._toggle_rx()
    audio.feed(line("hello pc\r\n", app.link.config, audio.rate).astype("f4"))
    assert until(lambda: "hello pc" in app.lcd.get("1.0", "end"))
    app.entry.insert(0, "Hello ECOTEL")
    app._send_line()
    assert until(idle(app))
    assert "Hello ECOTEL" in app.log.get("1.0", "end")

    f = tmp_path / "story.txt"
    f.write_text("Once upon a time there was a text telephone with two rows.\n\nThe end", "utf-8")
    app.load_file(str(f))
    assert app._pages[0][0].rstrip() == "Once upon a time there was a text"
    app._turn_page(1)
    app._send_file()
    job = app._file_job
    assert until(lambda: job.state == "done" and "done" in app.progress_label.cget("text"))
    app.mode.set("Terminal (exact)")
    app._prepare()
    assert app._prepared == f.read_text("utf-8")

    bbs = Bbs()
    app.host.set("127.0.0.1")
    app.port.set(str(bbs.port))
    app._toggle_bbs()
    assert until(lambda: "Command:" in app.screen.get("1.0", "end") and app.session.feed.shown)
    assert until(idle(app))
    app.session.type_to_host("x\r")
    assert until(lambda: "You chose it." in app.screen.get("1.0", "end"))
    app._toggle_bbs()
    assert until(lambda: not app.session.telnet.busy)
    app.rows.set("2")
    app._apply_settings()
    assert app.session.terminal.rows == 2


def test_invalid_modem_values_are_refused(window):
    from ecotel_studio.app import App
    make, until = window
    app, _ = make(App)
    app.modem._vars["amplitude"].set("7")
    app.modem.apply()
    assert app.link.config.amplitude == 0.25 and "Amplitude" in app.modem._error.cget("text")


def test_both_work_without_any_audio_support(window):
    from ecotel_studio.app import App as Studio

    from ttylib.link import _NoAudio
    make, until = window
    app, _ = make(Studio)
    app.link.backend = app.link.rx.backend = app.link.tx.backend = _NoAudio("no sound here")
    app._toggle_rx()
    assert "no sound here" in app.status.cget("text")
    app.entry.insert(0, "X")
    app._send_line()
    assert until(lambda: "no sound here" in app.status.cget("text") and not app.link.tx.pending_chars)
