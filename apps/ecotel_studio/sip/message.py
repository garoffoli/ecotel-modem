"""SIP and SDP syntax, digest authentication.  No I/O."""
from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field

COMPACT = {"v": "via", "f": "from", "t": "to", "i": "call-id", "m": "contact", "l": "content-length",
           "c": "content-type", "k": "supported", "s": "subject", "e": "content-encoding", "r": "refer-to"}
CODECS = {0: "PCMU", 8: "PCMA"}  # G.711: the only codecs that carry modem tones intact


class SipError(ValueError):
    pass


def token(n=8) -> str:
    return secrets.token_hex(n)


@dataclass
class Message:
    start: str
    headers: list = field(default_factory=list)  # (name, value) in order
    body: bytes = b""

    @classmethod
    def parse(cls, data: bytes) -> "Message":
        head, sep, body = data.partition(b"\r\n\r\n")
        if not sep:
            raise SipError("Incomplete SIP message.")
        text = re.sub(r"\r\n[ \t]+", " ", head.decode("utf-8", "replace"))
        lines = text.split("\r\n")
        if not re.match(r"SIP/2\.0 \d{3}|[A-Z]+ \S+ SIP/2\.0$", lines[0]):
            raise SipError("Not a SIP message.")
        msg = cls(lines[0])
        for line in lines[1:]:
            name, colon, value = line.partition(":")
            if colon:
                name = name.strip().lower()
                msg.headers.append((COMPACT.get(name, name), value.strip()))
        length = msg.get("content-length")
        if length.isdigit():
            if int(length) > len(body):
                raise SipError("Truncated SIP message.")
            body = body[:int(length)]
        msg.body = body
        for needed in ("via", "from", "to", "call-id", "cseq"):
            if not msg.get(needed):
                raise SipError(f"SIP message without {needed}.")
        if not re.match(r"\d+\s+[A-Z]+$", msg.get("cseq")):
            raise SipError("Bad CSeq.")
        return msg

    def get(self, name: str) -> str:
        return next((v for n, v in self.headers if n == name), "")

    def all(self, name: str) -> list[str]:
        return [v for n, v in self.headers if n == name]

    def addresses(self, name: str) -> list[str]:
        """Values of a header that may also be a comma-separated list."""
        out = []
        for v in self.all(name):
            out += [p.strip() for p in re.split(r""",(?=(?:[^"<>]|"[^"]*"|<[^>]*>)*$)""", v)]
        return out

    @property
    def is_request(self) -> bool:
        return not self.start.startswith("SIP/2.0")

    @property
    def method(self) -> str:
        return self.start.split()[0] if self.is_request else self.get("cseq").split()[1]

    @property
    def status(self) -> int:
        return int(self.start.split()[1])

    @property
    def reason(self) -> str:
        return " ".join(self.start.split()[1:])

    @property
    def cseq(self) -> int:
        return int(self.get("cseq").split()[0])

    @property
    def branch(self) -> str:
        return param(self.get("via"), "branch")

    def encode(self) -> bytes:
        names = {"via": "Via", "cseq": "CSeq", "call-id": "Call-ID", "www-authenticate": "WWW-Authenticate"}
        lines = [self.start]
        for n, v in self.headers:
            if n != "content-length":
                if "\r" in v or "\n" in v:
                    raise SipError("Line break in a SIP header.")
                lines.append(f"{names.get(n, n.title())}: {v}")
        lines.append(f"Content-Length: {len(self.body)}")
        return "\r\n".join(lines).encode("utf-8") + b"\r\n\r\n" + self.body


def param(value: str, name: str) -> str:
    """Header parameter (outside <...>)."""
    m = re.search(rf";\s*{name}\s*=\s*\"?([^;,\s\">]+)", re.sub(r"<[^>]*>", "", value), re.I)
    return m.group(1) if m else ""


def uri_of(value: str) -> str:
    m = re.search(r"<([^>]+)>", value)
    return m.group(1) if m else value.split(";")[0].strip()


def host_port(uri: str) -> tuple[str, int]:
    m = re.match(r"sips?:(?:[^@]*@)?([^:;?>]+)(?::(\d+))?", uri, re.I)
    if not m:
        raise SipError(f"Unsupported address {uri!r}.")
    return m.group(1), int(m.group(2) or 5060)


def caller_name(value: str) -> str:
    """Readable form of a From header."""
    m = re.match(r'\s*"?([^"<]*?)"?\s*<', value)
    user = re.sub(r"^sips?:", "", uri_of(value)).split(";")[0]
    return f"{m.group(1)} ({user})" if m and m.group(1) else user


