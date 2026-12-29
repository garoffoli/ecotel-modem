"""Telnet: protocol state machine (testable without sockets) and TCP connection."""
from __future__ import annotations

import select
import socket
import threading

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
NOP, AYT, BRK, IP = 241, 246, 243, 244
BINARY, ECHO, SGA, TTYPE, NAWS = 0, 1, 3, 24, 31


class TelnetProtocol:
    """Bytes in, data out.  Replies are passed to ``send``.

    Each option is answered only when its state changes (RFC 1143), so two
    polite programs can never fall into an endless WILL/DO exchange.
    """

    LOCAL = {BINARY, SGA, TTYPE, NAWS}   # what we are able to do
    REMOTE = {BINARY, SGA, ECHO}         # what we let the server do

    def __init__(self, send, cols=40, rows=24, terminal="ANSI"):
        self._send = send
        self.cols, self.rows, self.terminal = cols, rows, terminal
        self.local: set[int] = set()
        self.remote: set[int] = set()
        self._state = "data"
        self._command = 0
        self._sub = bytearray()
        self._after_cr = False

    @property
    def server_echoes(self) -> bool:
        return ECHO in self.remote

    def receive(self, data: bytes) -> bytes:
        out = bytearray()
        for b in data:
            if self._state == "data":
                if b == IAC:
                    self._state = "iac"
                else:
                    self._data(b, out)
            elif self._state == "iac":
                self._state = "data"
                if b == IAC:
                    self._data(IAC, out)
                elif b in (WILL, WONT, DO, DONT):
                    self._command, self._state = b, "option"
                elif b == SB:
                    self._sub.clear()
                    self._state = "sub"
                elif b == AYT:
                    self._send(b"\r\n[Yes]\r\n")
            elif self._state == "option":
                self._state = "data"
                self._negotiate(self._command, b)
            elif self._state == "sub":
                if b == IAC:
                    self._state = "sub-iac"
                elif len(self._sub) < 1024:
                    self._sub.append(b)
            elif self._state == "sub-iac":
                if b == SE:
                    self._state = "data"
                    self._subnegotiation(bytes(self._sub))
                else:
                    self._state = "sub"
                    if b == IAC and len(self._sub) < 1024:
                        self._sub.append(b)
        return bytes(out)

    def _data(self, b, out):
        # NVT rule: a bare carriage return travels as CR NUL.
        if not (self._after_cr and b == 0 and BINARY not in self.remote):
            out.append(b)
        self._after_cr = b == 13

    def _negotiate(self, command, option):
        if command == WILL and option not in self.remote:
            if option in self.REMOTE:
                self.remote.add(option)
                self._reply(DO, option)
            else:
                self._reply(DONT, option)
        elif command == WONT and option in self.remote:
            self.remote.discard(option)
            self._reply(DONT, option)
        elif command == DO and option not in self.local:
            if option in self.LOCAL:
                self.local.add(option)
                self._reply(WILL, option)
                if option == NAWS:
                    self.send_window_size()
            else:
                self._reply(WONT, option)
        elif command == DONT and option in self.local:
            self.local.discard(option)
            self._reply(WONT, option)

    def _reply(self, command, option):
        self._send(bytes((IAC, command, option)))

    def _subnegotiation(self, body):
        if body[:2] == bytes((TTYPE, 1)):
            self._send(bytes((IAC, SB, TTYPE, 0)) + self.terminal.encode("ascii") + bytes((IAC, SE)))

    def send_window_size(self):
        if NAWS in self.local:
            size = self.cols.to_bytes(2, "big") + self.rows.to_bytes(2, "big")
            self._send(bytes((IAC, SB, NAWS)) + size.replace(b"\xff", b"\xff\xff") + bytes((IAC, SE)))

    def encode(self, data: bytes) -> bytes:
        """User data to wire format.  Enter is a bare CR in ``data``."""
        data = data.replace(b"\xff", b"\xff\xff")
        return data if BINARY in self.local else data.replace(b"\r", b"\r\n")


class TelnetClient:
    """TCP connection.  ``on_event(kind, payload)`` comes from the reader thread:
    ``connected`` (peer), ``data`` (bytes), ``closed`` (reason)."""

    def __init__(self, on_event, cols=40, rows=24):
        self._event = on_event
        self.cols, self.rows = cols, rows
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self.protocol = TelnetProtocol(self._raw, cols, rows)

    @property
    def connected(self) -> bool:
        return self._sock is not None

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def connect(self, host: str, port: int = 23, timeout: float = 15) -> None:
        host = host.strip()
        if not host:
            raise ValueError("Enter a host name.")
        if not 1 <= int(port) <= 65535:
            raise ValueError("Port must be 1-65535.")
        if self.busy:
            raise RuntimeError("Already connected or connecting.")
        self._cancel = threading.Event()
        self.protocol = TelnetProtocol(self._raw, self.cols, self.rows)
        self._thread = threading.Thread(target=self._run, args=(host, int(port), timeout, self._cancel),
                                        name="telnet", daemon=True)
        self._thread.start()

    def disconnect(self) -> None:
        self._cancel.set()
        with self._lock:
            if self._sock:
                try:
                    self._sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # already closed by the other side

    def send(self, data: bytes) -> bool:
        return self._raw(self.protocol.encode(data))

    def _raw(self, data: bytes) -> bool:
        with self._lock:
            if not self._sock:
                return False
            try:
                self._sock.sendall(data)
                return True
            except OSError:
                return False  # the reader thread reports the disconnection

    def _run(self, host, port, timeout, cancel):
        reason = "Connection closed by the remote system."
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as exc:
            self._event("closed", f"Cannot connect to {host}:{port}: {exc}")
            return
        try:
            if cancel.is_set():
                reason = "Cancelled."
                return
            sock.settimeout(None)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            with self._lock:
                self._sock = sock
            self._event("connected", f"{host}:{port}")
            while not cancel.is_set():
                # Windows does not wake a blocked recv() when we disconnect.
                if not select.select([sock], [], [], 0.2)[0]:
                    continue
                data = sock.recv(4096)
                if not data:
                    break
                clean = self.protocol.receive(data)
                if clean:
                    self._event("data", clean)
        except OSError as exc:
            reason = f"Connection lost: {exc}"
        finally:
            with self._lock:
                self._sock = None
            sock.close()
            self._event("closed", "Disconnected." if cancel.is_set() else reason)
