"""Joseph Weizenbaum's ELIZA (1966), driven by an original-format script.

This is an interpreter for the script language published in "ELIZA - A
Computer Program For the Study of Natural Language Communication Between Man
And Machine", CACM 9(1), January 1966.  References like [p.37] are to that
paper.  Two mechanisms the paper only hints at come from the MAD-SLIP source
found in Weizenbaum's MIT papers:

* "a certain counting mechanism" [p.41] is LIMIT, which cycles 1..4; memories
  are recalled only while it is 4;
* the MEMORY rule is not picked at random but by the SLIP function HASH
  applied to the last machine word of the input.

The interpretation follows Anthony Hay's CC0-licensed reconstruction
(github.com/anthay/ELIZA).  Known deviations: docs/ELIZA.md.
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field

DELIMITERS = (",", ".", "BUT")  # BUT is in the MAD-SLIP source, not in the paper
# Printed by the original program on script errors, selected by LIMIT.
NOMATCH = ("PLEASE CONTINUE", "HMMM", "GO ON , PLEASE", "I SEE")
MAX_LINKS = 500


class ScriptError(ValueError):
    pass


# -- script reader --------------------------------------------------------------


def _tokens(text):
    text = re.sub(r";[^\n]*", " ", text)
    # "=" is a symbol of its own: "(=WHAT)" and "(= EVERYONE)" mean the same.
    return re.findall(r"[()=]|[^\s()=]+", text)


def _parse(tokens):
    stack, top = [], []
    for tok in tokens:
        if tok == "(":
            stack.append(top)
            top = []
        elif tok == ")":
            if not stack:
                raise ScriptError("Unbalanced ')' in script.")
            stack[-1].append(top)
            top = stack.pop()
        else:
            top.append(tok)
    if stack:
        raise ScriptError("Missing ')' in script.")
    return top


@dataclass
class Transformation:
    decomposition: list
    reassembly: list
    next: int = 0  # reassembly rules are used in rotation [p.41]


@dataclass
class Rule:
    keyword: str
    substitute: str = ""
    rank: int = 0
    tags: list = field(default_factory=list)
    transformations: list = field(default_factory=list)
    link: str = ""

    @property
    def is_key(self) -> bool:
        """Has transformations; otherwise it only substitutes a word or carries tags."""
        return bool(self.transformations or self.link)


@dataclass
class Script:
    hello: str
    rules: dict
    memory_keyword: str
    memory: list  # exactly four (decomposition, reassembly) pairs

    @classmethod
    def parse(cls, text: str) -> "Script":
        items = _parse(_tokens(text))
        lists = [i for i in items if isinstance(i, list)]
        if not lists:
            raise ScriptError("The script is empty.")
        rules, memory_keyword, memory = {}, "", []
        for item in lists[1:]:
            if not item:
                break  # "()" ends the script
            if item[0] == "MEMORY":
                memory_keyword = item[1]
                for m in item[2:]:
                    eq = m.index("=")
                    memory.append((_pattern(m[:eq]), m[eq + 1:]))
            else:
                rule = _rule(item)
                rules[rule.keyword] = rule
        if "NONE" not in rules:
            raise ScriptError("The script has no NONE rule.")
        if len(memory) != 4:
            raise ScriptError("The MEMORY rule must have four transformations.")
        return cls(" ".join(lists[0]), rules, memory_keyword, memory)


def _pattern(items) -> list:
    """Numbers become int; "(*A B)" and "(/TAG)" become ("*"|"/", words)."""
    out = []
    for i in items:
        if isinstance(i, list):
            words = " ".join(i)
            if words[:1] not in ("*", "/"):
                raise ScriptError(f"Unknown pattern element ({words}).")
            out.append((words[0], tuple(words[1:].split())))
        else:
            out.append(int(i) if i.isdigit() else i)
    return out


def _rule(item) -> Rule:
    rule = Rule(item[0])
    i = 1
    if item[i:i + 1] == ["="]:
        rule.substitute = item[i + 1]
        i += 2
    while i < len(item):
        part = item[i]
        if part == "DLIST":
            i += 1
            rule.tags = " ".join(item[i]).replace("/", " ").split()
        elif isinstance(part, str) and part.isdigit():
            rule.rank = int(part)
        elif isinstance(part, list) and part[:1] == ["="]:
            rule.link = part[1]
        elif isinstance(part, list) and part and isinstance(part[0], list):
            rule.transformations.append(Transformation(_pattern(part[0]), part[1:]))
        else:
            raise ScriptError(f"Cannot understand {part!r} in rule {rule.keyword}.")
        i += 1
    return rule


# -- the SLIP functions ELIZA is built on -------------------------------------------


def ymatch(pattern, words, tags):
    """Decompose ``words`` by ``pattern``; list of word lists, or None.

    0 matches any number of words (as few as possible), n exactly n words."""
    parts = [None] * len(pattern)

    def match(p, w):
        if p == len(pattern):
            return w == len(words)
        item = pattern[p]
        if item == 0:
            if p == len(pattern) - 1:
                parts[p] = words[w:]
                return True
            for end in range(w, len(words) + 1):
                if match(p + 1, end):
                    parts[p] = words[w:end]
                    return True
            return False
        n = item if isinstance(item, int) else 1
        if w + n > len(words):
            return False
        if isinstance(item, str) and words[w] != item:
            return False
        if isinstance(item, tuple):
            kind, names = item
            allowed = names if kind == "*" else [x for n_ in names for x in tags.get(n_, ())]
            if words[w] not in allowed:
                return False
        if not match(p + 1, w + n):
            return False
        parts[p] = words[w:w + n]
        return True

    return parts if match(0, 0) else None


def assemble(rule, parts):
    out = []
    for r in rule:
        if isinstance(r, str) and r.isdigit():
            n = int(r)
            out += parts[n - 1] if 1 <= n <= len(parts) else ["HMMM"]
        else:
            out.append(r)
    return out


_BCD = {c: i for i, c in enumerate(
    "0123456789\0='\0\0\0+ABCDEFGHI\0.)\0\0\0-JKLMNOPQR\0$*\0\0\0 /STUVWXYZ\0,(\0\0\0") if c != "\0"}


def last_cell(word: str) -> int:
    """The last six-character machine word of ``word`` in IBM 7094 BCD."""
    chunk = word[(len(word) - 1) // 6 * 6:] if word else ""
    value = 0
    for ch in chunk.ljust(6):
        value = value << 6 | _BCD.get(ch, ord(ch) & 0x3F)
    return value


def slip_hash(datum: int, bits: int) -> int:
    """SLIP HASH: the middle ``bits`` bits of the 35-bit magnitude squared."""
    magnitude = datum & 0x7FFFFFFFF
    return magnitude * magnitude >> (35 - bits // 2) & ((1 << bits) - 1)


# -- ELIZA --------------------------------------------------------------------------

_INPUT_MAP = {**dict.fromkeys("\u2019", "'"), **dict.fromkeys("!?", "."),
              **dict.fromkeys(":;\u2013\u2014", ","),
              **dict.fromkeys("\u2018`\"\u00ab\u00bb\u201a\u201b\u201c\u201d\u201e\u201f\u2039\u203a\u00a1\u00bf", " ")}


def split_input(text: str) -> list[str]:
    """Upper-case words; comma and period stand alone.

    The IBM 7094 had no ? ! : or ; so they are mapped to its . and ,"""
    text = "".join(_INPUT_MAP.get(c, c) for c in text).upper()
    return re.findall(r"[,.]|[^\s,.]+", text)


class Eliza:
    def __init__(self, script_text: str):
        self._source = script_text
        self.reset()

    def reset(self) -> None:
        """A new patient: rotation, memories and LIMIT start afresh."""
        self.script = Script.parse(self._source)
        self.rules = self.script.rules
        self.tags: dict[str, list] = {}
        for rule in self.rules.values():
            for tag in rule.tags:
                self.tags.setdefault(tag, []).append(rule.keyword)
        self.limit = 1
        self.memories: deque[str] = deque()
        self.trace: list[str] = []

    @property
    def hello(self) -> str:
        return self.script.hello

    def respond(self, text: str) -> str:
        self.trace = []
        self.limit = self.limit % 4 + 1
        words, keys = self._scan(split_input(text))
        self.trace.append(f"INPUT {' '.join(words)}; KEYSTACK {' '.join(keys) or '-'}; LIMIT {self.limit}")

        if not keys and self.limit == 4 and self.memories:
            self.trace.append("MEMORY RECALLED")
            return self.memories.popleft()

        for _ in range(MAX_LINKS):
            if not keys:
                break
            key = keys.popleft()
            rule = self.rules.get(key)
            if rule is None:
                return NOMATCH[self.limit - 1]
            self._memorize(key, words)
            result, value = self._transform(rule, words)
            if result == "done":
                return " ".join(value)
            if result == "fail":
                return NOMATCH[self.limit - 1]
            if result == "link":
                keys.appendleft(value)
            elif result == "pre":
                words, link = value
                keys.appendleft(link)
            # "newkey": carry on with the next keyword of the keystack
        _, value = self._transform(self.rules["NONE"], words)
        return " ".join(value)

    def _scan(self, words):
        """Build the keystack and substitute words, for one clause only [p.37-39]."""
        keys: deque[str] = deque()
        out: list[str] = []
        top_rank = 0
        for word in words:
            if word in DELIMITERS:
                if keys:
                    break       # everything after the first clause with a keyword is ignored
                out = []        # nothing useful so far: drop the clause, go on scanning
                continue
            rule = self.rules.get(word) if word != "NONE" else None
            if rule:
                if rule.is_key:
                    if rule.rank > top_rank:
                        keys.appendleft(word)
                        top_rank = rule.rank
                    else:
                        keys.append(word)
                word = rule.substitute or word
            out.append(word)
        return out, keys

    def _memorize(self, key, words):
        if key != self.script.memory_keyword or not words:
            return
        pattern, rule = self.script.memory[slip_hash(last_cell(words[-1]), 2)]
        parts = ymatch(pattern, words, self.tags)
        if parts is not None:
            self.memories.append(" ".join(assemble(rule, parts)))
            self.trace.append(f"MEMORIZED {self.memories[-1]}")

    def _transform(self, rule, words):
        for t in rule.transformations:
            parts = ymatch(t.decomposition, words, self.tags)
            if parts is None:
                continue
            chosen = t.reassembly[t.next]
            t.next = (t.next + 1) % len(t.reassembly)
            self.trace.append(f"{rule.keyword}: {_show(t.decomposition)} -> {_show(chosen)}")
            if chosen == ["NEWKEY"]:
                return "newkey", None
            if chosen[:1] == ["="]:
                return "link", chosen[1]
            if chosen[:1] == ["PRE"]:
                return "pre", (assemble(chosen[1], parts), chosen[2][1])
            return "done", assemble(chosen, parts)
        if rule.link:
            self.trace.append(f"{rule.keyword}: (={rule.link})")
            return "link", rule.link
        return "fail", None


def _show(item) -> str:
    if isinstance(item, tuple):
        return f"({item[0]}{' '.join(item[1])})"
    return "(" + " ".join(_show(i) if isinstance(i, (list, tuple)) else str(i) for i in item) + ")"
