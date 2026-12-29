# Technical assessment

Scope: `ecotel_modem_studio_windows_v0.6.2.zip`, the only archive supplied.
**No ELIZATTY source was supplied**, so ELIZATTY was written new, and the bugs
reported for it could not be examined in its own code.

## Architecture of v0.6.2

One 570-line file: DSP functions, then a Tk class holding GUI, audio, telnet
and BBS re-formatting. No tests. TX and RX shared the bit layout only by
convention.

## Problems found

| # | Problem | Evidence | Now |
|---|---|---|---|
| 1 | Live RX re-decoded a sliding 4 s window every 0.9 s and guessed what was new by matching text. Cause of duplicated, missing and random characters | With a **perfect** signal the offline decoder made no errors, the live path 51-78% at 110 baud | Streaming decoder; each sample is used once |
| 2 | No carrier or tone-purity test | 38 (110 baud) and 75 (300 baud) false characters in 30 s of noise | 0 in 60 s |
| 3 | Start bit never verified, one timing estimate per frame | Code comment promised it, code did not do it | Timing is fitted for every character |
| 4 | After a bad frame a whole character time was skipped, so sync loss persisted | `i = max(i + 1, indices[-1] + 1)` | Resynchronises at the next MARK to SPACE edge |
| 5 | RX was stopped and reopened around each TX; its window needed 1.4 s to fill | `_stop_live_for_bridge` | The stream stays open and is muted |
| 6 | Telnet answered `DO` with `DONT`, answered refusals, and lost commands split between packets | `telnet_filter` | State machine, RFC 1143 rule |
| 7 | ANSI removed by regular expression per packet; leading spaces dropped; text re-flowed | `clean_bbs_text`, `_consume_bbs_text` | Terminal emulator, spacing kept |
| 8 | `Tk` variables read from worker threads; concurrent `sd.play` calls stop each other | `bbs_tx_worker`, `tx` | One TX queue; workers never touch Tk |
| 9 | Devices chosen by name alone although Windows lists a card once per audio API | `device_id` | Name plus API |

## Risks that software cannot remove

* **Windows microphone processing** (noise suppression, echo cancellation, AGC)
  removes steady tones. It fits the report "Windows shows activity but nothing
  is received".
* **Which tones the ECOTEL transmits** is unknown here. If it follows V.21 as a
  called station it sends 1650/1850 Hz. "Analyse WAV" tells.
* **CR, LF and wrapping on the ECOTEL** are unverified; see the README.

## Order of work

Modem, reception, terminal, telnet, ELIZA, windows and packaging, as requested.
