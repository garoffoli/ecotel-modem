import socket
import subprocess
import sys
import time
from pathlib import Path
from shutil import which

import numpy as np
import pytest
from signals import PANGRAM, cer, line
from test_engines import Log

from ecotel_studio.phone import COUPLER, Phone
from ecotel_studio.secret import seal, unseal
from ecotel_studio.sip.client import CONNECTED, IDLE, INCOMING, Account
from ecotel_studio.sip.message import (Message, SipError, authorization, build_sdp, caller_name, normalise_target,
                                       param, parse_sdp, uri_of)
from ecotel_studio.sip.rtp import Depacketizer, Resampler, g711_decode, g711_encode, parse_rtp
from ttylib.audio_io import SimulatedAudio
from ttylib.link import ModemLink
from ttylib.modem_config import ModemConfig
from ttylib.rx_decoder import decode_all, to_text

# -- syntax ------------------------------------------------------------------------------

INVITE = (b"INVITE sip:bob@10.0.0.2 SIP/2.0\r\nv: SIP/2.0/UDP 10.0.0.1;branch=z9hG4bKabc;rport\r\n"
          b"f: \"Alice, A.\" <sip:alice@x.org;user=phone>;tag=77\r\nTo: <sip:bob@10.0.0.2>\r\ni: 1@x\r\n"
          b"CSeq: 4 INVITE\r\nRecord-Route: <sip:p1;lr>, <sip:p2;lr>\r\nSubject: a\r\n b\r\nl: 4\r\n\r\nv=0\nEXTRA")


def test_parse_message():
    m = Message.parse(INVITE)
    assert (m.method, m.cseq, m.branch, m.body) == ("INVITE", 4, "z9hG4bKabc", b"v=0\n")
    assert m.get("subject") == "a b" and m.addresses("record-route") == ["<sip:p1;lr>", "<sip:p2;lr>"]
    assert param(m.get("from"), "tag") == "77" and param(m.get("from"), "user") == ""
    assert uri_of(m.get("from")) == "sip:alice@x.org;user=phone" and caller_name(m.get("from")) == "Alice, A. (alice@x.org)"
    assert Message.parse(m.encode()).headers == [h for h in m.headers if h[0] != "content-length"] + [("content-length", "4")]


@pytest.mark.parametrize("bad", [b"", b"hello\r\n\r\n", INVITE.replace(b"l: 4", b"l: 400"), INVITE.replace(b"CSeq: 4", b"CSeq: x"),
                                 INVITE.replace(b"v: ", b"q: "), b"\x00\xff" * 50 + b"\r\n\r\n"])
def test_malformed_messages(bad):
    with pytest.raises(SipError):
        Message.parse(bad)


def test_header_injection_is_impossible():
    with pytest.raises(SipError):
        Account(server="x.org", user="a\r\nX: y")
    with pytest.raises(SipError):
        normalise_target("sip:a@b\r\nX: y", "")


def test_dialled_numbers():
    assert normalise_target(" +39 06-123.45 ", "pbx.it") == "sip:+390612345@pbx.it"
    assert normalise_target("bob@x.org", "pbx.it") == "sip:bob@x.org"
    assert normalise_target("192.168.1.5:5062", "") == "sip:192.168.1.5:5062"
    for bad in ("", "sip:", "sips:a@b", "12"):
        with pytest.raises(SipError):
            normalise_target(bad, "")


def test_digest_against_rfc_2069_style_vector():
    # RFC 2617 credentials without qop; response computed independently with OpenSSL's md5
    v = authorization(['Digest realm="testrealm@host.com", nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", opaque="xyz"'],
                      "GET", "/dir/index.html", "Mufasa", "Circle Of Life")
    assert 'response="670fd8c2df070c60b045671b8b24ff02"' in v and 'opaque="xyz"' in v
    with pytest.raises(SipError):
        authorization(['Digest realm="x", nonce="y", algorithm=UNKNOWN'], "GET", "/", "a", "b")


def test_sdp():
    body = (b"v=0\r\no=- 1 1 IN IP4 1.1.1.1\r\ns=-\r\nc=IN IP4 1.1.1.1\r\nt=0 0\r\nm=audio 4000 RTP/AVP 9 8 0 101\r\n"
            b"c=IN IP4 2.2.2.2\r\na=sendonly\r\nm=video 5000 RTP/AVP 96\r\na=recvonly\r\n")
    s = parse_sdp(body)
    assert (s.host, s.port, s.codec, s.direction) == ("2.2.2.2", 4000, 8, "sendonly")
    answer = build_sdp("3.3.3.3", 6000, [s.codec], 1, 1, "recvonly", s.other_media)
    assert b"m=audio 6000 RTP/AVP 8\r\n" in answer and b"m=video 0 RTP/AVP 96" in answer
    assert parse_sdp(body.replace(b"9 8 0 101", b"9 18")).codec is None


