"""Tk building blocks shared by the two applications."""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .analysis import analyse, self_test
from .audio_io import DEFAULT, AudioError
from .modem_config import ModemConfig
from .rx_decoder import decode_all, to_text
from .serial_framing import COMMON_FRAMINGS
from .wav_io import load_wav

BG, PANEL, FG, DIM = "#1d211e", "#272c28", "#dfe6dc", "#94a094"
GLASS, GLOW, AMBER, RED, OFF = "#0b140d", "#7df59a", "#ffc24d", "#ff6b5e", "#4a524b"
MONO = "Consolas"


def apply_theme(root: tk.Tk) -> None:
    root.configure(bg=BG)
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure(".", background=BG, foreground=FG, fieldbackground=PANEL, bordercolor="#3c443d",
                 lightcolor=PANEL, darkcolor=PANEL, troughcolor=PANEL, arrowcolor=FG,
                 insertcolor=FG, font=("Segoe UI", 10))
    st.configure("TButton", background="#374039", padding=(10, 4))
    st.map("TButton", background=[("active", "#4a564c"), ("disabled", PANEL)],
           foreground=[("disabled", "#6d776d")])
    st.configure("Go.TButton", background="#2f6b40")
    st.map("Go.TButton", background=[("active", "#3a8450"), ("disabled", PANEL)])
    st.configure("Stop.TButton", background="#7a332c")
    st.map("Stop.TButton", background=[("active", "#98443b"), ("disabled", PANEL)])
    st.configure("TNotebook.Tab", background=PANEL, foreground=DIM, padding=(12, 5))
    st.map("TNotebook.Tab", background=[("selected", "#3b453d")], foreground=[("selected", FG)])
    st.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", FG)])
    st.map("TCheckbutton", background=[("active", BG)], indicatorcolor=[("selected", GLOW)])
    st.configure("Dim.TLabel", foreground=DIM)
    st.configure("Horizontal.TProgressbar", background=GLOW)
    root.option_add("*TCombobox*Listbox.background", PANEL)
    root.option_add("*TCombobox*Listbox.foreground", FG)


def text_box(parent, **kw) -> tk.Text:
    opts = dict(bg=GLASS, fg=GLOW, insertbackground=GLOW, selectbackground="#2f6b40", relief="flat",
                highlightthickness=1, highlightbackground="#3c443d", highlightcolor="#3f7d4e",
                font=(MONO, 11), wrap="word", padx=8, pady=6)
    opts.update(kw)
    return tk.Text(parent, **opts)


def read_only(widget: tk.Text) -> None:
    """Blocks typing but keeps selection and copying."""
    widget.bind("<Key>", lambda e: None if e.state & 4 and e.keysym.lower() in "ca" else "break")


def append(widget: tk.Text, text: str, tag: str = "", limit_lines: int = 5000) -> None:
    at_end = widget.yview()[1] > 0.99
    widget.insert("end", text, tag)
    extra = int(widget.index("end-1c").split(".")[0]) - limit_lines
    if extra > 0:
        widget.delete("1.0", f"{extra + 1}.0")
    if at_end:
        widget.see("end")


def row(parent, **pack) -> ttk.Frame:
    f = ttk.Frame(parent)
    f.pack(**{"fill": "x", "pady": 3, **pack})
    return f


def labelled(parent, label, widget_factory, side="left", padx=(0, 12)):
    f = ttk.Frame(parent)
    f.pack(side=side, padx=padx, anchor="n" if side == "left" else "w")
    ttk.Label(f, text=label, style="Dim.TLabel").pack(anchor="w")
    w = widget_factory(f)
    w.pack(anchor="w")
    return w


class Lamp(ttk.Frame):
    """Small indicator with a caption; the caption carries the meaning, colour supports it."""

    def __init__(self, parent, text):
        super().__init__(parent)
        self._c = tk.Canvas(self, width=14, height=14, bg=BG, highlightthickness=0)
        self._o = self._c.create_oval(2, 2, 12, 12, fill=OFF, outline="")
        self._c.pack(side="left")
        self._l = ttk.Label(self, text=text)
        self._l.pack(side="left", padx=(3, 14))

    def set(self, colour, text):
        self._c.itemconfigure(self._o, fill=colour)
        self._l.configure(text=text)


