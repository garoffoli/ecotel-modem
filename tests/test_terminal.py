import pytest

from ecotel_studio.ecotel_feed import EcotelFeed
from ecotel_studio.terminal import VirtualTerminal
from ecotel_studio.text_prep import PrepOptions, decode_bytes, document_lines, prepare, preview_pages, to_ascii


def screen(data, cols=40, rows=2):
    t = VirtualTerminal(cols, rows)
    t.write(data)
    return [x.rstrip() for x in t.lines()], (t.row, t.col)


def test_wrap_at_40():
    assert screen("A" * 45) == (["A" * 40, "A" * 5], (1, 5))


def test_exactly_40_then_newline_leaves_no_blank_row():
    assert screen("A" * 40 + "\r\nB") == (["A" * 40, "B"], (1, 1))


def test_scrolling():
    assert screen("ONE\r\nTWO\r\nTHREE") == (["TWO", "THREE"], (1, 5))


def test_cr_overwrites_and_lf_keeps_column():
    assert screen("HELLO\rJ") == (["JELLO", ""], (0, 1))
    assert screen("AB\nC") == (["AB", "  C"], (1, 3))


def test_backspace():
    assert screen("ABC\b\bX") == (["AXC", ""], (0, 2))
    assert screen("\b\bA") == (["A", ""], (0, 1))
    assert screen("ABC\b \b") == (["AB", ""], (0, 2))
    t = VirtualTerminal()
    t.write("A" * 40 + "\bB")  # backspace at the margin cancels the pending wrap
    assert t.line(0) == "A" * 39 + "B" and t.line(1).strip() == ""


def test_form_feed_and_clear():
    assert screen("ONE\r\nTWO\fX") == (["X", ""], (0, 1))
    assert screen("ONE\r\nTWO\x1b[2JX") == (["X", ""], (0, 1))


def test_meaningful_spaces():
    t = VirtualTerminal()
    t.write("  1)  Files          2)  Messages")
    assert t.line(0).rstrip() == "  1)  Files          2)  Messages"


def test_cursor_positioning_and_clamping():
    assert screen("\x1b[2;5HX") == (["", "    X"], (1, 5))
    assert screen("\x1b[99;99HX")[0][1] == " " * 39 + "X"
    assert screen("ABC\x1b[2D-")[0][0] == "A-C"
    assert screen("\x1b[;10HX")[0][0] == " " * 9 + "X"


def test_erase():
    assert screen("ABCDEF\x1b[3D\x1b[K")[0][0] == "ABC"
    assert screen("ABCDEF\x1b[3D\x1b[1K")[0][0] == "    EF"
    assert screen("ABCDEF\x1b[2K")[0][0] == ""
    assert screen("AB\r\nCD\x1b[1;2H\x1b[J")[0] == ["A", ""]


def test_insert_delete_and_save_restore():
    assert screen("ABCD\x1b[1;2H\x1b[2@")[0][0] == "A  BCD"
    assert screen("ABCD\x1b[1;2H\x1b[2P")[0][0] == "AD"
    assert screen("AB\x1b[s\x1b[2;1HX\x1b[uC")[0] == ["ABC", "X"]


def test_ignored_sequences_leave_nothing_behind():
    assert screen("\x1b[1;33;44mRED\x1b[0m\x1b]0;title\x07\x1b(B\x1b[?25l!")[0][0] == "RED!"


@pytest.mark.parametrize("cut", range(1, 40))
def test_sequences_split_anywhere(cut):
    data = "\x1b[2J\x1b[1;31mMENU\x1b[2;3H\x1b]0;t\x1b\\[Q]uit\x1b[K"
    t = VirtualTerminal()
    t.write(data[:cut])
    t.write(data[cut:])
    assert [x.rstrip() for x in t.lines()] == ["MENU", "  [Q]uit"]


def test_status_reports():
    t, out = VirtualTerminal(), []
    t.on_reply = out.append
    t.write("AB\x1b[6n")
    assert out == ["\x1b[1;3R"]


BBS = ("\x1b[2J\x1b[H\x1b[1;36m+--------------------------------------+\r\n"
       "|\x1b[33m   RETRO BBS   \x1b[36m  Node 1   300 baud    |\r\n"
       "+--------------------------------------+\x1b[0m\r\n\r\n"
       "  [M]essages      [F]iles\r\n  [B]ulletins     [G]oodbye\r\n\r\nCommand: ")


def test_bbs_screen_and_redraw():
    t = VirtualTerminal(40, 24)
    for _ in range(2):
        t.write(BBS)
        rows = [x.rstrip() for x in t.lines()]
        assert rows[1] == "|   RETRO BBS     Node 1   300 baud    |"
        assert rows[4:6] == ["  [M]essages      [F]iles", "  [B]ulletins     [G]oodbye"]
        assert rows[7] == "Command:" and (t.row, t.col) == (7, 9)
        assert t.viewport(2)[0][1].rstrip() == "Command:"
    t.write("\x1b[5;19H[X]modem")  # update in place
    assert t.line(4).rstrip() == "  [M]essages      [X]modem"


