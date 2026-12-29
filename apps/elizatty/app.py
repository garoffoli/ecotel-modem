"""ELIZATTY window."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import ttk

from ttylib.audio_io import AudioError
from ttylib.gui_common import (AMBER, DIM, FG, GLOW, AudioPanel, DiagnosticsPanel, EventPump, Lamp, ModemPanel,
                               append, apply_theme, lamps, read_only, row, text_box)
from ttylib.link import ModemLink, make_backend
from ttylib.modem_config import ModemConfig
from ttylib.settings import Settings

from . import __version__
from .conversation import Conversation
from .eliza_engine import Eliza

DEFAULTS = {"modem": ModemConfig().to_dict(), "input": "Default", "output": "Default", "lead_in": "space",
            "confirm": 1.5, "transmit_local": False}
LEADS = {"Space": "space", "CR LF": "crlf", "Nothing": "none"}


class App:
    def __init__(self, root: tk.Tk, backend=None):
        self.root = root
        root.title(f"ELIZATTY {__version__}")
        root.geometry("900x760")
        root.minsize(760, 620)
        apply_theme(root)
        self.settings = Settings("ELIZATTY", DEFAULTS)
        try:
            config = ModemConfig.from_dict(self.settings["modem"])
        except (TypeError, ValueError):
            config = ModemConfig()
        problem = ""
        if backend is None:
            backend, problem = make_backend()
        self.pump = EventPump(root, self._handle, self._tick)
        self.link = ModemLink(backend, config, self.pump.post, self.settings["input"], self.settings["output"])
        script = Path(__file__).with_name("doctor_1966.txt").read_text("utf-8")
        self.talk = Conversation(self.link, Eliza(script), self._line)
        self.talk.lead_in = self.settings["lead_in"] if self.settings["lead_in"] in LEADS.values() else "space"
        self.talk.turns.confirm_seconds = self.settings["confirm"]
        self._build(config)
        self.pump.on_error = self._status
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._status(problem or self.settings.problem or
                     "Type below to talk to ELIZA, or press Start listening for the ECOTEL.")

    def _build(self, config):
        root = self.root
        head = row(root, padx=12, pady=(10, 4))
        ttk.Label(head, text="ELIZATTY", font=("Consolas", 17, "bold"), foreground=GLOW).pack(side="left")
        self.tx_lamp = Lamp(head, "TX idle")
        self.tx_lamp.pack(side="right")
        self.rx_lamp = Lamp(head, "RX off")
        self.rx_lamp.pack(side="right")
        self.status = ttk.Label(root, text="", style="Dim.TLabel", wraplength=860)
        self.status.pack(side="bottom", anchor="w", padx=12, pady=6)
        tabs = ttk.Notebook(root)
        tabs.pack(fill="both", expand=True, padx=12)
        talk, setup = ttk.Frame(tabs, padding=8), ttk.Frame(tabs, padding=8)
        tabs.add(talk, text="Conversation")
        tabs.add(setup, text="Line and audio")
        self.diag = DiagnosticsPanel(tabs, self.link, self._adopt)
        tabs.add(self.diag, text="Diagnostics")

        bottom = ttk.Frame(talk)
        bottom.pack(side="bottom", fill="x")
        line = row(bottom)
        self.entry = tk.Entry(line, bg="#0b140d", fg=FG, insertbackground=FG, font=("Consolas", 13), relief="flat",
                              highlightthickness=1, highlightbackground="#3c443d", highlightcolor="#3f7d4e")
        self.entry.pack(side="left", fill="x", expand=True, ipady=5)
        self.entry.bind("<Return>", lambda _e: self._send())
        ttk.Button(line, text="Send", style="Go.TButton", command=self._send).pack(side="left", padx=(6, 0))
        self.transmit = tk.BooleanVar(value=self.settings["transmit_local"])
        ttk.Checkbutton(bottom, text="Also transmit replies to text typed here", variable=self.transmit).pack(anchor="w")
        line = row(bottom, pady=(8, 0))
        self.listen = ttk.Button(line, text="Start listening", style="Go.TButton", command=self._toggle)
        self.listen.pack(side="left")
        ttk.Button(line, text="Send greeting", command=self.talk.greet).pack(side="left", padx=6)
        ttk.Button(line, text="Treat as GA", command=self.talk.force_turn).pack(side="left")
        ttk.Button(line, text="Stop TX", style="Stop.TButton", command=self.link.tx.cancel).pack(side="left", padx=6)
        ttk.Button(line, text="Clear conversation", command=self._clear).pack(side="right")
        self.pending = tk.Label(talk, bg="#0b140d", fg=AMBER, font=("Consolas", 11), anchor="w", height=1,
                                padx=8, text="")
        self.pending.pack(side="bottom", fill="x", pady=(1, 6))
        self.paper = text_box(talk, font=("Consolas", 13), spacing1=6)
        self.paper.pack(fill="both", expand=True)
        self.paper.tag_configure("caller", foreground=FG)
        self.paper.tag_configure("eliza", foreground=GLOW)
        self.paper.tag_configure("note", foreground=DIM, font=("Consolas", 10))
        read_only(self.paper)

        self.audio = AudioPanel(setup, self.link, self.settings["input"], self.settings["output"],
                                self._devices, self._status)
        self.modem = ModemPanel(setup, config, self._configure)
        self.modem.pack(fill="x")
        self.audio.pack(fill="x")
        line = row(setup, padx=10)
        ttk.Label(line, text="Before each reply send").pack(side="left")
        names = {v: k for k, v in LEADS.items()}
        self.lead = ttk.Combobox(line, values=list(LEADS), state="readonly", width=9)
        self.lead.set(names[self.talk.lead_in])
        self.lead.bind("<<ComboboxSelected>>", lambda _e: setattr(self.talk, "lead_in", LEADS[self.lead.get()]))
        self.lead.pack(side="left", padx=6)
        self.entry.focus_set()

    # -- actions ------------------------------------------------------------------

    def _send(self):
        text = self.entry.get()
        self.entry.delete(0, "end")
        self.talk.local(text, self.transmit.get())

    def _toggle(self):
        if self.link.rx.running:
            self.link.rx.stop()
            self._status("Reception stopped.")
        else:
            try:
                self.link.rx.start()
                self._status("Listening. The caller ends each turn with GA.")
            except AudioError as exc:
                self._status(str(exc))

    def _clear(self):
        self.talk.clear()
        self.paper.delete("1.0", "end")

    def _adopt(self, config):
        self.modem.show(config)
        self._configure(config)

    def _configure(self, config):
        self.link.configure(config)
        self._status(f"Line: {config.baud:g} baud {config.framing}, {config.mark_hz:g}/{config.space_hz:g} Hz.")

    def _devices(self, input_label, output_label):
        try:
            self.link.set_devices(input_label, output_label)
            self._status("Audio devices changed.")
        except AudioError as exc:
            self._status(str(exc))

    # -- events ---------------------------------------------------------------------

    def _line(self, who, text):
        append(self.paper, text + "\n", who)

    def _handle(self, kind, payload):
        self.talk.handle(kind, payload)
        if kind in ("error", "warning", "status"):
            self._status(payload)
            self.diag.note(payload)

    def _tick(self):
        self.talk.tick()
        self.pending.configure(text=self.talk.turns.pending[-90:])
        lamps(self.link, self.rx_lamp, self.tx_lamp)
        on = self.link.rx.running
        self.listen.configure(text="Stop listening" if on else "Start listening",
                              style="Stop.TButton" if on else "Go.TButton")
        self.diag.refresh()

    def _status(self, text):
        self.status.configure(text=text)

    def close(self):
        self.settings.data.update(modem=self.link.config.to_dict(), input=self.audio.input.get(),
                                  output=self.audio.output.get(), lead_in=self.talk.lead_in,
                                  transmit_local=self.transmit.get())
        self.settings.save()
        self.pump.stop()
        self.link.close()
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()