class EventPump:
    """Carries worker-thread events to the Tk thread."""

    def __init__(self, root, handler, tick, period_ms=60):
        self.q: queue.Queue = queue.Queue()
        self._root, self._handler, self._tick, self._ms = root, handler, tick, period_ms
        self._job = root.after(period_ms, self._run)
        self.on_error = lambda text: None

    def post(self, kind, payload=None):
        self.q.put((kind, payload))

    def _run(self):
        try:
            for _ in range(400):  # bounded, so that a flood cannot freeze the window
                self._call(self._handler, *self.q.get_nowait())
        except queue.Empty:
            pass
        self._call(self._tick)
        self._job = self._root.after(self._ms, self._run)

    def _call(self, fn, *args):
        try:
            fn(*args)
        except Exception as exc:
            self.on_error(f"Internal error: {exc!r}")

    def stop(self):
        self._root.after_cancel(self._job)


class ModemPanel(ttk.Frame):
    """Line parameters.  ``on_change(ModemConfig)`` gets only valid configurations."""

    FIELDS = (("mark_hz", "MARK Hz", 8), ("space_hz", "SPACE Hz", 8), ("amplitude", "Amplitude 0-1", 8),
              ("char_gap_ms", "Character gap ms", 8), ("preamble_ms", "Preamble ms", 8),
              ("postamble_ms", "Postamble ms", 8))
    RX_FIELDS = (("rx_mark_hz", "RX MARK Hz (0 = same)", 8), ("rx_space_hz", "RX SPACE Hz (0 = same)", 8),
                 ("squelch_dbfs", "Squelch dBFS", 8), ("min_confidence", "Min. confidence 0-1", 8))

    def __init__(self, parent, config: ModemConfig, on_change, compact=False):
        super().__init__(parent, padding=0 if compact else 10)
        self._config, self._on_change = config, on_change
        self._vars = {}
        top = row(self)
        self._baud = tk.StringVar(value=f"{config.baud:g}")
        self._framing = tk.StringVar(value=config.framing)
        labelled(top, "Baud", lambda p: self._combo(p, self._baud, ("110", "300"), 6))
        labelled(top, "Framing", lambda p: self._combo(p, self._framing, COMMON_FRAMINGS, 6))
        self._error = ttk.Label(self, text="", foreground=RED)
        if not compact:
            for title, group in (("Tones and transmission", self.FIELDS), ("Reception", self.RX_FIELDS)):
                ttk.Label(self, text=title).pack(anchor="w", pady=(10, 0))
                line = row(self)
                for name, label, width in group:
                    self._entry(line, name, label, width)
            line = row(self)
            ttk.Button(line, text="Apply", style="Go.TButton", command=self.apply).pack(side="left")
            ttk.Button(line, text="Factory settings", command=self._factory).pack(side="left", padx=6)
            ttk.Label(self, style="Dim.TLabel", justify="left", wraplength=760, text=(
                "Known to work with the ECOTEL: 110 baud, 7E2, 980/1180 Hz. "
                "RX tones differ only if the ECOTEL answers on the other V.21 channel (1650/1850 Hz); "
                "'Analyse WAV' in Diagnostics finds out.")).pack(anchor="w", pady=8)
        self._error.pack(anchor="w")

    def _combo(self, parent, var, values, width):
        c = ttk.Combobox(parent, textvariable=var, values=values, width=width, state="readonly")
        c.bind("<<ComboboxSelected>>", lambda _e: self.apply())
        return c

    def _entry(self, parent, name, label, width):
        self._vars[name] = tk.StringVar(value=f"{getattr(self._config, name):g}")
        e = labelled(parent, label, lambda p: ttk.Entry(p, textvariable=self._vars[name], width=width))
        e.bind("<Return>", lambda _e: self.apply())

    def _factory(self):
        self.show(ModemConfig())
        self.apply()

    def show(self, config: ModemConfig):
        self._config = config
        self._baud.set(f"{config.baud:g}")
        self._framing.set(config.framing)
        for name, var in self._vars.items():
            var.set(f"{getattr(config, name):g}")

    def apply(self):
        try:
            values = {n: float(v.get().replace(",", ".")) for n, v in self._vars.items()}
            config = self._config.with_(baud=float(self._baud.get()), framing=self._framing.get(), **values)
        except ValueError as exc:
            self._error.configure(text=str(exc))
            return
        self._error.configure(text="")
        self._config = config
        self._on_change(config)


