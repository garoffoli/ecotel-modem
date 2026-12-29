# ELIZATTY

Joseph Weizenbaum's ELIZA with the original 1966 DOCTOR script, on a text telephone.

## Install (Windows 10/11)

1. Install Python 3.10 or later from python.org.
2. Extract the whole ZIP.
3. Run `install.bat` once (needs the Internet), then `start.bat`.

## Without a telephone

Type `I FEEL FINE` and press Enter. Nothing is transmitted unless *Also
transmit replies* is ticked.

## With the ECOTEL

1. **Windows sound settings, input device: turn off all enhancements** (noise
   suppression, echo cancellation, automatic gain).
2. *Line and audio*: choose devices; 110 baud, 7E2.
3. **Start listening**, then **Send greeting** if ELIZA should speak first.
4. Type on the ECOTEL and end with **GA**. The reply also ends with GA.

The line above the input box shows text received so far. ELIZA answers only
after GA. Because GA can begin a word (GARDEN), a GA with nothing after it is
accepted after 1.5 s without another character. Silence without GA never ends a turn. If
the GA was damaged, press **Treat as GA**. SK ends the conversation and ELIZA forgets it.

## Limitations

* Tested automatically and with simulated audio, **not with a real ECOTEL**.
* Replies longer than 40 characters wrap where the ECOTEL wraps them, possibly inside a word.
* Fidelity and deviations: `docs/ELIZA.md`. Modem details: `docs/MODEM.md`.

Settings: `%APPDATA%\ELIZATTY\settings.json`.
