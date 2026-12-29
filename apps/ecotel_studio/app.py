"""ECOTEL Modem Studio window."""
from __future__ import annotations

import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from ttylib.audio_io import AudioError
from ttylib.gui_common import (AMBER, FG, GLASS, GLOW, OFF, AudioPanel, DiagnosticsPanel, EventPump, Lamp,
                               ModemPanel, append, apply_theme, labelled, lamps, read_only, row, text_box)
from ttylib.link import make_backend
from ttylib.modem_config import ModemConfig
from ttylib.settings import Settings
from ttylib.tx_engine import CANCELLED, DONE, FAILED

from . import __version__
from .ecotel_feed import LINE_ENDINGS
from .phone import COUPLER, MODEM
from .secret import seal, unseal
from .session import Session
from .sip.client import CONNECTED, INCOMING, Account
from .sip.message import SipError
from .text_prep import ENCODINGS, PrepOptions, decode_bytes, prepare, preview_pages

DEFAULTS = {"modem": ModemConfig().to_dict(), "input": "Default", "output": "Default", "host": "", "port": "23",
            "hosts": [], "host_rows": 24, "encoding": "cp437", "line_ending": "pad", "skip_blank": True,
            "line_mode": False, "mute": True, "bad_char": "?",
            "sip": {}, "sip_password": "", "sip_auto": False, "sip_route": MODEM, "sip_online": False}
ROUTES = {"This program's modem (text telephone at the other end)": MODEM,
          "The ECOTEL in the coupler (through the sound card)": COUPLER}
KEYS = {"Return": "\r", "KP_Enter": "\r", "BackSpace": "\b", "Tab": "\t", "Escape": "\x1b", "Up": "\x1b[A",
        "Down": "\x1b[B", "Right": "\x1b[C", "Left": "\x1b[D", "Home": "\x1b[H", "End": "\x1b[K", "Delete": "\x7f"}


