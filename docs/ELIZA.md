# ELIZA: sources, fidelity, deviations

## Sources

* J. Weizenbaum, "ELIZA - A Computer Program For the Study of Natural Language
  Communication Between Man And Machine", *CACM* 9(1), January 1966. Its
  appendix is the DOCTOR script.
* `doctor_1966.txt`: transcription of that appendix by Anthony Hay, unmodified,
  from <https://github.com/anthay/ELIZA> (repository licence CC0 1.0). The 1966
  article is copyright ACM; the CC0 dedication is the transcriber's.
* The MAD-SLIP listing found in Weizenbaum's MIT papers, in Hay's
  transcription. It settled the LIMIT counter, BUT as a delimiter, the HASH
  choice of MEMORY rules and the four built-in messages.

`eliza_engine.py` is a new Python interpreter for the script format. It follows
the behaviour of Hay's CC0 C++ reconstruction.

## Implemented as in 1966

Keyword stack and ranks, first-clause rule, word substitution, decomposition
(0, n, literal, `(*...)`, `(/...)`), reassembly in rotation, equivalence links,
PRE, NEWKEY, DLIST tags, MEMORY selected by SLIP `HASH` and recalled only when
LIMIT is 4, NONE.

## Evidence

114 of 114 exchanges in `tests/fixtures/eliza_conversations.json` match: the
complete conversation printed in the paper (15), and three sets by Hay that
exercise the script. The fixtures were taken from his test suite as text; his
program itself was not run side by side.

## Deviations

* The MAD-SLIP listing is an *earlier* version: it has no NEWKEY, PRE or
  keystack. Those follow the paper. No listing of the exact 1966 program is known.
* `?` and `!` count as a period, `:` and `;` as a comma: the IBM 7094 had none of them.
* The `+` command (editing the script while talking) is not implemented.
* Following links is capped at 500 steps.
* The two spaces in "DO.  PLEASE" are sent as one.
* GA/SK handling and the final "GA" belong to the telephone, not to ELIZA.
* "YOU ARE ... WAS BORN" style grammar and the misspelling APOLIGIZE are original.