class AudioPanel(ttk.Frame):
    """Device selection.  ``on_change(input_label, output_label)``."""

    def __init__(self, parent, link, input_label, output_label, on_change, report, compact=False):
        super().__init__(parent, padding=0 if compact else 10)
        self.link, self._on_change, self._report = link, on_change, report
        self.input = tk.StringVar(value=input_label)
        self.output = tk.StringVar(value=output_label)
        width = 34 if compact else 60
        holder = row(self) if compact else self
        kw = dict(side="left" if compact else "top", padx=(0, 12) if compact else 0)
        self._in = labelled(holder, "Input (microphone)", lambda p: self._combo(p, self.input, width), **kw)
        self._out = labelled(holder, "Output (speaker)", lambda p: self._combo(p, self.output, width), **kw)
        ttk.Button(holder, text="Rescan devices", command=self.rescan).pack(
            side="left" if compact else "top", anchor="sw", pady=(16 if compact else 8, 0))
        if not compact:
            ttk.Label(self, style="Dim.TLabel", justify="left", wraplength=760, text=(
                "In Windows, turn OFF every microphone enhancement: noise suppression, echo cancellation, "
                "automatic gain control. They are designed to remove steady tones, which is exactly what a "
                "modem sends.\n\nUse only the acoustic coupler or an isolated interface. "
                "Never wire a PC audio output directly to a telephone line.")).pack(anchor="w", pady=10)
        self.fill()

    def _combo(self, parent, var, width):
        c = ttk.Combobox(parent, textvariable=var, width=width, state="readonly")
        c.bind("<<ComboboxSelected>>", lambda _e: self._on_change(self.input.get(), self.output.get()))
        return c

    def fill(self):
        try:
            devices = self.link.backend.devices()
        except AudioError as exc:
            self._report(str(exc))
            devices = []
        self._in["values"] = [DEFAULT] + [d.label for d in devices if d.inputs]
        self._out["values"] = [DEFAULT] + [d.label for d in devices if d.outputs]

    def rescan(self):
        if self.link.tx.transmitting:
            self._report("Wait for the transmission to end before rescanning.")
            return
        was_running = self.link.rx.running
        self.link.rx.stop()
        try:
            self.link.backend.refresh()
            self.fill()
            if was_running:
                self.link.rx.start()
            self._report("Audio devices rescanned.")
        except AudioError as exc:
            self._report(str(exc))


