"""Preparation of text for a 7-bit, 40 x 2 device."""
from __future__ import annotations

import re
import textwrap
import unicodedata
from dataclasses import dataclass

ENCODINGS = ("auto", "utf-8", "cp437", "cp1252", "cp850", "latin-1", "ascii")

_MAP = {**dict.fromkeys("─━═╌", "-"), **dict.fromkeys("│┃║", "|"),
        **dict.fromkeys("┌┐└┘├┤┬┴┼╔╗╚╝╠╣╦╩╬╒╓╕╖╘╙╛╜╞╟╡╢╤╥╧╨╪╫", "+"),
        **dict.fromkeys("█▓▉▊▄▀▌▐■", "#"), "▒": ":", "░": ".",
        "‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"', "«": '"', "»": '"',
        "–": "-", "—": "-", "…": "...", "•": "*", "·": ".", "∙": ".", "€": "EUR", "£": "GBP",
        "ß": "ss", "æ": "ae", "Æ": "AE", "ø": "o", "Ø": "O", "\u00a0": " ", "\ufeff": "",
        "►": ">", "◄": "<", "→": ">", "←": "<", "↑": "^", "↓": "v", "√": "v", "≥": ">=", "≤": "<=",
        "×": "x", "÷": "/", "°": "o", "©": "(c)", "®": "(R)", "™": "(TM)"}


def to_ascii(text: str) -> tuple[str, dict[str, int]]:
    """7-bit text plus the characters that had no equivalent (shown as ``?``)."""
    out, lost = [], {}
    for ch in text:
        if ord(ch) < 128:
            out.append(ch)
        elif ch in _MAP:
            out.append(_MAP[ch])
        else:
            base = "".join(c for c in unicodedata.normalize("NFKD", ch) if ord(c) < 128)
            if not base:
                lost[ch] = lost.get(ch, 0) + 1
                base = "?"
            out.append(base)
    return "".join(out), lost


def decode_bytes(raw: bytes, encoding: str = "auto", filename: str = "") -> tuple[str, str]:
    """(text, encoding used).  A SAUCE record and everything after ^Z is removed."""
    if raw[-128:-123] == b"SAUCE" or raw[-129:-124] == b"SAUCE":
        raw = raw[: raw.rfind(b"SAUCE")]
    if b"\x1a" in raw:
        raw = raw[: raw.index(b"\x1a")]
    if encoding != "auto":
        return raw.decode(encoding, "replace"), encoding
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace"), "utf-16"
    try:
        return raw.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        dos = filename.lower().endswith((".nfo", ".ans", ".asc", ".diz"))
        enc = "cp437" if dos else "cp1252"
        return raw.decode(enc, "replace"), enc


@dataclass
class PrepOptions:
    document_mode: bool = False      # False: terminal mode, nothing is reformatted
    word_wrap: bool = True
    collapse_spaces: bool = False
    join_paragraphs: bool = False    # re-flow lines that the author broke by hand
    skip_blank_lines: bool = True
    line_ending: str = "pad"         # see ecotel_feed.end_of_line
    interpret_ansi: bool = False     # terminal mode: render .ANS art, send the result


@dataclass
class Prepared:
    text: str
    lost: dict
    notes: list


def prepare(text: str, opt: PrepOptions, cols: int = 40) -> Prepared:
    ascii_text, lost = to_ascii(text)
    notes = []
    if lost:
        notes.append(f"{sum(lost.values())} character(s) without ASCII equivalent sent as '?': "
                     + " ".join(list(lost)[:10]))
    if opt.document_mode:
        body = _document(ascii_text, opt, cols)
    elif opt.interpret_ansi:
        body = _render(ascii_text, opt, cols)
    else:
        body = ascii_text
        if "\x1b[" in body:
            notes.append("Contains ANSI sequences, sent unchanged. "
                         "Enable 'Interpret ANSI' if the display shows them as text.")
    return Prepared(body, lost, notes)


def document_lines(text: str, opt: PrepOptions, cols: int = 40) -> list[str]:
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n").expandtabs(8)
    text = "".join(c for c in text if c == "\n" or 32 <= ord(c) < 127)
    if opt.join_paragraphs:
        text = re.sub(r"(?<=\S)[ ]*\n(?=\S)", " ", text)
    if opt.collapse_spaces:
        text = re.sub(r" {2,}", " ", text)
    lines = []
    for line in text.split("\n"):
        line = line.rstrip()
        if not line:
            if not opt.skip_blank_lines:
                lines.append("")
        elif opt.word_wrap:
            lines += textwrap.wrap(line, cols, replace_whitespace=False, drop_whitespace=True,
                                   break_on_hyphens=False) or [""]
        else:
            lines += [line[i:i + cols] for i in range(0, len(line), cols)]
    return lines


def _document(text, opt, cols):
    from .ecotel_feed import end_of_line
    return "".join(line + end_of_line(line, opt.line_ending, cols) for line in document_lines(text, opt, cols))


def _render(text, opt, cols):
    """Runs the file through the terminal emulator and collects the finished rows."""
    from .ecotel_feed import end_of_line
    from .terminal import VirtualTerminal
    rows: list[str] = []
    term = VirtualTerminal(cols, 25)
    term.on_row_left = rows.append
    term.write(re.sub(r"(?<!\r)\n", "\r\n", text))
    if term.current_dirty:
        rows.append(term.current_text().rstrip())
    if opt.skip_blank_lines:
        rows = [r for r in rows if r]
    return "".join(r + end_of_line(r, opt.line_ending, cols) for r in rows)


def preview_pages(text: str, cols: int = 40, rows: int = 2) -> list[list[str]]:
    """What a 40 x 2 display shows, one page per ``rows`` completed lines."""
    from .terminal import VirtualTerminal
    done: list[str] = []
    term = VirtualTerminal(cols, rows)
    term.on_row_left = done.append
    term.write(re.sub(r"\r\n|\r(?!\n)|(?<!\r)\n", "\r\n", text))
    if term.current_text().strip():
        done.append(term.current_text())
    done = done or [""]
    pages = [done[i:i + rows] for i in range(0, len(done), rows)]
    return [[r.ljust(cols)[:cols] for r in p] + [" " * cols] * (rows - len(p)) for p in pages]
