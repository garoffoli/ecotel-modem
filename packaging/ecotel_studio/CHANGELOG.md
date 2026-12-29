# Changelog - ECOTEL Modem Studio

## 1.1.0

* SIP telephone: register, place, answer, reject and end calls; hold; UDP or TCP; G.711.
* Fixed: on Windows, disconnecting from a BBS could hang.
* A call can be connected to the program's modem or to an ECOTEL in the coupler.

## 1.0.0

Rewritten after an audit of 0.6.2; interface now in English.

* New streaming receiver: no duplicated characters, no characters from noise.
* Phase-continuous transmitter without timing drift; queue, pause, resume, cancel.
* The input stream stays open and is muted during transmission; lost devices are reopened.
* Diagnostics, WAV recording, offline decoding, automatic analysis, self-test.
* Persistent 40-column terminal with ANSI parser; spacing is preserved.
* Telnet with correct negotiation (echo, SGA, NAWS, terminal type, binary).
* Files: encoding detection, SAUCE removal, two formatting modes, preview, progress.