class DiagnosticsPanel(ttk.Frame):
    """Meters, counters, recording, WAV analysis and software self-test."""

    ITEMS = (("in", "Input device"), ("out", "Output device"), ("rms", "Input RMS"), ("peak", "Peak"),
             ("carrier", "Carrier"), ("mark", "Measured MARK"), ("space", "Measured SPACE"),
             ("baud", "Measured speed"), ("snr", "In-band SNR"), ("conf", "Tone confidence"),
             ("ok", "Valid frames"), ("bad", "Invalid frames"), ("par", "Parity errors"),
             ("frm", "Framing errors"), ("noise", "Noise rejected"), ("buf", "Buffers"))

    def __init__(self, parent, link, on_adopt, compact=False):
        super().__init__(parent, padding=10)
        self.link, self._on_adopt = link, on_adopt
        self._values = {}
        self._results: queue.Queue = queue.Queue()
        grid = ttk.Frame(self)
        grid.pack(fill="x")
        per_col = 8
        for i, (key, label) in enumerate(self.ITEMS):
            r, c = i % per_col, i // per_col * 2
            ttk.Label(grid, text=label, style="Dim.TLabel").grid(row=r, column=c, sticky="w", padx=(0, 10), pady=1)
            v = ttk.Label(grid, text="-", font=(MONO, 10))
            v.grid(row=r, column=c + 1, sticky="w", padx=(0, 30))
            self._values[key] = v
        self._meter = tk.Canvas(self, height=18, bg=GLASS, highlightthickness=0)
        self._meter.pack(fill="x", pady=8)
        bar = row(self)
        self._rec = ttk.Button(bar, text="Record WAV…", command=self._record)
        self._rec.pack(side="left")
        self._buttons = []
        for text, cmd in (("Decode WAV…", self._decode), ("Analyse WAV…", self._analyse),
                          ("Software self-test", self._self_test)):
            b = ttk.Button(bar, text=text, command=cmd)
            b.pack(side="left", padx=(6, 0))
            self._buttons.append(b)
        ttk.Button(bar, text="Reset counters", command=self.link.rx.reset_counters).pack(side="left", padx=6)
        self.log = text_box(self, height=6 if compact else 10, font=(MONO, 10))
        self.log.pack(fill="both", expand=True, pady=(6, 0))
        read_only(self.log)

    def note(self, text):
        append(self.log, time.strftime("%H:%M:%S  ") + text + "\n")

    def refresh(self):
        rx, s, v = self.link.rx, self.link.rx.stats, self._values

        def put(key, text):
            if v[key].cget("text") != text:
                v[key].configure(text=text)

        def opt(value, fmt):
            return fmt.format(value) if value is not None else "-"

        put("in", rx.device + ("" if rx.connected else "  (stopped)"))
        put("out", self.link.tx.device)
        level = rx.connected
        put("rms", f"{s.rms_dbfs:6.1f} dBFS" if level else "-")
        put("peak", f"{s.peak_dbfs:6.1f} dBFS" + ("  CLIPPING" if s.peak_dbfs > -0.1 else "") if level else "-")
        put("carrier", ("PRESENT" if s.carrier else "none") if level else "-")
        put("mark", opt(s.mark_hz, "{:.0f} Hz"))
        put("space", opt(s.space_hz, "{:.0f} Hz"))
        put("baud", opt(s.baud, "{:.1f} baud"))
        put("snr", opt(s.snr_db, "{:.0f} dB"))
        put("conf", opt(s.confidence, "{:.0%}"))
        put("ok", f"{s.valid_frames}" + opt(s.valid_percent, "  ({:.1f}%)").replace("-", ""))
        put("bad", str(s.invalid_frames))
        put("par", str(s.parity_errors))
        put("frm", str(s.framing_errors))
        put("noise", str(s.noise_rejected))
        put("buf", f"RX {rx.queued_blocks} blocks, {s.buffered_ms:.0f} ms   TX {self.link.tx.pending_chars} chars")
        self._draw_meter(s if level else None)
        rec = rx.recording
        self._rec.configure(text=f"Stop recording ({rec.seconds:.0f} s)" if rec else "Record WAV…",
                            style="Stop.TButton" if rec else "TButton")
        try:
            while True:
                self._results.get_nowait()()
        except queue.Empty:
            pass

    def _draw_meter(self, s):
        c, w = self._meter, max(self._meter.winfo_width(), 10)
        c.delete("all")

        def x(db):
            return int(w * min(1, max(0, (db + 80) / 80)))

        if s:
            colour = RED if s.peak_dbfs > -1 else AMBER if s.rms_dbfs < self.link.config.squelch_dbfs else GLOW
            c.create_rectangle(0, 3, x(s.rms_dbfs), 15, fill=colour, width=0)
            c.create_line(x(s.peak_dbfs), 0, x(s.peak_dbfs), 18, fill=FG, width=2)
        for db in range(-70, 0, 10):
            c.create_line(x(db), 14, x(db), 18, fill=DIM)
            c.create_text(x(db) + 2, 8, text=str(db), fill=DIM, anchor="w", font=(MONO, 7))

    def _record(self):
        rx = self.link.rx
        if rx.recording:
            rec = rx.stop_recording()
            self.note(f"Recorded {rec.seconds:.1f} s to {rec.path}")
            return
        if not rx.connected:
            messagebox.showinfo("Record", "Start reception first.", parent=self)
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".wav", filetypes=[("WAV", "*.wav")],
                                            initialfile=time.strftime("ecotel-%Y%m%d-%H%M%S.wav"))
        if path:
            try:
                rx.start_recording(path)
                self.note(f"Recording to {path}")
            except (OSError, AudioError) as exc:
                self.note(f"Cannot record: {exc}")

    def _background(self, title, work, show):
        """Run ``work`` off the Tk thread, then ``show(result)`` on it."""
        self.note(title)
        for b in self._buttons:
            b.configure(state="disabled")

        def finish(result, error):
            for b in self._buttons:
                b.configure(state="normal")
            if error:
                self.note(f"Failed: {error}")
            else:
                show(result)

        def run():
            try:
                result, error = work(), None
            except Exception as exc:  # shown to the user by finish()
                result, error = None, exc
            self._results.put(lambda: finish(result, error))

        threading.Thread(target=run, daemon=True).start()

    def _pick(self):
        return filedialog.askopenfilename(parent=self, filetypes=[("WAV", "*.wav"), ("All files", "*.*")])

    def _decode(self):
        path = self._pick()
        if not path:
            return
        config = self.link.config

        def show(result):
            chars, st = result
            self.note(f"{len(chars)} characters, {st.valid_frames} valid, {st.parity_errors} parity errors, "
                      f"{st.framing_errors} framing errors\n{to_text(chars, '?')}")

        self._background(f"Decoding {Path(path).name} with the current settings…",
                         lambda: decode_all(*load_wav(path), config), show)

    def _analyse(self):
        path = self._pick()
        if not path:
            return
        config = self.link.config

        def show(found):
            if not found:
                self.note("No modem signal recognised at any known setting.")
                return
            for c in found[:3]:
                self.note(f"{c.describe()}: {c.stats.valid_frames} valid, {c.stats.invalid_frames} invalid, "
                          f"confidence {c.stats.confidence or 0:.0%}: {c.text[:70]!r}")
            best = found[0]
            if best.score > 0 and messagebox.askyesno(
                    "Analyse WAV", f"Best match:\n{best.describe()}\n\n{best.text[:200]}\n\nUse these settings?",
                    parent=self):
                keep = config.framing if config.framing[:2] == best.config.framing[:2] else best.config.framing
                self._on_adopt(best.config.with_(framing=keep))

        self._background(f"Trying known speeds, framings and tones on {Path(path).name}…",
                         lambda: analyse(*load_wav(path), config), show)

    def _self_test(self):
        config = self.link.config

        def show(result):
            ok, sent, got, _st = result
            self.note(("PASSED" if ok else f"FAILED\n sent {sent!r}\n got  {got!r}")
                      + " - software only; sound card and ECOTEL were not involved.")

        self._background(f"Self-test at {config.baud:g} baud {config.framing}, 15 dB SNR…",
                         lambda: self_test(config), show)


def lamps(link, rx_lamp: Lamp, tx_lamp: Lamp) -> None:
    rx, tx = link.rx, link.tx
    if tx.transmitting:
        tx_lamp.set(AMBER, "TX sending")
    elif tx.paused:
        tx_lamp.set(RED, "TX paused")
    elif tx.pending_chars:
        tx_lamp.set(AMBER, "TX waiting for clear line")
    else:
        tx_lamp.set(OFF, "TX idle")
    if not rx.running:
        rx_lamp.set(OFF, "RX off")
    elif not rx.connected:
        rx_lamp.set(RED, "RX device lost")
    elif tx.transmitting and link.mute_rx_during_tx:
        rx_lamp.set(OFF, "RX muted during TX")
    elif rx.stats.carrier:
        rx_lamp.set(GLOW, "RX carrier")
    else:
        rx_lamp.set("#3f7d4e", "RX listening")
