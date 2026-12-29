import json
from pathlib import Path

import pytest

from elizatty.eliza_engine import (NOMATCH, Eliza, Script, ScriptError, assemble, last_cell, slip_hash,
                                   split_input, ymatch)

HERE = Path(__file__).parent
SCRIPT = (HERE.parent / "apps/elizatty/doctor_1966.txt").read_text("utf-8")
TALKS = json.loads((HERE / "fixtures/eliza_conversations.json").read_text("utf-8"))


@pytest.fixture
def eliza():
    return Eliza(SCRIPT)


def test_the_1966_cacm_conversation(eliza):
    """The conversation printed in Weizenbaum's paper, word for word, memory included."""
    for said, reply in TALKS["cacm_1966"] + TALKS["continuation"]:
        assert eliza.respond(said) == reply


@pytest.mark.parametrize("name", ["turing", "comprehensive"])
def test_reference_conversations(eliza, name):
    for said, reply in TALKS[name]:
        assert eliza.respond(said) == reply


def test_opening_and_example(eliza):
    assert eliza.hello == "HOW DO YOU DO. PLEASE TELL ME YOUR PROBLEM"
    assert eliza.respond("I FEEL FINE") == "TELL ME MORE ABOUT SUCH FEELINGS"
    assert eliza.respond("i feel fine") == "DO YOU OFTEN FEEL FINE"


def test_script_contents():
    s = Script.parse(SCRIPT)
    assert s.rules["COMPUTER"].rank == 50 and s.rules["MY"].substitute == "YOUR"
    assert s.rules["MACHINES"].link == s.rules["EVERYBODY"].link.replace("EVERYONE", "COMPUTER") == "COMPUTER"
    assert not s.rules["FEEL"].is_key and s.rules["FEEL"].tags == ["BELIEF"]
    assert s.memory_keyword == "MY" and len(s.memory) == 4


def test_equivalence_classes(eliza):
    assert sorted(eliza.tags["BELIEF"]) == ["BELIEVE", "FEEL", "THINK", "WISH"]
    assert set(eliza.tags["FAMILY"]) == {"MOTHER", "MOM", "DAD", "FATHER", "SISTER", "BROTHER", "WIFE", "CHILDREN"}


def test_keyword_rank_beats_position(eliza):
    assert eliza.respond("my computer is slow") == "DO COMPUTERS WORRY YOU"


def test_decomposition():
    tags = {"FAMILY": ["MOTHER"]}
    w = "IT SEEMS THAT YOU HATE ME".split()
    assert ymatch([0, "YOU", 0, "ME"], w, tags) == [["IT", "SEEMS", "THAT"], ["YOU"], ["HATE"], ["ME"]]
    assert ymatch([1, 2, 0], w, tags) == [["IT"], ["SEEMS", "THAT"], ["YOU", "HATE", "ME"]]
    assert ymatch([0, ("/", ("FAMILY",)), 0], ["MY", "MOTHER"], tags) == [["MY"], ["MOTHER"], []]
    assert ymatch([0, ("*", ("SAD",)), 0], ["GLAD"], tags) is None
    assert ymatch([0, "A", 0], ["A", "B", "A"], tags) == [[], ["A"], ["B", "A"]]  # shortest first
    assert assemble(["WHY", "3", "9"], [["A"], ["B"], ["C", "D"]]) == ["WHY", "C", "D", "HMMM"]


def test_pre_transformation(eliza):
    # YOU'RE -> I'M -> PRE (I ARE 3) (=YOU)
    assert eliza.respond("You're clever") == "WHAT MAKES YOU THINK I AM CLEVER"
    assert "PRE" in " ".join(eliza.trace)


def test_newkey_falls_to_the_next_keyword(eliza):
    # REMEMBER (rank 5) matches only (0) -> NEWKEY -> the next key, MY
    assert eliza.respond("remember my dog") == "YOUR DOG"
    # nothing left on the keystack -> NONE
    assert Eliza(SCRIPT).respond("remember") == "I AM NOT SURE I UNDERSTAND YOU FULLY"


def test_memory_only_when_limit_is_4(eliza):
    eliza.respond("my boyfriend made me come here")        # LIMIT 2, memory stored
    assert eliza.respond("xyz") == "I AM NOT SURE I UNDERSTAND YOU FULLY"  # LIMIT 3
    assert eliza.respond("xyz").endswith("YOUR BOYFRIEND MADE YOU COME HERE")  # LIMIT 4
    assert eliza.respond("xyz") == "PLEASE GO ON" and not eliza.memories


def test_slip_hash_documented_values():
    assert slip_hash(last_cell("ALWAYS"), 7) == 14  # stated in the paper, p.38
    assert slip_hash(last_cell("HERE"), 2) == 3     # needed for the published conversation
    assert last_cell("INVENTED") == 0o252460606060


def test_clause_delimiters(eliza):
    assert split_input("Well, it's true. OK?") == ["WELL", ",", "IT'S", "TRUE", ".", "OK", "."]
    # only the first clause that contains a keyword counts; BUT also delimits
    assert eliza.respond("It is raining. I am sad but my computer works").endswith("YOU ARE SAD")


def test_broken_scripts_and_odd_input(eliza):
    for bad in ("", "(HI", "(HI) (NONE ((0) (X)))", "(HI))"):
        with pytest.raises(ScriptError):
            Script.parse(bad)
    for odd in ("", "   ", "((((", "???", "\x00", "ü é", "NONE", "1 2 3 0", "I " * 500):
        assert eliza.respond(odd)
    assert eliza.respond("x") not in NOMATCH


def test_reset_forgets(eliza):
    first = [eliza.respond("hello my friend") for _ in range(3)]
    eliza.reset()
    assert [eliza.respond("hello my friend") for _ in range(3)] == first
