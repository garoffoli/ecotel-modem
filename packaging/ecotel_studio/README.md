# ECOTEL Modem Studio

Software modem and 40-column terminal for the ECOTEL DTS text telephone.

## Install (Windows 10/11)

1. Install Python 3.10 or later from python.org.
2. Extract the whole ZIP.
3. Run `install.bat` once (needs the Internet), then `start.bat`.

## First contact with the ECOTEL

1. **Windows sound settings, input device: turn off all enhancements** (noise
   suppression, echo cancellation, automatic gain).
2. *Audio*: choose microphone and speaker. *Modem*: 110 baud, 7E2, 980/1180 Hz.
3. Place the handset in the coupler, press **Start receiving** and type on the
   ECOTEL. Watch *Diagnostics*: the peak should stay below 0 dBFS, *Carrier*
   should say PRESENT and *Valid frames* should count.
4. If nothing is decoded, press **Record WAV**, type a line, stop, and use
   **Analyse WAV**: it tries the known speeds, framings and tone pairs.
5. Send a short text from *Terminal*.

## Sections

* **Terminal** - log and text entry. The display on top is always visible.
* **Telnet / BBS** - click the screen to type to the BBS. ECOTEL keys go to the
  BBS as typed; in *line mode* they are collected until CR or GA.
* **File transmission** - *Text document* wraps for 40 columns; *Terminal
  (exact)* changes nothing except characters that do not exist in ASCII.
  *Interpret ANSI* draws .ANS files first and sends the result.
* **Diagnostics** - meters, counters, WAV recording, decoding and analysis.

## Limitations

* Tested automatically and with simulated audio, **not with a real ECOTEL**.
* Telnet was tested against a test server, not against public BBS systems.
* How the ECOTEL treats CR and LF is unknown. The default pads rows with spaces
  to 40 columns, as v0.6.2 did. Try the other choices in *Settings*.
* The ECOTEL is not sent cursor commands. If a BBS changes a row, the whole row is sent again.
* 80-column BBS screens wrap; colours are ignored.
* A full 40-column row takes 4 s at 110 baud. *Drop unsent output* skips the queue.
* Half duplex: the microphone is ignored while sending.
* No conversion of case: if the ECOTEL shows lower case, that is the ECOTEL.

Settings: `%APPDATA%\EcotelModemStudio\settings.json`.
