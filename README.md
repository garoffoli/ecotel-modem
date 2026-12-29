# ECOTEL Modem Studio & ELIZATTY

[![Windows tests and packages](https://github.com/garoffoli/ecotel-modem/actions/workflows/windows.yml/badge.svg)](https://github.com/garoffoli/ecotel-modem/actions/workflows/windows.yml)

Put an **ECOTEL DTS text telephone** back on line, using nothing but a PC sound
card and an acoustic coupler. Two independent Windows programs:

| | |
|---|---|
| **ECOTEL Modem Studio** 1.1.0 | Software modem, 40-column terminal, BBS client, SIP telephone, file transmission |
| **ELIZATTY** 1.0.0 | Joseph Weizenbaum's 1966 ELIZA, in conversation over the telephone |

![Modem Studio connected to a BBS](docs/images/studio-bbs.png)

## ECOTEL Modem Studio

- **FSK modem**: 110 and 300 baud, 980/1180 Hz, 7E2 by default, all adjustable
- **Telnet / BBS**: browse a BBS from the ECOTEL keyboard, with ANSI screens and their spacing intact
- **SIP phone**: place and answer calls over VoIP, with the built-in modem or with the ECOTEL in the coupler
- **File transmission**: text laid out for the 40x2 display, with preview, pause and resume
- **Diagnostics**: level meters, error counters, WAV recording and automatic signal analysis

[Manual](packaging/ecotel_studio/README.md) · [Changelog](packaging/ecotel_studio/CHANGELOG.md)

<details>
<summary>Screenshot: SIP phone during a call</summary>

![SIP phone](docs/images/studio-sip.png)
</details>

## ELIZATTY

The original DOCTOR script, run by an interpreter that follows the 1966 rules.
Callers end each turn with **GA** ("go ahead"), as on a real text telephone. It
also works without any hardware: just type.

![ELIZATTY](docs/images/elizatty.png)

[Manual](packaging/elizatty/README.md) · [Changelog](packaging/elizatty/CHANGELOG.md) · [Sources and fidelity](docs/ELIZA.md)

## Getting started

**Stand-alone programs, no Python needed:** open the latest successful
[Windows build](https://github.com/garoffoli/ecotel-modem/actions/workflows/windows.yml)
and download `EcotelModemStudio-exe` or `ELIZATTY-exe` (GitHub sign-in required;
builds expire).

**From source**, with Python 3.10 or later:

```
python -m pip install -r requirements.txt
python apps/run_studio.py
python apps/run_elizatty.py
```

> [!IMPORTANT]
> Turn off all microphone enhancements in the Windows sound settings. Noise
> suppression and echo cancellation remove modem tones.

## How well does it work?

Character errors on synthetic audio, 332 characters per measurement:

| Signal-to-noise ratio | 110 baud | 300 baud |
|---|---|---|
| Clean to -3 dB | 0% | 0% |
| -6 dB | 0.30% | 1.52% |

The automated tests cover the modem, terminal, telnet, SIP (including calls
through an Asterisk PBX) and ELIZA, which matches all 114 recorded exchanges.
They use simulated audio: no automated test involves a real ECOTEL, sound card
or commercial SIP provider. Method and full results: [the modem](docs/MODEM.md).

## Development

| Folder | Contents |
|---|---|
| `apps/` | the two programs |
| `ttylib/` | the modem library they share |
| `tests/` | automated tests |
| `tools/` | benchmark and release builder |
| `packaging/` | manuals and changelogs shipped with each program |
| `docs/` | [modem](docs/MODEM.md), [ELIZA](docs/ELIZA.md), [audit of v0.6.2](docs/ASSESSMENT.md) |

```
python -m pip install pytest
python -m pytest tests
python tools/build_release.py
```

The last command writes the release ZIPs to `dist/`. Tests that need Asterisk
or a display are skipped when it is missing.

## Credits

ELIZA and DOCTOR are by Joseph Weizenbaum (*Communications of the ACM*, January
1966). The script transcription and test conversations come from Anthony Hay's
[ELIZA](https://github.com/anthay/ELIZA) (CC0). Details in [docs/ELIZA.md](docs/ELIZA.md).

This project was vibecoded.