# -- what is sent to the ECOTEL ------------------------------------------------------------


class Ecotel:
    """A display that only knows characters: 40 columns, wraps, CR and LF."""

    def __init__(self, **kw):
        self.host = VirtualTerminal(40, 24)
        self.lcd, self.sent = VirtualTerminal(40, 2), ""
        self.rows = []
        self.lcd.on_row_left = self.rows.append
        self.feed = EcotelFeed(self.host, self.receive, **kw)

    def receive(self, text):
        self.sent += text
        self.lcd.write(text)

    @property
    def display(self):
        """Every row shown so far, including the one the cursor is on."""
        now = self.lcd.current_text()
        return self.rows + [now.rstrip()] * bool(now.strip())

    def type(self, text):
        self.lcd.write(text)
        self.feed.typed_on_ecotel(text)


@pytest.mark.parametrize("ending", ["pad", "crlf"])
def test_bbs_screen_reaches_the_ecotel_with_its_spacing(ending):
    e = Ecotel(line_ending=ending)
    e.host.write(BBS)
    e.feed.flush_partial()
    assert e.display == [
        "+--------------------------------------+", "|   RETRO BBS     Node 1   300 baud    |",
        "+--------------------------------------+", "  [M]essages      [F]iles",
        "  [B]ulletins     [G]oodbye", "Command:"]
    assert e.sent.endswith("Command: ") and "\x1b" not in e.sent


def test_prompt_is_not_repeated_and_echo_not_returned():
    e = Ecotel()
    e.host.write("Your name: ")
    e.feed.flush_partial()
    e.feed.flush_partial()
    assert e.sent == "Your name: "
    e.type("mario")                    # the ECOTEL's own keyboard, lower case
    e.host.write("MARIO")              # echo from the BBS
    e.feed.flush_partial()
    assert e.sent == "Your name: "
    e.host.write("\r\nWelcome!\r\n")
    assert e.display == ["Your name: mario", "Welcome!"]


def test_typed_text_without_echo():
    e = Ecotel()
    e.host.write("Password: ")
    e.feed.flush_partial()
    e.type("secret")
    e.host.write("\r\nOK\r\n")
    assert e.display == ["Password: secret", "OK"]


def test_row_rewritten_in_place_is_sent_again():
    e = Ecotel()
    e.host.write("Loading 10%")
    e.feed.flush_partial()
    e.host.write("\rLoading 20%\r\n")
    assert e.display == ["Loading 10%", "Loading 20%"]


# -- files -----------------------------------------------------------------------------------


def test_terminal_mode_changes_nothing():
    text = "A   B\r\n\r\n\tC\x0c\x1b[5C  D  \r\n"
    assert prepare(text, PrepOptions()).text == text


def test_document_mode():
    text = "The quick brown fox jumps over the lazy dog and   runs\n\nagain"
    done = prepare(text, PrepOptions(document_mode=True))
    assert len(done.text) == 120
    assert done.text[:40].rstrip() == "The quick brown fox jumps over the lazy"
    assert "and   runs" in done.text
    assert document_lines(text, PrepOptions(collapse_spaces=True))[1] == "dog and runs"
    assert all(len(x) <= 40 for x in document_lines("x" * 95, PrepOptions()))
    assert document_lines("a\nb\n\nc", PrepOptions(join_paragraphs=True)) == ["a b", "c"]


def test_ascii_conversion_reports_losses():
    assert to_ascii("Città “è” ─│") == ('Citta "e" -|', {})
    assert to_ascii("日") == ("?", {"日": 1})


def test_encodings_and_sauce():
    assert decode_bytes("è".encode("cp437"), "auto", "x.nfo") == ("è", "cp437")
    assert decode_bytes("è".encode("cp1252"), "auto", "x.txt") == ("è", "cp1252")
    assert decode_bytes("è".encode()) == ("è", "utf-8")
    assert decode_bytes(b"ART\x1aSAUCE00" + b" " * 121)[0] == "ART"


def test_ansi_art_can_be_rendered():
    done = prepare("\x1b[2J\x1b[1;5HHI\x1b[2;1HTHERE", PrepOptions(interpret_ansi=True, line_ending="crlf"))
    assert done.text == "    HI\r\nTHERE\r\n"


def test_preview():
    pages = preview_pages("ONE\r\nTWO\r\nTHREE")
    assert [[r.rstrip() for r in p] for p in pages] == [["ONE", "TWO"], ["THREE", ""]]
    padded = prepare("ONE\nTWO\nTHREE", PrepOptions(document_mode=True)).text
    assert [[r.rstrip() for r in p] for p in preview_pages(padded)] == [["ONE", "TWO"], ["THREE", ""]]
