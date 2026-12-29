"""Virtual character terminal and ANSI parser.  Knows nothing about modems or sockets."""
from __future__ import annotations


class VirtualTerminal:
    """A cols x rows screen driven through ``write(text)``.

    ``on_row_left(text)`` is called when the cursor leaves a row that was
    written to (or that ended with a line feed).  ``on_reply(text)`` receives
    answers to status requests; ``on_bell()`` the BEL character.
    """

    def __init__(self, cols: int = 40, rows: int = 2):
        if cols < 2 or rows < 1:
            raise ValueError("Terminal too small.")
        self.cols, self.rows = cols, rows
        self.on_row_left = lambda text: None
        self.on_reply = lambda text: None
        self.on_bell = lambda: None
        self._parser = AnsiParser(self)
        self.reset()

    # -- state ------------------------------------------------------------------

    def reset(self) -> None:
        self._grid = [[" "] * self.cols for _ in range(self.rows)]
        self.row = self.col = 0
        self._wrap_pending = False  # VT100 style: wrap when the NEXT character arrives
        self._saved = (0, 0)
        self._dirty: set[int] = set()
        self.autowrap = True
        self.cursor_visible = True
        self._parser.reset()

    def line(self, row: int) -> str:
        return "".join(self._grid[row])

    def lines(self) -> list[str]:
        return [self.line(r) for r in range(self.rows)]

    def viewport(self, height: int = 2) -> tuple[list[str], int]:
        """The ``height`` rows ending at the cursor, and the cursor's row in them."""
        top = max(0, min(self.row - height + 1, self.rows - height))
        return self.lines()[top:top + height], self.row - top

    def current_text(self) -> str:
        """Current row up to the last character or the cursor, whichever is further.

        Trailing spaces before the cursor are kept: prompts end with one."""
        end = self.cols if self._wrap_pending else self.col
        return self.line(self.row)[: max(end, len(self.line(self.row).rstrip()))]

    @property
    def current_dirty(self) -> bool:
        return self.row in self._dirty

    def write(self, text: str) -> None:
        for ch in text:
            self._parser.feed(ch)

    # -- primitives used by the parser ------------------------------------------

    def put(self, ch: str) -> None:
        if self._wrap_pending and self.autowrap:
            self.carriage_return()
            self.line_feed()
        self._grid[self.row][self.col] = ch
        self._dirty.add(self.row)
        if self.col == self.cols - 1:
            self._wrap_pending = self.autowrap
        else:
            self.col += 1

    def _leave_row(self, line_feed: bool = False) -> None:
        # A line feed on an untouched row reports it only if it is blank: that
        # is an empty line, whereas passing over old text is just movement.
        if self.row in self._dirty or (line_feed and not self.line(self.row).strip()):
            self._dirty.discard(self.row)
            self.on_row_left(self.line(self.row).rstrip())

    def carriage_return(self):
        self.col, self._wrap_pending = 0, False

    def line_feed(self):
        self._leave_row(line_feed=True)
        self._wrap_pending = False
        if self.row == self.rows - 1:
            self.scroll_up(1)
        else:
            self.row += 1

    def reverse_index(self):
        self._leave_row()
        if self.row == 0:
            self.scroll_down(1)
        else:
            self.row -= 1

    def backspace(self):
        if self._wrap_pending:
            self._wrap_pending = False
        elif self.col:
            self.col -= 1

    def tab(self):
        self.col = min(self.cols - 1, (self.col // 8 + 1) * 8)

    def form_feed(self):
        self.erase_display(2)
        self.move(0, 0)

    def move(self, row: int, col: int) -> None:
        row = max(0, min(self.rows - 1, row))
        if row != self.row:
            self._leave_row()
        self.row, self.col = row, max(0, min(self.cols - 1, col))
        self._wrap_pending = False

    def _blank(self, row, a, b):
        self._grid[row][a:b] = [" "] * (b - a)

    def erase_line(self, mode: int) -> None:
        a, b = {0: (self.col, self.cols), 1: (0, self.col + 1)}.get(mode, (0, self.cols))
        self._blank(self.row, a, b)

    def erase_display(self, mode: int) -> None:
        if mode in (0, 1):
            self.erase_line(mode)
            rows = range(self.row + 1, self.rows) if mode == 0 else range(self.row)
        else:
            self._leave_row()
            rows = range(self.rows)
        for r in rows:
            self._blank(r, 0, self.cols)
            self._dirty.discard(r)

    def scroll_up(self, n: int) -> None:
        for _ in range(min(n, self.rows)):
            self._grid.pop(0)
            self._grid.append([" "] * self.cols)
        self._dirty = {r - n for r in self._dirty if r >= n}

    def scroll_down(self, n: int) -> None:
        for _ in range(min(n, self.rows)):
            self._grid.pop()
            self._grid.insert(0, [" "] * self.cols)
        self._dirty = {r + n for r in self._dirty if r + n < self.rows}

    def insert_lines(self, n: int) -> None:
        for _ in range(min(n, self.rows - self.row)):
            self._grid.pop()
            self._grid.insert(self.row, [" "] * self.cols)

    def delete_lines(self, n: int) -> None:
        for _ in range(min(n, self.rows - self.row)):
            self._grid.pop(self.row)
            self._grid.append([" "] * self.cols)

    def insert_chars(self, n: int) -> None:
        line = self._grid[self.row]
        line[self.col:self.col] = [" "] * min(n, self.cols - self.col)
        del line[self.cols:]
        self._dirty.add(self.row)

    def delete_chars(self, n: int) -> None:
        line = self._grid[self.row]
        del line[self.col:self.col + n]
        line.extend([" "] * (self.cols - len(line)))
        self._dirty.add(self.row)

    def save_cursor(self):
        self._saved = (self.row, self.col)

    def restore_cursor(self):
        self.move(*self._saved)


class AnsiParser:
    """Incremental parser: sequences may be split anywhere between writes."""

    MAX_PARAMS = 64

    def __init__(self, term: VirtualTerminal):
        self.t = term
        self.reset()

    def reset(self):
        self._state = self._ground
        self._params = ""

    def feed(self, ch: str) -> None:
        self._state(ch)

    def _ground(self, ch):
        t, code = self.t, ord(ch)
        if ch == "\x1b":
            self._state = self._escape
        elif ch == "\x9b":
            self._params, self._state = "", self._csi
        elif ch == "\r":
            t.carriage_return()
        elif ch in "\n\x0b":
            t.line_feed()
        elif ch == "\b":
            t.backspace()
        elif ch == "\t":
            t.tab()
        elif ch == "\f":
            t.form_feed()
        elif ch == "\a":
            t.on_bell()
        elif code >= 32 and code != 127 and not 0x80 <= code < 0xA0:
            t.put(ch)

    def _escape(self, ch):
        t = self.t
        self._state = self._ground
        if ch == "[":
            self._params, self._state = "", self._csi
        elif ch in "]PX^_":
            self._state = self._string
        elif ch in "()*+#% ":
            self._state = self._swallow_one
        elif ch == "\x1b":
            self._state = self._escape
        elif ch == "7":
            t.save_cursor()
        elif ch == "8":
            t.restore_cursor()
        elif ch == "D":
            t.line_feed()
        elif ch == "E":
            t.carriage_return()
            t.line_feed()
        elif ch == "M":
            t.reverse_index()
        elif ch == "c":
            t.reset()

    def _swallow_one(self, _ch):
        self._state = self._ground

    def _string(self, ch):
        """OSC, DCS ...: ignored up to BEL or ESC backslash."""
        if ch == "\a":
            self._state = self._ground
        elif ch == "\x1b":
            self._state = self._swallow_one

    def _csi(self, ch):
        if "@" <= ch <= "~":
            self._state = self._ground
            self._dispatch(ch)
        elif ch in "\x18\x1a":
            self._state = self._ground
        elif ch == "\x1b":
            self._state = self._escape
        elif ord(ch) < 32:
            self._execute_inside(ch)
        elif len(self._params) < self.MAX_PARAMS:
            self._params += ch

    def _execute_inside(self, ch):
        """Control characters inside a sequence take effect immediately (VT100)."""
        self._ground(ch)

    def _dispatch(self, final):
        t, raw = self.t, self._params
        private = raw[:1] in ("?", ">", "=", "<")
        nums = [int(p) if p.isdigit() else 0 for p in raw.lstrip("?>=<").split(";")]
        first = min(nums[0], 9999)
        n = max(1, first)
        if private:
            if raw[0] == "?" and final in "hl":
                if 7 in nums:
                    t.autowrap = final == "h"
                if 25 in nums:
                    t.cursor_visible = final == "h"
            return
        if final in "Hf":
            col = nums[1] if len(nums) > 1 else 1
            t.move(n - 1, max(1, col) - 1)
        elif final == "A":
            t.move(t.row - n, t.col)
        elif final in "Be":
            t.move(t.row + n, t.col)
        elif final in "Ca":
            t.move(t.row, t.col + n)
        elif final == "D":
            t.move(t.row, t.col - n)
        elif final == "E":
            t.move(t.row + n, 0)
        elif final == "F":
            t.move(t.row - n, 0)
        elif final in "G`":
            t.move(t.row, n - 1)
        elif final == "d":
            t.move(n - 1, t.col)
        elif final == "J":
            t.erase_display(first)
            if first == 2:
                # ANSI.SYS also homes the cursor and BBS software relies on it.
                t.move(0, 0)
        elif final == "K":
            t.erase_line(first)
        elif final == "L":
            t.insert_lines(n)
        elif final == "M":
            t.delete_lines(n)
        elif final == "@":
            t.insert_chars(n)
        elif final == "P":
            t.delete_chars(n)
        elif final == "X":
            t._blank(t.row, t.col, min(t.cols, t.col + n))
        elif final == "S":
            t.scroll_up(n)
        elif final == "T":
            t.scroll_down(n)
        elif final == "s":
            t.save_cursor()
        elif final == "u":
            t.restore_cursor()
        elif final == "n" and first == 6:
            t.on_reply(f"\x1b[{t.row + 1};{t.col + 1}R")
        elif final == "n" and first == 5:
            t.on_reply("\x1b[0n")
        elif final == "c":
            t.on_reply("\x1b[?1;0c")
        # Colours (m) and everything else have no meaning on this display.