class App:
    def __init__(self, root: tk.Tk, backend=None):
        self.root = root
        root.title(f"ECOTEL Modem Studio {__version__}")
        root.geometry("1000x860")
        root.minsize(860, 720)
        apply_theme(root)
        self.settings = s = Settings("EcotelModemStudio", DEFAULTS)
        try:
            config = ModemConfig.from_dict(s["modem"])
        except (TypeError, ValueError):
            config = ModemConfig()
        problem = ""
        if backend is None:
            backend, problem = make_backend()
        self.pump = EventPump(root, self._handle, self._tick)
        self.session = Session(backend, config, self.pump.post, s["input"], s["output"], s["host_rows"])
        self.link = self.session.link
        self.session.on_error = self._status
        self.session.set_encoding(s["encoding"])
        self.session.feed.line_ending = s["line_ending"]
        self.session.feed.skip_blank = s["skip_blank"]
        self.session.line_mode = s["line_mode"]
        self.session.bad_char = s["bad_char"]
        self.link.mute_rx_during_tx = s["mute"]
        self.phone = self.session.phone
        self.phone.auto_answer = s["sip_auto"]
        self.phone.route = s["sip_route"] if s["sip_route"] in ROUTES.values() else MODEM
        self._file_job = None
        self._prepared = ""
        self._pages, self._page = [[" " * 40] * 2], 0
        self._screen_cache = None
        self._build(config)
        self.pump.on_error = self._status
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._status(problem or s.problem or "Ready.")
        if s["sip_online"] and (self.sip["password"].get() or not self.sip["server"].get()):
            self._toggle_phone()

    # -- layout -------------------------------------------------------------------

    def _build(self, config):
        root = self.root
        head = row(root, padx=12, pady=(10, 4))
        ttk.Label(head, text="ECOTEL MODEM STUDIO", font=("Consolas", 16, "bold"), foreground=GLOW).pack(side="left")
        self.tx_lamp = Lamp(head, "TX idle")
        self.tx_lamp.pack(side="right")
        self.rx_lamp = Lamp(head, "RX off")
        self.rx_lamp.pack(side="right")
        self.bbs_lamp = Lamp(head, "BBS offline")
        self.bbs_lamp.pack(side="right")
        self.sip_lamp = Lamp(head, "Phone off")
        self.sip_lamp.pack(side="right")

        glass = tk.Frame(root, bg="#3c443d", padx=2, pady=2)
        glass.pack(padx=12, pady=4)
        self.lcd = tk.Text(glass, width=40, height=2, bg=GLASS, fg=GLOW, font=("Consolas", 20), relief="flat",
                           padx=14, pady=10, wrap="none", highlightthickness=0, takefocus=0, cursor="arrow")
        self.lcd.tag_configure("cursor", background=GLOW, foreground=GLASS)
        self.lcd.pack()
        self.lcd.bind("<Key>", lambda _e: "break")

        line = row(root, padx=12, pady=(4, 6))
        self.listen = ttk.Button(line, text="Start receiving", style="Go.TButton", command=self._toggle_rx)
        self.listen.pack(side="left")
        self.pause = ttk.Button(line, text="Pause TX", command=self._toggle_pause)
        self.pause.pack(side="left", padx=6)
        ttk.Button(line, text="Stop TX", style="Stop.TButton", command=self.link.tx.cancel).pack(side="left")
        ttk.Button(line, text="Clear screen", command=self._clear_screen).pack(side="left", padx=6)
        self.queue_label = ttk.Label(line, text="", style="Dim.TLabel")
        self.queue_label.pack(side="right")

        self.status = ttk.Label(root, text="", style="Dim.TLabel", wraplength=960)
        self.status.pack(side="bottom", anchor="w", padx=12, pady=6)
        self.tabs = tabs = ttk.Notebook(root)
        tabs.pack(fill="both", expand=True, padx=12)
        for title, build in (("Terminal", self._terminal_tab), ("Telnet / BBS", self._bbs_tab), ("SIP phone", self._sip_tab),
                             ("File transmission", self._file_tab)):
            f = ttk.Frame(tabs, padding=8)
            tabs.add(f, text=title)
            build(f)
        self.modem = ModemPanel(tabs, config, self._configure)
        tabs.add(self.modem, text="Modem")
        self.audio = AudioPanel(tabs, self.link, self.settings["input"], self.settings["output"],
                                self._devices, self._status)
        tabs.add(self.audio, text="Audio")
        self.diag = DiagnosticsPanel(tabs, self.link, self._adopt)
        tabs.add(self.diag, text="Diagnostics")
        f = ttk.Frame(tabs, padding=10)
        tabs.add(f, text="Settings")
        self._settings_tab(f)

    def _terminal_tab(self, f):
        line = row(f, side="bottom")
        self.entry = tk.Entry(line, bg=GLASS, fg=FG, insertbackground=FG, font=("Consolas", 12), relief="flat",
                              highlightthickness=1, highlightbackground="#3c443d", highlightcolor="#3f7d4e")
        self.entry.pack(side="left", fill="x", expand=True, ipady=5)
        self.entry.bind("<Return>", lambda _e: self._send_line())
        ttk.Button(line, text="Send to ECOTEL", style="Go.TButton", command=self._send_line).pack(side="left", padx=6)
        self.log = text_box(f, height=8)
        self.log.tag_configure("tx", foreground=AMBER)
        self.log.pack(fill="both", expand=True)
        read_only(self.log)
        self._log_side = ""

    def _bbs_tab(self, f):
        s = self.settings
        line = row(f)
        self.host = tk.StringVar(value=s["host"])
        self.port = tk.StringVar(value=s["port"])
        self.host_box = labelled(line, "Host", lambda p: ttk.Combobox(p, textvariable=self.host, width=34,
                                                                      values=s["hosts"]))
        self.host_box.bind("<<ComboboxSelected>>", self._pick_host)
        labelled(line, "Port", lambda p: ttk.Entry(p, textvariable=self.port, width=6))
        self.connect = ttk.Button(line, text="Connect", style="Go.TButton", command=self._toggle_bbs)
        self.connect.pack(side="left", pady=(16, 0))
        ttk.Button(line, text="Drop unsent output", command=self.link.tx.cancel).pack(side="left", padx=6, pady=(16, 0))
        line = row(f)
        self.fwd = tk.BooleanVar(value=True)
        self.back = tk.BooleanVar(value=True)
        self.line_mode = tk.BooleanVar(value=s["line_mode"])
        for text, var in (("BBS to ECOTEL", self.fwd), ("ECOTEL keyboard to BBS", self.back),
                          ("Line mode: send ECOTEL text on CR or GA", self.line_mode)):
            ttk.Checkbutton(line, text=text, variable=var, command=self._bbs_options).pack(side="left", padx=(0, 14))
        self.screen = text_box(f, width=40, height=10, wrap="none")
        self.screen.tag_configure("cursor", background=GLOW, foreground=GLASS)
        self.screen.pack(anchor="w", fill="y", expand=True)
        self.screen.bind("<Key>", self._key)
        ttk.Label(f, text="Click the screen and type: keys go straight to the BBS.", style="Dim.TLabel").pack(anchor="w")

    def _sip_tab(self, f):
        s = self.settings
        saved = s["sip"]
        self.sip = {}
        ttk.Label(f, text="Account (leave the server empty for direct calls to an IP address)",
                  style="Dim.TLabel").pack(anchor="w")
        line = row(f)
        for name, label, width in (("server", "Server[:port]", 24), ("user", "User name / number", 18),
                                   ("password", "Password", 18), ("auth_user", "Login name (if different)", 18)):
            self.sip[name] = tk.StringVar(value=unseal(s["sip_password"]) if name == "password"
                                          else str(saved.get(name, "")))
            labelled(line, label, lambda p, v=self.sip[name], n=width, hide="*" if name == "password" else "":
                     ttk.Entry(p, textvariable=v, width=n, show=hide))
        line = row(f)
        for name, label, width in (("display_name", "Display name", 18), ("proxy", "Outbound proxy (optional)", 24),
                                   ("local_port", "Local port (0 = auto)", 8)):
            self.sip[name] = tk.StringVar(value=str(saved.get(name, "0" if name == "local_port" else "")))
            labelled(line, label, lambda p, v=self.sip[name], n=width: ttk.Entry(p, textvariable=v, width=n))
        self.sip["transport"] = tk.StringVar(value=saved.get("transport", "UDP"))
        labelled(line, "Transport", lambda p: ttk.Combobox(p, textvariable=self.sip["transport"], width=5,
                                                          values=("UDP", "TCP"), state="readonly"))
        self.sip_button = ttk.Button(line, text="Connect phone", style="Go.TButton", command=self._toggle_phone)
        self.sip_button.pack(side="left", pady=(16, 0))
        self.sip_reg = ttk.Label(f, text="", style="Dim.TLabel")
        self.sip_reg.pack(anchor="w")

        line = row(f, pady=(12, 3))
        self.number = tk.StringVar()
        e = labelled(line, "Number or sip:address", lambda p: ttk.Entry(p, textvariable=self.number, width=34,
                                                                        font=("Consolas", 13)))
        e.bind("<Return>", lambda _e: self._call_or_answer())
        self.call_button = ttk.Button(line, text="Call", style="Go.TButton", command=self._call_or_answer)
        self.call_button.pack(side="left", pady=(16, 0))
        self.hang_button = ttk.Button(line, text="Hang up", style="Stop.TButton", command=self.phone.client.hang_up)
        self.hang_button.pack(side="left", padx=6, pady=(16, 0))
        self.call_label = ttk.Label(f, text="", font=("Consolas", 13), foreground=GLOW)
        self.call_label.pack(anchor="w", pady=4)
        line = row(f)
        names = {v: k for k, v in ROUTES.items()}
        self.route = tk.StringVar(value=names[self.phone.route])
        c = labelled(line, "Connect calls to", lambda p: ttk.Combobox(p, textvariable=self.route, width=52,
                                                                      values=list(ROUTES), state="readonly"))
        c.bind("<<ComboboxSelected>>", lambda _e: self.phone.set_route(ROUTES[self.route.get()]))
        self.auto = tk.BooleanVar(value=self.phone.auto_answer)
        ttk.Checkbutton(line, text="Answer automatically", variable=self.auto,
                        command=lambda: setattr(self.phone, "auto_answer", self.auto.get())).pack(side="left", pady=(16, 0))
        self.sip_log = text_box(f, height=5, font=("Consolas", 9))
        self.sip_log.pack(fill="both", expand=True, pady=(6, 0))
        read_only(self.sip_log)
        self._rang = 0.0

    def _file_tab(self, f):
        line = row(f)
        ttk.Button(line, text="Open file…", command=self._open_file).pack(side="left")
        self.file_label = ttk.Label(line, text="TXT, ASC, NFO, ANS - or type below", style="Dim.TLabel")
        self.file_label.pack(side="left", padx=8)
        line = row(f)
        self.encoding = tk.StringVar(value="auto")
        self.mode = tk.StringVar(value="Text document")
        self.ending = tk.StringVar(value=LINE_ENDINGS["pad"])
        for label, var, values, w in (("Encoding", self.encoding, ENCODINGS, 9),
                                      ("Formatting", self.mode, ("Text document", "Terminal (exact)"), 16),
                                      ("End of line", self.ending, list(LINE_ENDINGS.values()), 20)):
            c = labelled(line, label, lambda p, v=var, x=values, n=w: ttk.Combobox(
                p, textvariable=v, values=x, width=n, state="readonly"))
            c.bind("<<ComboboxSelected>>", self._reload if var is self.encoding else self._prepare)
        self.page_pause = tk.StringVar(value="0")
        labelled(line, "Pause every 80 characters (ms)", lambda p: ttk.Entry(p, textvariable=self.page_pause, width=8))
        line = row(f)
        self.opts = {}
        for name, text, on in (("word_wrap", "Word wrap", True), ("collapse_spaces", "Remove extra spaces", False),
                               ("join_paragraphs", "Re-flow paragraphs", False),
                               ("skip_blank_lines", "Skip blank lines", True),
                               ("interpret_ansi", "Interpret ANSI (terminal mode)", False)):
            self.opts[name] = tk.BooleanVar(value=on)
            ttk.Checkbutton(line, text=text, variable=self.opts[name], command=self._prepare).pack(side="left", padx=(0, 12))
        line = row(f, side="bottom")
        ttk.Button(line, text="Transmit", style="Go.TButton", command=self._send_file).pack(side="left")
        ttk.Button(line, text="Cancel file", style="Stop.TButton", command=self._cancel_file).pack(side="left", padx=6)
        self.progress = ttk.Progressbar(line, maximum=1000)
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress_label = ttk.Label(line, text="", width=34, anchor="e")
        self.progress_label.pack(side="left", padx=6)
        line = row(f, side="bottom")
        ttk.Button(line, text="<", width=3, command=lambda: self._turn_page(-1)).pack(side="left")
        self.preview = text_box(line, width=40, height=2, wrap="none")
        self.preview.pack(side="left", padx=6)
        read_only(self.preview)
        ttk.Button(line, text=">", width=3, command=lambda: self._turn_page(1)).pack(side="left")
        self.page_label = ttk.Label(line, text="", style="Dim.TLabel", wraplength=420, justify="left")
        self.page_label.pack(side="left", padx=8)
        self.source = text_box(f, height=5, wrap="none", undo=True)
        self.source.pack(fill="both", expand=True)
        self.source.bind("<KeyRelease>", self._prepare)
        self._raw = None

    def _settings_tab(self, f):
        s = self.settings
        self.rows = tk.StringVar(value=str(s["host_rows"]))
        self.bbs_enc = tk.StringVar(value=s["encoding"])
        self.bbs_end = tk.StringVar(value=LINE_ENDINGS[s["line_ending"]] if s["line_ending"] in LINE_ENDINGS
                                    else LINE_ENDINGS["pad"])
        self.skip = tk.BooleanVar(value=s["skip_blank"])
        self.mute = tk.BooleanVar(value=s["mute"])
        self.show_bad = tk.BooleanVar(value=bool(s["bad_char"]))
        line = row(f)
        for label, var, values, w in (
                ("Rows announced to the BBS", self.rows, ("2", "24", "25"), 6),
                ("BBS character set", self.bbs_enc, [e for e in ENCODINGS if e != "auto"], 10),
                ("End of row on the ECOTEL", self.bbs_end, list(LINE_ENDINGS.values()), 20)):
            c = labelled(line, label, lambda p, v=var, x=values, n=w: ttk.Combobox(
                p, textvariable=v, values=x, width=n, state="readonly"))
            c.bind("<<ComboboxSelected>>", self._apply_settings)
        for text, var in (("Skip blank rows from the BBS (each costs 4 s at 110 baud)", self.skip),
                          ("Ignore the microphone while transmitting (turn off to hear our own tones)", self.mute),
                          ("Show '?' for characters with a parity error (otherwise they are dropped)", self.show_bad)):
            ttk.Checkbutton(f, text=text, variable=var, command=self._apply_settings).pack(anchor="w", pady=2)
        ttk.Label(f, style="Dim.TLabel", wraplength=800, justify="left", text=(
            "The terminal is always 40 columns wide and the display above shows the two rows at the cursor. "
            "Most BBS programs misbehave if told the screen has only 2 rows, so 24 are announced by default. "
            "How the ECOTEL reacts to CR and LF has not been verified: 'pad with spaces' relies only on its "
            "wrapping after 40 characters.\n\nSettings are saved when the program closes.")).pack(anchor="w", pady=10)

    # -- actions --------------------------------------------------------------------

    def _toggle_rx(self):
        rx = self.link.rx
        if rx.running:
            rx.stop()
            self._status("Reception stopped.")
        else:
            try:
                rx.start()
                self._status(f"Receiving from {rx.device} at {rx.rate} Hz.")
            except AudioError as exc:
                self._status(str(exc))

    def _toggle_pause(self):
        tx = self.link.tx
        tx.resume() if tx.paused else tx.pause()

    def _clear_screen(self):
        self.session.terminal.reset()
        self.session.feed.reset()

    def _send_line(self):
        text = self.entry.get()
        if not text:
            return
        try:
            self.session.send_to_ecotel(text)
            self.entry.delete(0, "end")
            self._log("tx", text)
        except (ValueError, RuntimeError) as exc:
            self._status(str(exc))

    def _log(self, side, text):
        if side != self._log_side or side == "tx":
            if self.log.index("end-1c") != "1.0":
                append(self.log, "\n")
            self._log_side = side
        append(self.log, text.replace("\r\n", "\n").replace("\r", "\n"), side)

    def _pick_host(self, _e):
        host, _, port = self.host.get().rpartition(":")
        self.host.set(host)
        self.port.set(port)

    def _toggle_bbs(self):
        t = self.session.telnet
        if t.busy:
            t.disconnect()
            return
        try:
            t.connect(self.host.get(), int(self.port.get()))
            self._status(f"Connecting to {self.host.get()}…")
        except (ValueError, RuntimeError) as exc:
            self._status(str(exc))

    def _toggle_phone(self):
        client = self.phone.client
        if client.running:
            client.stop()
            self.phone.registration = "Off"
            return
        try:
            values = {k: v.get() for k, v in self.sip.items()}
            values["local_port"] = int(values["local_port"] or 0)
            client.start(Account(**values))
            self.phone.registration = "Registering..." if values["server"].strip() else \
                f"Direct calls: reachable at sip:{client.local_ip}:{client.local_port}"
        except (SipError, ValueError, OverflowError) as exc:
            self._status(f"SIP: {exc}")

    def _call_or_answer(self):
        try:
            call = self.phone.call
            if call and call.state == INCOMING:
                self.phone.client.answer()
            elif not call:
                self.phone.client.dial(self.number.get())
        except (SipError, AudioError) as exc:
            self._status(f"SIP: {exc}")

    def _show_phone(self):
        phone, client, call = self.phone, self.phone.client, self.phone.call
        state = call.state if call else ""
        self.sip_button.configure(text="Disconnect phone" if client.running else "Connect phone",
                                  style="Stop.TButton" if client.running else "Go.TButton")
        self.sip_reg.configure(text=phone.registration)
        self.call_button.configure(text="Answer" if state == INCOMING else "Call",
                                   state="normal" if client.running and state in ("", INCOMING) else "disabled")
        self.hang_button.configure(text="Reject" if state == INCOMING else "Hang up",
                                   state="normal" if call else "disabled")
        text = phone.status if client.running else ""
        if state == CONNECTED:
            t, d = int(time.monotonic() - call.started), call.rtp.depacketizer
            text += f"   {t // 60}:{t % 60:02d}   packets lost {d.lost}/{d.received + d.lost}"
        self.call_label.configure(text=text)
        if state == INCOMING and time.monotonic() - self._rang > 3:
            self._rang = time.monotonic()
            self.root.bell()
        self.sip_lamp.set(GLOW if state == CONNECTED else AMBER if call else
                          "#3f7d4e" if client.registered or (client.running and not client.account.server) else OFF,
                          {"": "Phone ready" if client.registered or (client.running and not client.account.server)
                           else "Phone not registered" if client.running else "Phone off",
                           CONNECTED: "In call", INCOMING: "INCOMING CALL"}.get(state, "Calling"))

    def _bbs_options(self):
        self.session.bbs_to_ecotel = self.fwd.get()
        self.session.ecotel_to_bbs = self.back.get()
        self.session.line_mode = self.line_mode.get()

    def _key(self, e):
        if e.state & 4 and e.keysym.lower() == "v":
            try:
                text = self.root.clipboard_get().replace("\r\n", "\r").replace("\n", "\r")
            except tk.TclError:
                text = ""
        else:
            text = KEYS.get(e.keysym) or e.char
        if text and self.session.telnet.connected:
            self.session.type_to_host(text)
        return "break"

    def _open_file(self):
        path = filedialog.askopenfilename(filetypes=[("Text", "*.txt *.asc *.nfo *.ans *.diz"), ("All files", "*.*")])
        if path:
            self.load_file(path)

    def load_file(self, path):
        try:
            if Path(path).stat().st_size > 2_000_000:
                raise ValueError("The file is larger than 2 MB (over two days at 110 baud).")
            self._raw = (Path(path).read_bytes(), Path(path).name)
        except (OSError, ValueError) as exc:
            self._status(f"Cannot open file: {exc}")
            return
        ansi = path.lower().endswith(".ans")
        self.mode.set("Terminal (exact)" if ansi else "Text document")
        self.opts["interpret_ansi"].set(ansi)
        self._reload()

    def _reload(self, _e=None):
        if self._raw:
            text, used = decode_bytes(self._raw[0], self.encoding.get(), self._raw[1])
            self._loaded = text
            self.source.delete("1.0", "end")
            self.source.insert("1.0", text.replace("\r\n", "\n"))
            self._shown_text = self.source.get("1.0", "end-1c")
            self.file_label.configure(text=f"{self._raw[1]} - {len(text)} characters, {used}")
        self._prepare()

    def _source_text(self):
        """The file exactly as read, unless it was edited in the window."""
        text = self.source.get("1.0", "end-1c")
        if self._raw and text == getattr(self, "_shown_text", None):
            return self._loaded
        return text.replace("\n", "\r\n")

    def _prepare(self, _e=None):
        ending = {v: k for k, v in LINE_ENDINGS.items()}[self.ending.get()]
        opt = PrepOptions(document_mode=self.mode.get() == "Text document", line_ending=ending,
                          **{k: v.get() for k, v in self.opts.items()})
        done = prepare(self._source_text(), opt)
        self._prepared = done.text
        self._pages = preview_pages(done.text)
        self._page = min(self._page, len(self._pages) - 1)
        secs = len(done.text) / self.link.config.chars_per_second
        self._note = f"{len(done.text)} characters, about {secs / 60:.1f} min. " + " ".join(done.notes)
        self._turn_page(0)

    def _turn_page(self, step):
        self._page = max(0, min(len(self._pages) - 1, self._page + step))
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", "\n".join(self._pages[self._page]))
        self.page_label.configure(text=f"Screen {self._page + 1} of {len(self._pages)}. {getattr(self, '_note', '')}")

    def _send_file(self):
        self._prepare()
        if not self._prepared:
            self._status("Nothing to send.")
            return
        try:
            self._file_job = self.session.send_to_ecotel(
                self._prepared, "file", show=False, page_chars=80, page_pause_ms=max(0.0, float(self.page_pause.get())))
        except (ValueError, RuntimeError) as exc:
            self._status(str(exc))

    def _cancel_file(self):
        if self._file_job:
            self.link.tx.cancel(self._file_job)
            if self.link.tx.paused:
                self.link.tx.resume()

    def _apply_settings(self, _e=None):
        ses = self.session
        ses.feed.line_ending = {v: k for k, v in LINE_ENDINGS.items()}[self.bbs_end.get()]
        ses.feed.skip_blank = self.skip.get()
        self.link.mute_rx_during_tx = self.mute.get()
        ses.bad_char = "?" if self.show_bad.get() else ""
        if self.bbs_enc.get() != ses.encoding:
            ses.set_encoding(self.bbs_enc.get())
        if int(self.rows.get()) != ses.terminal.rows:
            ses.set_host_rows(int(self.rows.get()))

    def _adopt(self, config):
        self.modem.show(config)
        self._configure(config)

    def _configure(self, config):
        self.link.configure(config)
        self._prepare()
        self._status(f"Line: {config.baud:g} baud {config.framing}, {config.mark_hz:g}/{config.space_hz:g} Hz.")

    def _devices(self, input_label, output_label):
        try:
            self.link.set_devices(input_label, output_label)
            self._status("Audio devices changed.")
        except AudioError as exc:
            self._status(str(exc))

    # -- events -----------------------------------------------------------------------

    def _handle(self, kind, payload):
        received = self.session.handle(kind, payload)
        if received:
            self._log("rx", received)
        elif kind == "telnet-connected":
            self._status(f"Connected to {payload}.")
            hosts = [payload] + [h for h in self.settings["hosts"] if h != payload]
            self.settings["hosts"] = self.host_box["values"] = hosts[:15]
        elif kind == "telnet-closed":
            self._status(payload)
        elif kind == "sip-log":
            append(self.sip_log, payload.replace("\r", "").rstrip() + "\n", limit_lines=2000)
        elif kind == "sip-call":
            self._status(payload[2])
        elif kind in ("error", "warning", "status"):
            self._status(payload)
            self.diag.note(payload)

    def _tick(self):
        self.session.tick()
        self._draw()
        lamps(self.link, self.rx_lamp, self.tx_lamp)
        self._show_phone()
        t = self.session.telnet
        self.bbs_lamp.set(GLOW if t.connected else AMBER if t.busy else OFF,
                          "BBS online" if t.connected else "BBS connecting" if t.busy else "BBS offline")
        self.connect.configure(text="Disconnect" if t.busy else "Connect",
                               style="Stop.TButton" if t.busy else "Go.TButton")
        self.listen.configure(text="Stop receiving" if self.link.rx.running else "Start receiving",
                              style="Stop.TButton" if self.link.rx.running else "Go.TButton")
        tx = self.link.tx
        self.pause.configure(text="Resume TX" if tx.paused else "Pause TX")
        n = tx.pending_chars
        self.queue_label.configure(
            text=f"{n} characters to send, {time.strftime('%M:%S', time.gmtime(n / self.link.config.chars_per_second))}"
            if n else "")
        self._show_file_progress()
        self.diag.refresh()

    def _show_file_progress(self):
        job = self._file_job
        if not job:
            return
        self.progress["value"] = 1000 * job.sent / job.total
        left = int(job.seconds_left(self.link.config))
        text = f"{job.sent}/{job.total} {job.state}"
        if job.state not in (DONE, CANCELLED, FAILED):
            text += f", {left // 60}:{left % 60:02d} left"
        self.progress_label.configure(text=text)

    def _draw(self):
        term = self.session.terminal
        lines, row_ = term.viewport(2)
        state = (term.lines(), term.row, term.col, term.cursor_visible)
        if state == self._screen_cache:
            return
        self._screen_cache = state
        self._paint(self.lcd, lines, row_, term.col, term.cursor_visible)
        self._paint(self.screen, state[0], term.row, term.col, term.cursor_visible)
        self.screen.see(f"{term.row + 1}.0")

    @staticmethod
    def _paint(widget, lines, row_, col, cursor):
        widget.delete("1.0", "end")
        widget.insert("1.0", "\n".join(lines))
        if cursor:
            widget.tag_add("cursor", f"{row_ + 1}.{col}")

    def _status(self, text):
        self.status.configure(text=text)

    def close(self):
        ses, s = self.session, self.settings
        s.data.update(modem=self.link.config.to_dict(), input=self.audio.input.get(), output=self.audio.output.get(),
                      host=self.host.get(), port=self.port.get(), host_rows=ses.terminal.rows, encoding=ses.encoding,
                      line_ending=ses.feed.line_ending, skip_blank=ses.feed.skip_blank, line_mode=ses.line_mode,
                      mute=self.link.mute_rx_during_tx, bad_char=ses.bad_char)
        s.data.update(sip={k: v.get() for k, v in self.sip.items() if k != "password"},
                      sip_password=seal(self.sip["password"].get()), sip_auto=self.phone.auto_answer,
                      sip_route=self.phone.route, sip_online=self.phone.client.running)
        s.save()
        self.pump.stop()
        ses.close()
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()