def normalise_target(text: str, domain: str) -> str:
    """What the user dialled -> SIP URI."""
    text = text.strip()
    if text.lower().startswith("tel:"):
        text = text[4:]
    if text.lower().startswith("sips:"):
        raise SipError("Encrypted SIP (sips:) is not supported.")
    if text.lower().startswith("sip:"):
        uri = text
    elif "@" in text:
        uri = "sip:" + text
    elif re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}(:\d+)?", text):
        uri = "sip:" + text  # direct call to an IP address
    else:
        if re.fullmatch(r"[+\d][\d\s()./-]*", text):
            text = re.sub(r"[^\d+]", "", text)
        if not domain:
            raise SipError("Without a SIP account, dial an address such as sip:name@192.168.1.20.")
        uri = f"sip:{text}@{domain}"
    if not re.fullmatch(r"sip:[^\s<>\"]+", uri, re.I) or uri.lower() == "sip:" or uri.startswith("sip:@"):
        raise SipError("Enter a telephone number or a SIP address.")
    return uri


# -- digest authentication (RFC 2617 / 7616 / 8760) ---------------------------------


def authorization(challenges: list[str], method: str, uri: str, user: str, password: str) -> str:
    """Authorization value for the first challenge we can answer."""
    hashes = {"MD5": hashlib.md5, "SHA-256": hashlib.sha256}
    for ch in challenges:
        if not ch.lower().startswith("digest"):
            continue
        p = {k.lower(): a or b for k, a, b in re.findall(r'(\w+)\s*=\s*(?:"([^"]*)"|([^\s,]+))', ch)}
        name = p.get("algorithm", "MD5").upper()
        qops = [q.strip() for q in p.get("qop", "").split(",") if q.strip()]
        if name not in hashes or (qops and "auth" not in qops):
            continue

        def h(s, fn=hashes[name]):
            return fn(s.encode("utf-8")).hexdigest()

        realm, nonce = p.get("realm", ""), p.get("nonce", "")
        ha1, ha2 = h(f"{user}:{realm}:{password}"), h(f"{method}:{uri}")
        out = (f'Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{uri}", '
               f'algorithm={p.get("algorithm", "MD5")}')
        if qops:
            cnonce = token()
            out += f', response="{h(f"{ha1}:{nonce}:00000001:{cnonce}:auth:{ha2}")}", qop=auth, nc=00000001, cnonce="{cnonce}"'
        else:
            out += f', response="{h(f"{ha1}:{nonce}:{ha2}")}"'
        if "opaque" in p:
            out += f', opaque="{p["opaque"]}"'
        return out
    raise SipError("The server asks for an unsupported kind of authentication.")


# -- SDP --------------------------------------------------------------------------------


@dataclass
class Sdp:
    host: str
    port: int
    payloads: list
    direction: str = "sendrecv"
    other_media: list = field(default_factory=list)  # m= lines that must be refused

    @property
    def codec(self) -> int | None:
        """Payload type to use: the other side's first choice that we support."""
        return next((p for p in self.payloads if p in CODECS), None)


def parse_sdp(body: bytes) -> Sdp:
    host, port, payloads, direction, others = "", 0, [], "sendrecv", []
    current = None  # None: session part, True: our audio, False: other media
    for line in body.decode("utf-8", "replace").replace("\r", "").split("\n"):
        key, _, value = line.partition("=")
        if key == "m":
            f = value.split()
            if len(f) >= 4 and f[0] == "audio" and f[2].upper() == "RTP/AVP" and current is not True and not payloads:
                current, port = True, int(f[1].split("/")[0])
                payloads = [int(x) for x in f[3:] if x.isdigit()]
            else:
                current = False
                others.append((value, bool(payloads)))
        elif key == "c" and current is not False:
            f = value.split()
            if len(f) == 3 and f[1] == "IP4":
                host = f[2].split("/")[0]
        elif key == "a" and current is not False and value in ("sendrecv", "sendonly", "recvonly", "inactive"):
            direction = value
    if not payloads or not host:
        raise SipError("No usable audio in the call description.")
    return Sdp(host, port, payloads, direction, others)


def build_sdp(host: str, port: int, payloads, session: int, version: int, direction="sendrecv", refuse=()) -> bytes:
    lines = ["v=0", f"o=- {session} {version} IN IP4 {host}", "s=ECOTEL", f"c=IN IP4 {host}", "t=0 0"]

    def refused(after):
        for value, behind in refuse:
            if behind is after:
                f = value.split()
                lines.append(f"m={f[0]} 0 {' '.join(f[2:])}")

    refused(False)
    lines.append(f"m=audio {port} RTP/AVP {' '.join(map(str, payloads))}")
    lines.extend(f"a=rtpmap:{p} {CODECS[p]}/8000" for p in payloads)
    lines += ["a=ptime:20", "a=silenceSupp:off - - - -", f"a={direction}"]
    refused(True)
    return ("\r\n".join(lines) + "\r\n").encode("ascii")
