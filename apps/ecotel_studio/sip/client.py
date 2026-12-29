"""SIP user agent: registration, outgoing and incoming calls (RFC 3261, UDP or TCP)."""
from __future__ import annotations

import random
import re
import socket
import threading
import time
from dataclasses import dataclass, field

from .message import (CODECS, Message, SipError, authorization, build_sdp, caller_name, host_port, normalise_target,
                      param, parse_sdp, token, uri_of)
from .rtp import RtpSession

T1, T2, TIMEOUT = 0.5, 4.0, 32.0
AGENT = "ECOTEL-Modem-Studio"
ALLOW = "INVITE, ACK, CANCEL, BYE, OPTIONS, UPDATE"
FAILURES = {400: "the server did not understand the call", 401: "wrong user name or password",
            403: "the server refused the call", 404: "number not found", 407: "wrong user name or password",
            408: "no answer", 480: "not available", 486: "busy", 487: "cancelled", 488: "no common voice codec",
            503: "service unavailable", 600: "busy", 603: "declined"}

# Call states
IDLE, CALLING, RINGING, INCOMING, CONNECTED = "idle", "calling", "ringing", "incoming", "connected"


@dataclass
class Account:
    server: str = ""        # empty: no registration, direct calls only
    user: str = ""
    password: str = field(default="", repr=False)
    auth_user: str = ""
    display_name: str = ""
    transport: str = "UDP"
    proxy: str = ""         # optional host[:port] to contact instead of ``server``
    local_port: int = 0

    def __post_init__(self):
        for name in ("server", "user", "auth_user", "display_name", "proxy"):
            value = getattr(self, name).strip()
            if re.search(r'[\s<>"]' if name != "display_name" else r'[\r\n<>"\\]', value):
                raise SipError(f"Invalid characters in {name.replace('_', ' ')}.")
            setattr(self, name, value)
        if self.server and not self.user:
            raise SipError("Enter the user name of the SIP account.")
        if self.transport not in ("UDP", "TCP"):
            raise SipError("Transport must be UDP or TCP.")

    @property
    def domain(self):
        return self.server


@dataclass
class Call:
    outgoing: bool
    call_id: str
    local: str              # From/To header value of our side, with tag
    remote: str             # ... of the other side; gains its tag when known
    target: str             # request URI for messages inside the call
    state: str
    cseq: int = 1
    remote_cseq: int = 0
    routes: list = field(default_factory=list)
    invite: Message | None = None
    answer: Message | None = None   # last response sent to their INVITE
    ack: bytes = b""                # our ACK, repeated if the 200 is repeated
    auth_tries: int = 0
    provisional: bool = False
    cancelled: bool = False
    rtp: RtpSession | None = None
    sdp_session: int = field(default_factory=lambda: random.getrandbits(31))
    sdp_version: int = 1
    peer: tuple | None = None
    on_hold: bool = False
    started: float = 0.0

    @property
    def name(self):
        return caller_name(self.remote)


@dataclass
class _Pending:
    """A request waiting for its final response, or a response waiting for ACK."""
    data: bytes
    peer: tuple
    next_at: float
    interval: float
    give_up: float
    on_timeout: object
    repeat: bool = True