# -- audio -----------------------------------------------------------------------------------


def test_g711():
    codes = bytes(range(256))
    assert g711_decode(b"\xff\x00\x80", 0) * 32768 == pytest.approx([0, -32124, 32124])
    assert g711_decode(b"\xd5\x2a\xaa", 8) * 32768 == pytest.approx([8, -32256, 32256])
    for pt in (0, 8):
        assert np.array_equal(g711_decode(g711_encode(g711_decode(codes, pt), pt), pt), g711_decode(codes, pt))
    audioop = pytest.importorskip("audioop")
    assert np.array_equal(np.frombuffer(audioop.ulaw2lin(codes, 2), "<i2"), g711_decode(codes, 0) * 32768)
    assert np.array_equal(np.frombuffer(audioop.alaw2lin(codes, 2), "<i2"), g711_decode(codes, 8) * 32768)


def packets(audio, size=160, ts=0xFFFFFF00, seq=65530):
    for i in range(0, len(audio), size):
        yield 1, (seq + i // size) & 0xFFFF, (ts + i) & 0xFFFFFFFF, audio[i:i + size]


def test_depacketizer_order_loss_and_wraparound():
    audio = np.arange(1, 160 * 40 + 1, dtype=np.float32)
    p = list(packets(audio))
    d = Depacketizer()
    assert np.array_equal(np.concatenate(sum((d.push(*x) for x in p), [])), audio)
    q = p[:]
    q[5], q[6], q[20], q[22] = q[6], q[5], q[22], q[20]   # reordered
    d = Depacketizer()
    assert np.array_equal(np.concatenate(sum((d.push(*x) for x in q + [p[3]]), [])), audio)  # and one repeated
    assert (d.lost, d.late) == (0, 1)
    d, want = Depacketizer(), audio.copy()
    want[160 * 10:160 * 12] = 0
    got = np.concatenate(sum((d.push(*x) for x in p[:10] + p[12:]), []))
    assert np.array_equal(got, want) and d.lost == 2       # length, hence bit timing, is kept


def test_silence_suppression_gap_is_filled_at_once():
    d = Depacketizer()
    a = np.ones(160, np.float32)
    d.push(1, 1, 0, a)
    out = np.concatenate(d.push(1, 2, 1600, a))            # next number, later time: nothing was lost
    assert len(out) == 1600 and d.lost == 0


def test_microphone_jitter_does_not_cut_characters():
    from ecotel_studio.sip.rtp import RtpSession
    rtp, sent = RtpSession("127.0.0.1"), []
    x = np.ones(1600, np.float32)
    for i in range(0, 1600, 160):                       # one block late, then two at once
        if i // 160 % 2:
            rtp.push(x[i - 160:i])
            rtp.push(x[i:i + 160])
        sent.append(rtp._take())
    sent += [rtp._take() for _ in range(6)]
    rtp.close()
    y = np.concatenate(sent)
    assert y.sum() == 1600 and np.count_nonzero(np.diff(y)) == 2  # one piece


def test_rtp_parser_rejects_nonsense():
    assert parse_rtp(b"") is None and parse_rtp(b"\x80\xc8" + b"\0" * 20) is None
    assert parse_rtp(b"\xb0\x08" + b"\0" * 10) is None
    assert parse_rtp(b"\xa0\x08\0\1\0\0\0\2\0\0\0\3ab\2")[4] == b"a"


@pytest.mark.parametrize("a,b", [(48000, 8000), (44100, 8000), (8000, 48000), (8000, 44100)])
def test_resampler_keeps_modem_signals(a, b):
    for baud in (110, 300):
        cfg = ModemConfig(baud=baud)
        x, r = line(PANGRAM, cfg, a), Resampler(a, b)
        y = np.concatenate([r.push(x[i:i + 777]) for i in range(0, len(x), 777)])
        assert abs(len(y) - len(x) * b / a) < 40
        got, st = decode_all(y, b, cfg)
        assert to_text(got) == PANGRAM and st.confidence > 0.95


@pytest.mark.parametrize("baud", [110, 300])
def test_modem_through_g711(baud):
    cfg = ModemConfig(baud=baud)
    for pt in (0, 8):
        x = g711_decode(g711_encode(line(PANGRAM, cfg, 8000, snr_db=15), pt), pt)
        assert to_text(decode_all(x, 8000, cfg)[0]) == PANGRAM


# -- telephones ---------------------------------------------------------------------------------


class Desk:
    """A complete program without window: modem, simulated sound card, telephone."""

    def __init__(self, baud=300, **account):
        self.log = Log()
        self.card = SimulatedAudio()
        self.link = ModemLink(self.card, ModemConfig(baud=baud), self.log)
        self.link.wait_for_quiet = 0
        self.phone = Phone(self.link, self.card, self._post, lambda t: self.log("error", t))
        self.phone.ANSWER_AFTER = 0.1
        self.client = self.phone.client
        self.done = 0
        self.client.start(Account(**account))

    def _post(self, kind, payload):
        self.log(kind, payload)

    def pump(self):
        while self.done < len(self.log.events):
            kind, payload = self.log.events[self.done]
            self.done += 1
            if kind.startswith("sip-"):
                self.phone.handle(kind, payload)
        self.phone.tick()

    @property
    def uri(self):
        return f"sip:x@127.0.0.1:{self.client.local_port}"

    @property
    def state(self):
        return self.client.call.state if self.client.call else IDLE

    def close(self):
        self.phone.close()
        self.link.close()


def until(test, *desks, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for d in desks:
            d.pump()
        if test():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def desks():
    made = []

    def make(**kw):
        made.append(Desk(**kw))
        return made[-1]

    yield make
    for d in made:
        d.close()


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def pair(desks):
    return desks(local_port=free_port()), desks(local_port=free_port())


def test_direct_call_with_text_both_ways(desks):
    a, b = pair(desks)
    b.phone.auto_answer = True
    a.client.dial(b.uri)
    assert until(lambda: a.state == b.state == CONNECTED and a.link.rx.running and b.link.rx.running, a, b)
    a.link.tx.send("HELLO GA")
    assert until(lambda: b.log.text == "HELLO GA", a, b)
    assert until(lambda: not a.link.tx.transmitting, a, b)
    time.sleep(0.4)
    b.link.tx.send("HI THERE GA")
    assert until(lambda: a.log.text == "HI THERE GA" and not b.link.tx.transmitting, a, b)
    a.client.hang_up()
    assert until(lambda: a.state == b.state == IDLE and b.link.backend is b.card, a, b)
    assert not a.log.of("error") and not b.log.of("error") and not a.link.rx.running


def test_reject_cancel_and_busy(desks):
    a, b = pair(desks)
    a.client.dial(b.uri)
    assert until(lambda: b.state == INCOMING, a, b)
    c = desks(local_port=free_port())
    c.client.dial(b.uri)
    assert until(lambda: "busy" in c.phone.status, a, b, c)
    b.client.hang_up()
    assert until(lambda: "busy" in a.phone.status and b.state == a.state == IDLE, a, b)
    a.client.dial(b.uri)
    assert until(lambda: b.state == INCOMING and a.state == "ringing", a, b)
    a.client.hang_up()
    assert until(lambda: a.state == b.state == IDLE and a.phone.status == "Cancelled.", a, b)
    assert "caller hung up" in b.phone.status


def test_hang_up_during_transmission_fails_cleanly(desks):
    a, b = pair(desks)
    b.phone.auto_answer = True
    a.client.dial(b.uri)
    assert until(lambda: a.state == b.state == CONNECTED and a.link.rx.running, a, b)
    job = a.link.tx.send("X" * 500)
    assert until(lambda: job.sent > 5, a, b)
    b.client.hang_up()
    assert until(lambda: job.finished.is_set() and a.state == IDLE, a, b)
    assert job.state in ("failed", "cancelled")
    assert until(lambda: a.link.backend is a.card, a, b)
    again = a.link.tx.send("CARD")                      # the sound card is in use again
    assert again.finished.wait(5) and again.state == "done" and a.card.played


def test_lost_signalling_packets_are_repeated(desks):
    a, b = pair(desks)
    b.phone.auto_answer = True
    real, count = a.client._transmit, [0]

    def lossy(data, peer):
        count[0] += 1
        if count[0] % 2 == 0:
            real(data, peer)

    a.client._transmit = lossy
    a.client.dial(b.uri)
    assert until(lambda: a.state == b.state == CONNECTED, a, b)
    a.client.hang_up()
    assert until(lambda: b.state == IDLE, a, b)


def test_hold_and_resume(desks):
    a, b = pair(desks)
    b.phone.auto_answer = True
    a.client.dial(b.uri)
    assert until(lambda: a.state == b.state == CONNECTED and b.link.rx.running, a, b)

    def re_invite(direction):                            # what a PBX sends for the hold key
        c, call = a.client, a.client.call
        call.cseq += 1
        call.sdp_version += 1
        msg = c._request("INVITE", call.target, call.local, call.remote, call.call_id, call.cseq,
                         body=c._sdp(call, direction=direction))
        c._transmit(msg.encode(), call.peer)
        time.sleep(0.2)
        ack = c._request("ACK", call.target, call.local, call.remote, call.call_id, call.cseq)
        c._transmit(ack.encode(), call.peer)

    re_invite("sendonly")
    assert until(lambda: b.phone.status == "On hold" and not b.client.call.rtp.sending, a, b)
    re_invite("sendrecv")
    assert until(lambda: b.phone.status.startswith("Connected") and b.client.call.rtp.sending, a, b)
    a.link.tx.send("BACK GA")
    assert until(lambda: b.log.text == "BACK GA", a, b)


def test_ecotel_in_the_coupler_reaches_the_other_end(desks):
    a, b = pair(desks)
    a.phone.route, b.phone.auto_answer = COUPLER, True
    a.card.feed = lambda samples: None                   # loudspeaker and microphone are separate here
    a.client.dial(b.uri)
    assert until(lambda: a.state == b.state == CONNECTED and b.link.rx.running and a.phone._bridge, a, b)
    x = line("from the ecotel ga", a.link.config, a.card.rate).astype("f4")
    n = a.card.rate // 50
    due = time.perf_counter()
    for i in range(0, len(x), n):                        # a microphone delivers in real time
        for mic in a.card.inputs:
            mic.callback(x[i:i + n], "")
        due += 0.02
        time.sleep(max(0, due - time.perf_counter()))
    assert until(lambda: b.log.text == "from the ecotel ga", a, b)
    b.link.tx.send("REPLY GA")
    assert until(lambda: not b.link.tx.pending_chars and not b.link.tx.transmitting, a, b)
    until(lambda: False, a, b, timeout=0.6)
    heard = np.concatenate(a.card.played)
    assert to_text(decode_all(heard, a.card.rate, a.link.config)[0]) == "REPLY GA"
    a.client.hang_up()
    assert until(lambda: a.phone._bridge is None, a, b)


def test_strangers_are_ignored_when_registered(desks):
    a = desks(server="127.0.0.9:5999", user="me", local_port=free_port())  # nobody answers there
    b = desks(local_port=free_port())
    b.client.dial(a.uri)
    assert until(lambda: any("not the account's server" in t for t in a.log.of("sip-log")), a, b)
    assert a.client.call is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows encryption")
def test_password_protection():
    sealed = seal("pässword")
    assert sealed and "ssword" not in sealed and unseal(sealed) == "pässword" and unseal("AAAA") == ""


def test_password_is_never_logged_or_shown():
    assert "geheim" not in repr(Account(server="x", user="u", password="geheim"))


# -- against a real, independent PBX -----------------------------------------------------------------

ASTERISK = which("asterisk")
CONF = {
    "asterisk.conf": "[directories]\nastetcdir => {d}\nastmoddir => {mod}\nastvarlibdir => /var/lib/asterisk\n"
                     "astdbdir => {d}\nastkeydir => {d}\nastdatadir => /usr/share/asterisk\nastagidir => {d}\n"
                     "astspooldir => {d}\nastrundir => {d}\nastlogdir => {d}\n",
    "modules.conf": "[modules]\nautoload=yes\nnoload=chan_sip.so\nnoload=chan_iax2.so\nnoload=chan_skinny.so\n"
                    "noload=chan_unistim.so\nnoload=chan_mgcp.so\nnoload=pbx_dundi.so\nnoload=res_hep.so\n",
    "rtp.conf": "[general]\nrtpstart=31000\nrtpend=31200\n",
    "logger.conf": "[logfiles]\nmessages => notice,warning,error\n",
    "extensions.conf": "[test]\nexten => 600,1,Answer()\nsame => n,Echo()\nexten => bob,1,Dial(PJSIP/bob,20)\n"
                       "exten => alice,1,Dial(PJSIP/alice,20)\n",
    "pjsip.conf": "[u]\ntype=transport\nprotocol=udp\nbind=127.0.0.1:{port}\n[t]\ntype=transport\nprotocol=tcp\n"
                  "bind=127.0.0.1:{port}\n" + "".join(
                      f"[{n}]\ntype=endpoint\ncontext=test\ndisallow=all\nallow={c}\nauth={n}\naors={n}\n"
                      f"direct_media=no\n[{n}]\ntype=auth\nauth_type=userpass\nusername={n}\npassword=pw-{n}\n"
                      f"[{n}]\ntype=aor\nmax_contacts=1\nremove_existing=yes\n"
                      for n, c in (("alice", "alaw"), ("bob", "ulaw"))),
}


@pytest.fixture(scope="module")
def pbx(tmp_path_factory):
    if not ASTERISK:
        pytest.skip("Asterisk is not installed")
    d, port = tmp_path_factory.mktemp("pbx"), free_port()
    mod = next(iter(Path("/usr/lib").glob("**/asterisk/modules")), "")
    for name, text in CONF.items():
        (d / name).write_text(text.format(d=d, port=port, mod=mod))
    proc = subprocess.Popen([ASTERISK, "-f", "-C", str(d / "asterisk.conf")], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)

    def cli(command):
        return subprocess.run([ASTERISK, "-C", str(d / "asterisk.conf"), "-rx", command],
                              capture_output=True, text=True).stdout

    end = time.monotonic() + 40
    while "alice" not in cli("pjsip show endpoints"):
        if time.monotonic() > end or proc.poll() is not None:
            proc.kill()
            pytest.fail("Asterisk did not start: " + (d / "messages").read_text()[-2000:]
                        if (d / "messages").exists() else "no log")
        time.sleep(0.5)
    yield port, cli
    proc.terminate()
    proc.wait(10)


@pytest.mark.parametrize("transport", ["UDP", "TCP"])
def test_pbx_register_and_echo_call(pbx, desks, transport):
    port, cli = pbx
    a = desks(server=f"127.0.0.1:{port}", user="alice", password="pw-alice", transport=transport)
    assert until(lambda: a.client.registered, a)
    assert "alice" in cli("pjsip show contacts")
    a.link.mute_rx_during_tx = False
    a.client.dial("600")
    assert until(lambda: a.state == CONNECTED and a.link.rx.running, a)
    a.link.tx.send("ECHO THROUGH A REAL PBX GA")
    assert until(lambda: a.log.text == "ECHO THROUGH A REAL PBX GA", a)
    a.client.hang_up()
    assert until(lambda: "0 active calls" in cli("core show channels"), a)
    a.client.stop()
    assert "alice" not in cli("pjsip show contacts")


def test_pbx_wrong_password_and_number(pbx, desks):
    port, _ = pbx
    a = desks(server=f"127.0.0.1:{port}", user="alice", password="wrong")
    assert until(lambda: "wrong user name or password" in a.phone.registration, a)
    b = desks(server=f"127.0.0.1:{port}", user="bob", password="pw-bob")
    assert until(lambda: b.client.registered, b)
    b.client.dial("12345")
    assert until(lambda: "number not found" in b.phone.status, b)


@pytest.mark.parametrize("baud", [110, 300])
def test_pbx_call_between_two_programs(pbx, desks, baud):
    """alice speaks A-law, bob mu-law: the PBX converts between them."""
    port, _ = pbx
    a, b = (desks(baud=baud, server=f"127.0.0.1:{port}", user=n, password="pw-" + n) for n in ("alice", "bob"))
    b.phone.auto_answer = True
    assert until(lambda: a.client.registered and b.client.registered, a, b)
    a.client.dial("bob")
    assert until(lambda: a.state == b.state == CONNECTED and a.link.rx.running and b.link.rx.running, a, b)
    text = "THE QUICK BROWN FOX 0123456789 GA"
    a.link.tx.send(text)
    assert until(lambda: len(b.log.text) >= len(text), a, b)
    assert cer(text, b.log.text) == 0
    b.client.hang_up()
    assert until(lambda: a.state == IDLE and "hung up" in a.phone.status, a, b)


def test_pbx_calls_us(pbx, desks):
    port, cli = pbx
    a = desks(server=f"127.0.0.1:{port}", user="alice", password="pw-alice")
    assert until(lambda: a.client.registered, a)
    cli("channel originate PJSIP/alice application Echo")
    assert until(lambda: a.state == INCOMING, a)
    a.link.mute_rx_during_tx = False
    a.client.answer()
    assert until(lambda: a.state == CONNECTED and a.link.rx.running, a)
    a.link.tx.send("ANSWERED GA")
    assert until(lambda: a.log.text == "ANSWERED GA", a)
    cli("channel request hangup all")
    assert until(lambda: a.state == IDLE, a)