class SipClient:
    """``on_event(kind, payload)`` comes from the network thread:

    ``registration`` (bool or None, text), ``call`` (state, Call, text) and
    ``log`` (text).  One call at a time; a second caller hears "busy".
    """

    MEDIA_TIMEOUT = 60.0

    def __init__(self, on_event):
        self._event = on_event
        self._lock = threading.RLock()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.account = Account()
        self.call: Call | None = None
        self.registered = False
        self._pending: dict[str, _Pending] = {}
        self._reg_at: float | None = None
        self._stream = b""
        self._refused = None  # (INVITE, peer) of the last failed call, to repeat its ACK

    # -- life cycle --------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, account: Account) -> None:
        """Open the network; register if the account has a server."""
        self.stop()
        host = account.proxy or account.server
        peer = None
        if host:
            name, port = host_port("sip:" + host)
            try:
                found = socket.getaddrinfo(name, port, socket.AF_INET, socket.SOCK_DGRAM)
            except OSError as exc:
                raise SipError(f"Cannot find the SIP server {name}: {exc}") from exc
            peer = found[0][4]
            self._trusted = {f[4][0] for f in found}
        else:
            self._trusted = set()
        if account.transport == "TCP" and not peer:
            raise SipError("Direct calls without a server use UDP.")
        self.account, self._peer = account, peer
        self._open_socket()
        self._stop.clear()
        self._public = None
        self._reg = {"id": token(), "tag": token(4), "cseq": 0, "tries": 0, "expires": 300}
        self._reg_at = time.monotonic() if account.server else None
        self._ping_at = time.monotonic() + 20
        self._thread = threading.Thread(target=self._run, name="sip", daemon=True)
        self._thread.start()

    def _open_socket(self):
        account, peer = self.account, self._peer
        try:
            if account.transport == "TCP":
                self._sock = socket.create_connection(peer, timeout=10)
                self.local_ip = self._sock.getsockname()[0]
            else:
                self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    self._sock.bind(("0.0.0.0", account.local_port or (0 if peer else 5060)))
                except OSError:
                    if account.local_port:
                        raise
                    self._sock.bind(("0.0.0.0", 0))
                self.local_ip = _own_address(peer)
        except OSError as exc:
            if self._sock:
                self._sock.close()
                self._sock = None
            raise SipError(f"Cannot open the SIP connection: {exc}") from exc
        self._sock.settimeout(0.1)
        self.local_port = self._sock.getsockname()[1]
        self._stream = b""

    def stop(self) -> None:
        if not self.running:
            return
        self.hang_up()
        with self._lock:
            if self.registered:
                self._register(expires=0)
        deadline = time.monotonic() + 1.0
        while self._pending and time.monotonic() < deadline:
            time.sleep(0.02)
        self._stop.set()
        self._thread.join(2)
        self._thread = None
        with self._lock:
            if self.call:
                self._end("The telephone was switched off.")
            self._pending.clear()
            self.registered = False
            self._sock.close()

    # -- user actions ------------------------------------------------------------------------

    def dial(self, text: str) -> Call:
        with self._lock:
            if not self.running:
                raise SipError("Connect the telephone first.")
            if self.call:
                raise SipError("There is already a call.")
            uri = normalise_target(text, self.account.domain)
            host = uri.partition("@")[2] or uri[4:]
            peer = self._peer
            if not self.account.server:
                try:
                    peer = (socket.gethostbyname(host_port(uri)[0]), host_port(uri)[1])
                except OSError as exc:
                    raise SipError(f"Cannot find {host}: {exc}") from exc
                self.local_ip = _own_address(peer)
            call = Call(True, token(), f"{self._identity()};tag={token(4)}", f"<{uri}>", uri, CALLING, peer=peer)
            call.rtp = RtpSession()
            self.call = call
            self._send_invite(call)
        self._notify(call, f"Calling {call.name}")
        return call

    def answer(self) -> None:
        with self._lock:
            call = self.call
            if not call or call.state != INCOMING:
                raise SipError("There is no call to answer.")
            invite = call.invite
            try:
                offer = parse_sdp(invite.body) if invite.body else None
                call.rtp = RtpSession()
                if offer:
                    self._use_media(call, offer)
            except (SipError, OSError) as exc:
                self._respond(call, 488, "Not Acceptable Here")
                self._end(f"Cannot answer: {exc}")
                return
            body = self._sdp(call, offer)
            self._respond(call, 200, "OK", body)
            self._pending["ack:" + call.call_id] = self._timer(
                call.answer.encode(), call.peer, lambda: self._bye("The caller did not confirm the call."), always=True)
            self._connected(call)

    def hang_up(self) -> None:
        """Ends, cancels or rejects whatever call there is."""
        with self._lock:
            call = self.call
            if not call:
                return
            if call.state == CONNECTED:
                self._bye("Call ended.")
            elif call.state == INCOMING:
                self._respond(call, 486, "Busy Here")
                self._end("Call rejected.")
            elif not call.cancelled:
                call.cancelled = True
                if call.provisional:
                    self._send_cancel(call)
                self._notify(call, "Cancelling")

    # -- network thread ---------------------------------------------------------------------------

    def _run(self):
        while not self._stop.is_set():
            try:
                data, source = self._receive()
            except socket.timeout:
                data = b""
            except OSError as exc:
                if self._stop.is_set():
                    return
                data = b""
                if self.account.transport == "TCP":
                    self._reconnect(exc)
                else:
                    time.sleep(0.02)  # Windows reports ICMP errors on the next receive
            with self._lock:
                if data.strip():
                    try:
                        self._incoming(Message.parse(data), source)
                    except (SipError, ValueError, IndexError) as exc:
                        self._event("log", f"Ignored a message from {source[0]}: {exc}")
                self._timers()

    def _receive(self):
        if self.account.transport == "UDP":
            return self._sock.recvfrom(65535)
        while True:
            self._stream = self._stream.lstrip(b"\r\n")
            head, sep, _ = self._stream.partition(b"\r\n\r\n")
            if sep:
                m = re.search(rb"\r\n(?:content-length|l)\s*:\s*(\d+)", head, re.I)
                size = len(head) + 4 + (int(m.group(1)) if m else 0)
                if len(self._stream) >= size:
                    data, self._stream = self._stream[:size], self._stream[size:]
                    return data, self._peer
            if len(self._stream) > 200_000:
                raise OSError("unreadable data from the server")
            data = self._sock.recv(65535)
            if not data:
                raise OSError("the server closed the connection")
            self._stream += data

    def _reconnect(self, exc):
        self._event("log", f"SIP connection lost: {exc}")
        self._set_registered(False, "Connection to the SIP server lost, reconnecting")
        while not self._stop.wait(5):
            try:
                with self._lock:
                    self._sock.close()
                    self._open_socket()
                    self._pending.clear()
                    self._reg_at = time.monotonic()
                return
            except SipError as err:
                self._event("log", str(err))

    def _transmit(self, data: bytes, peer) -> None:
        text = data.partition(b"\r\n\r\n")[0].decode("utf-8", "replace")
        if data.strip():
            shown = re.sub(r'(response|nonce|cnonce|username)="[^"]*"', r'\1="..."', text)
            self._event("log", f">>> {peer[0]}\n{shown}")
        try:
            if self.account.transport == "TCP":
                self._sock.sendall(data)
            else:
                self._sock.sendto(data, peer)
        except OSError as exc:
            self._event("log", f"Cannot send to {peer[0]}: {exc}")

    def _timer(self, data, peer, on_timeout, always=False):
        now = time.monotonic()
        return _Pending(data, peer, now + T1, T1, now + TIMEOUT, on_timeout,
                        always or self.account.transport == "UDP")

    def _timers(self):
        now = time.monotonic()
        for key, p in list(self._pending.items()):
            if now >= p.give_up:
                self._pending.pop(key, None)
                p.on_timeout()
            elif p.repeat and now >= p.next_at:
                self._transmit(p.data, p.peer)
                p.interval = min(p.interval * 2, T2)
                p.next_at = now + p.interval
        if self._reg_at is not None and now >= self._reg_at:
            self._reg_at = None
            self._register()
        if self._peer and now >= self._ping_at:
            self._ping_at = now + 20
            self._transmit(b"\r\n\r\n", self._peer)  # keeps the router's mapping open
        call = self.call
        if call and call.state == CONNECTED and not call.on_hold \
                and now - call.rtp.last_packet > self.MEDIA_TIMEOUT:
            self._bye("No audio from the other side for a minute.")

    # -- building messages ---------------------------------------------------------------------------

    def _identity(self) -> str:
        a = self.account
        name = f'"{a.display_name}" ' if a.display_name else ""
        return f"{name}<sip:{a.user or 'ecotel'}@{a.domain or self.local_ip}>"

    def _contact(self) -> str:
        host, port = self._public or (self.local_ip, self.local_port)
        extra = ";transport=tcp" if self.account.transport == "TCP" else ""
        return f"<sip:{self.account.user or 'ecotel'}@{host}:{port}{extra}>"

    def _request(self, method, uri, sender, to, call_id, cseq, routes=(), extra=(), body=b"", branch=None) -> Message:
        via = f"SIP/2.0/{self.account.transport} {self.local_ip}:{self.local_port};rport;branch={branch or 'z9hG4bK' + token()}"
        headers = [("via", via), ("max-forwards", "70"), ("from", sender), ("to", to), ("call-id", call_id),
                   ("cseq", f"{cseq} {method}")]
        headers += [("route", r) for r in routes]
        headers += [("contact", self._contact()), ("user-agent", AGENT), *extra]
        if body:
            headers.append(("content-type", "application/sdp"))
        return Message(f"{method} {uri} SIP/2.0", headers, body)

    def _reply(self, request, code, reason, peer, tag="", body=b"", extra=()) -> Message:
        headers = [("via", v) for v in request.all("via")]
        first = headers[0][1]
        if peer and re.search(r";\s*rport(?=;|$)", first):
            first = re.sub(r";\s*rport(?=;|$)", f";rport={peer[1]};received={peer[0]}", first)
            headers[0] = ("via", first)
        headers += [("record-route", v) for v in request.all("record-route")]
        to = request.get("to")
        if tag and not param(to, "tag"):
            to += f";tag={tag}"
        headers += [("from", request.get("from")), ("to", to), ("call-id", request.get("call-id")),
                    ("cseq", request.get("cseq"))]
        if request.method in ("INVITE", "UPDATE") and code < 300:
            headers.append(("contact", self._contact()))
        headers += [("allow", ALLOW), ("user-agent", AGENT), *extra]
        if body:
            headers.append(("content-type", "application/sdp"))
        msg = Message(f"SIP/2.0 {code} {reason}", headers, body)
        self._transmit(msg.encode(), peer)
        return msg

    def _sdp(self, call, offer=None, direction=None) -> bytes:
        if offer:
            direction = {"sendonly": "recvonly", "recvonly": "sendonly",
                         "inactive": "inactive"}.get(offer.direction, "sendrecv")
            codecs, refuse = [offer.codec], offer.other_media
        else:
            codecs, refuse, direction = [8, 0], (), direction or "sendrecv"
        body = build_sdp(self.local_ip, call.rtp.port, codecs, call.sdp_session, call.sdp_version, direction, refuse)
        call.sdp_version += 1
        return body

    def _use_media(self, call, sdp):
        if sdp.codec is None:
            raise SipError("the other side offers no uncompressed codec (G.711)")
        call.on_hold = sdp.direction in ("sendonly", "inactive") or sdp.host == "0.0.0.0" or sdp.port == 0
        call.rtp.sending = not call.on_hold
        if sdp.port and sdp.host != "0.0.0.0":
            call.rtp.start(socket.gethostbyname(sdp.host), sdp.port, sdp.codec)
        call.rtp.last_packet = time.monotonic()
        self._event("log", f"Call audio: {CODECS[sdp.codec]} with {sdp.host}:{sdp.port}"
                           + (", on hold" if call.on_hold else ""))

    # -- registration ----------------------------------------------------------------------------------

    def _register(self, expires=None, auth=()):
        reg, a = self._reg, self.account
        reg["cseq"] += 1
        reg["wanted"] = reg["expires"] if expires is None else expires
        msg = self._request("REGISTER", f"sip:{a.domain}", f"{self._identity()};tag={reg['tag']}", self._identity(),
                            reg["id"], reg["cseq"], extra=[("expires", str(reg["wanted"])), *auth])
        self._pending["reg"] = self._timer(msg.encode(), self._peer,
                                           lambda: self._register_failed("the SIP server does not answer"))
        self._transmit(msg.encode(), self._peer)

    def _register_failed(self, why, retry=30.0):
        self._set_registered(False, f"Not registered: {why}")
        self._reg_at = time.monotonic() + retry if retry else None

    def _set_registered(self, ok, text):
        self.registered = ok
        self._event("registration", (ok, text))

    def _on_register(self, msg):
        reg = self._reg
        if msg.cseq != reg["cseq"] or msg.status < 200:
            return
        self._pending.pop("reg", None)
        code = msg.status
        moved = self._learn_address(msg)
        if code in (401, 407) and reg["tries"] < 2:
            reg["tries"] += 1
            try:
                self._register(reg["wanted"], self._authorize(msg, "REGISTER", f"sip:{self.account.domain}"))
            except SipError as exc:
                self._register_failed(str(exc), None)
            return
        reg["tries"] = 0
        if code == 423 and msg.get("min-expires").isdigit():
            reg["expires"] = int(msg.get("min-expires"))
            self._reg_at = time.monotonic()
        elif code < 300:
            if reg["wanted"] == 0:
                self.registered = False
                return
            granted = [param(c, "expires") for c in msg.addresses("contact")
                       if uri_of(c).split(";")[0] == uri_of(self._contact()).split(";")[0]]
            seconds = next((int(g) for g in granted if g.isdigit()),
                           int(msg.get("expires")) if msg.get("expires").isdigit() else reg["wanted"])
            # Behind a router the first registration teaches us our public address.
            self._reg_at = time.monotonic() + (0.1 if moved else max(10, seconds * 0.5))
            self._set_registered(True, f"Registered as {self.account.user}@{self.account.domain}")
        elif code in (401, 403, 404, 407):
            self._register_failed(FAILURES[code if code != 403 else 401] if code != 404 else "unknown account", None)
        else:
            self._register_failed(msg.reason)

    def _learn_address(self, msg) -> bool:
        via = msg.get("via")
        host, port = param(via, "received"), param(via, "rport")
        seen = (host or self.local_ip, int(port) if port.isdigit() else self.local_port)
        if seen == (self._public or (self.local_ip, self.local_port)):
            return False
        self._public = seen
        return self.account.transport == "UDP"

    def _authorize(self, msg, method, uri):
        kind = "www-authenticate" if msg.status == 401 else "proxy-authenticate"
        a = self.account
        value = authorization(msg.all(kind), method, uri, a.auth_user or a.user, a.password)
        return [("authorization" if msg.status == 401 else "proxy-authorization", value)]

    # -- dispatch ------------------------------------------------------------------------------------------

    def _incoming(self, msg, source):
        self._event("log", f"<<< {source[0]}\n" + msg.start)
        if msg.is_request:
            self._on_request(msg, source)
        elif msg.method == "REGISTER":
            if msg.get("call-id") == self._reg["id"]:
                self._on_register(msg)
        elif msg.method == "INVITE":
            self._on_invite_response(msg)
        elif msg.status >= 200:
            self._pending.pop(msg.branch, None)

    # -- outgoing call -----------------------------------------------------------------------------------------

    def _send_invite(self, call, auth=()):
        msg = self._request("INVITE", call.target, call.local, call.remote, call.call_id, call.cseq,
                            extra=[("allow", ALLOW), *auth], body=self._sdp(call))
        call.invite, call.provisional = msg, False
        self._pending["invite"] = self._timer(msg.encode(), call.peer, lambda: self._invite_timeout(call))
        self._transmit(msg.encode(), call.peer)

    def _invite_timeout(self, call):
        if self.call is call:
            if call.provisional and not call.cancelled:
                call.cancelled = True
                self._send_cancel(call)
            self._end("No answer from the SIP server." if not call.provisional else "No answer.")

    def _send_cancel(self, call):
        m = call.invite
        cancel = Message(f"CANCEL {call.target} SIP/2.0",
                         [("via", m.get("via")), ("max-forwards", "70"), ("from", m.get("from")), ("to", m.get("to")),
                          ("call-id", call.call_id), ("cseq", f"{m.cseq} CANCEL")] +
                         [("route", r) for r in m.all("route")])
        self._pending[m.branch] = self._timer(cancel.encode(), call.peer, lambda: self._end("Cancelled."))
        self._transmit(cancel.encode(), call.peer)
        if "invite" in self._pending:
            self._pending["invite"].give_up = time.monotonic() + TIMEOUT

    def _ack_failure(self, invite, msg, peer):
        """ACK for a non-2xx answer belongs to the INVITE's own transaction."""
        ack = Message(invite.start.replace("INVITE", "ACK", 1),
                      [("via", invite.get("via")), ("max-forwards", "70"), ("from", invite.get("from")),
                       ("to", msg.get("to")), ("call-id", invite.get("call-id")), ("cseq", f"{msg.cseq} ACK")] +
                      [("route", r) for r in invite.all("route")])
        self._transmit(ack.encode(), peer)

    def _on_invite_response(self, msg):
        call = self.call
        if not call or not call.outgoing or msg.get("call-id") != call.call_id:
            if 200 <= msg.status < 300:
                self._drop_stray(msg)
            elif msg.status >= 300 and self._refused and self._refused[0].get("call-id") == msg.get("call-id"):
                self._ack_failure(self._refused[0], msg, self._refused[1])
            return
        if msg.cseq != call.invite.cseq:
            return
        code = msg.status
        if call.state == CONNECTED:
            if code < 200:
                return
            if param(msg.get("to"), "tag") == param(call.remote, "tag"):
                self._transmit(call.ack, call.peer)  # our ACK was lost
            else:
                self._drop_stray(msg)               # a second telephone answered too
            return
        if code < 200:
            call.provisional = True
            p = self._pending.get("invite")
            if p:
                p.repeat, p.give_up = False, time.monotonic() + 180
            if call.cancelled:
                self._send_cancel(call)
            elif code >= 180 and call.state == CALLING:
                call.state = RINGING
                self._notify(call, f"{call.name} is ringing")
            return
        self._pending.pop("invite", None)
        if code < 300:
            self._on_answered(call, msg)
            return
        self._ack_failure(call.invite, msg, call.peer)
        self._refused = (call.invite, call.peer)
        if code in (401, 407) and call.auth_tries < 2 and not call.cancelled:
            call.auth_tries += 1
            call.cseq += 1
            try:
                self._send_invite(call, self._authorize(msg, "INVITE", call.target))
            except SipError as exc:
                self._end(str(exc))
            return
        self._end("Cancelled." if call.cancelled else f"Call failed: {FAILURES.get(code, msg.reason)}.")

    def _on_answered(self, call, msg):
        call.remote = msg.get("to")
        if msg.get("contact"):
            call.target = uri_of(msg.addresses("contact")[0])
        call.routes = list(reversed(msg.addresses("record-route")))
        ack = self._request("ACK", call.target, call.local, call.remote, call.call_id, call.cseq, call.routes)
        call.ack = ack.encode()
        self._transmit(call.ack, call.peer)
        if call.cancelled:
            self._bye("Cancelled.")
            return
        try:
            self._use_media(call, parse_sdp(msg.body))
        except (SipError, OSError) as exc:
            self._bye(f"Call ended: {exc}.")
            return
        self._connected(call)

    def _drop_stray(self, msg):
        """A call we no longer want was answered: confirm it, then end it."""
        target = uri_of(msg.addresses("contact")[0]) if msg.get("contact") else uri_of(msg.get("to"))
        routes = list(reversed(msg.addresses("record-route")))
        peer = self._peer or (socket.gethostbyname(host_port(target)[0]), host_port(target)[1])
        for method, n in (("ACK", msg.cseq), ("BYE", msg.cseq + 1)):
            m = self._request(method, target, msg.get("from"), msg.get("to"), msg.get("call-id"), n, routes)
            self._transmit(m.encode(), peer)

    # -- requests from outside -----------------------------------------------------------------------------------

    def _on_request(self, msg, source):
        call = self.call if self.call and self.call.call_id == msg.get("call-id") else None
        method = msg.method
        if method == "ACK":
            if call and self._pending.pop("ack:" + call.call_id, None) and msg.body and not call.invite.body:
                try:
                    self._use_media(call, parse_sdp(msg.body))  # the offer was in our 200
                except (SipError, OSError) as exc:
                    self._bye(f"Call ended: {exc}.")
            return
        if call:
            self._in_call(call, msg, source, method)
        elif method == "OPTIONS":
            self._reply(msg, 200, "OK", source, token(4))
        elif method == "INVITE" and not param(msg.get("to"), "tag"):
            self._on_new_call(msg, source)
        elif method in ("BYE", "CANCEL", "INVITE", "UPDATE"):
            self._reply(msg, 481, "Call/Transaction Does Not Exist", source, token(4))
        else:
            self._reply(msg, 405, "Method Not Allowed", source, token(4))

    def _on_new_call(self, msg, source):
        if self.account.server and source[0] not in self._trusted:
            # Internet scanners ring every open SIP port they find.
            self._event("log", f"Ignored a call from {source[0]}, which is not the account's server.")
            return
        if self.call:
            self._reply(msg, 486, "Busy Here", source, token(4))
            return
        target = uri_of(msg.addresses("contact")[0]) if msg.get("contact") else uri_of(msg.get("from"))
        call = Call(False, msg.get("call-id"), f"{msg.get('to')};tag={token(4)}", msg.get("from"), target, INCOMING,
                    cseq=0, remote_cseq=msg.cseq, routes=msg.addresses("record-route"), invite=msg, peer=source)
        if msg.body:
            try:
                ok = parse_sdp(msg.body).codec is not None
            except SipError:
                ok = False
            if not ok:
                self._reply(msg, 488, "Not Acceptable Here", source, token(4))
                self._event("log", "Refused a call without G.711 audio.")
                return
        self.call = call
        self._respond(call, 180, "Ringing")
        self._notify(call, f"Incoming call from {call.name}")

    def _respond(self, call, code, reason, body=b""):
        call.answer = self._reply(call.invite, code, reason, call.peer, param(call.local, "tag"), body)

    def _in_call(self, call, msg, source, method):
        if method == "INVITE" and call.invite.is_request and not call.outgoing and msg.cseq == call.invite.cseq:
            self._transmit(call.answer.encode(), source)  # repeated INVITE: repeat the answer
            return
        if method == "CANCEL":
            self._reply(msg, 200, "OK", source, param(call.local, "tag"))
            if call.state == INCOMING:
                self._respond(call, 487, "Request Terminated")
                self._end("The caller hung up.")
            return
        if param(msg.get("from"), "tag") != param(call.remote, "tag"):
            self._reply(msg, 481, "Call/Transaction Does Not Exist", source)
            return
        if method == "BYE":
            self._reply(msg, 200, "OK", source)
            self._end("The other side hung up.")
        elif method in ("INVITE", "UPDATE") and call.state == CONNECTED:
            self._renegotiate(call, msg, source, method)
        elif method in ("OPTIONS", "UPDATE"):
            self._reply(msg, 200, "OK", source)
        elif method == "INVITE":
            self._reply(msg, 491, "Request Pending", source)
        else:
            self._reply(msg, 405, "Method Not Allowed", source)

    def _renegotiate(self, call, msg, source, method):
        """Hold, resume, or a change of audio address during the call."""
        body = b""
        if msg.body:
            try:
                offer = parse_sdp(msg.body)
                self._use_media(call, offer)
                body = self._sdp(call, offer)
            except (SipError, OSError):
                self._reply(msg, 488, "Not Acceptable Here", source)
                return
        elif method == "INVITE":
            body = self._sdp(call)
        if msg.get("contact"):
            call.target = uri_of(msg.addresses("contact")[0])
        reply = self._reply(msg, 200, "OK", source, body=body)
        if method == "INVITE":
            self._pending["ack:" + call.call_id] = self._timer(
                reply.encode(), source, lambda: self._bye("The connection was lost."), always=True)
        self._notify(call, "On hold" if call.on_hold else f"Connected with {call.name}")

    # -- end of a call ----------------------------------------------------------------------------------------------

    def _bye(self, text):
        call = self.call
        if not call:
            return
        self._pending.pop("ack:" + call.call_id, None)
        call.cseq += 1
        msg = self._request("BYE", call.target, call.local, call.remote, call.call_id, call.cseq, call.routes)
        self._pending[msg.branch] = self._timer(msg.encode(), call.peer, lambda: None)
        self._transmit(msg.encode(), call.peer)
        self._end(text)

    def _connected(self, call):
        call.state, call.started = CONNECTED, time.monotonic()
        self._notify(call, f"Connected with {call.name}")

    def _end(self, text):
        call, self.call = self.call, None
        if not call:
            return
        self._pending.pop("invite", None)
        self._pending.pop("ack:" + call.call_id, None)
        call.state = IDLE
        if call.rtp:
            call.rtp.close()
        self._notify(call, text)

    def _notify(self, call, text):
        self._event("call", (call.state, call, text))


def _own_address(peer) -> str:
    """Address of the network interface that leads to ``peer``."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(peer or ("192.0.2.1", 9))  # no packet is sent
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()
