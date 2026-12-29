# The modem

`Framing` and `ModemConfig` are the single definition of the line for both directions.

## Receiver

1. **Front end** - shift the tone pair to 0 Hz, low-pass, decimate to about 16 samples per bit.
2. **Integrals** - running correlation with MARK and SPACE, energy, and a
   frequency discriminator. Any window, at any fractional position, costs one subtraction.
3. **Start candidate** - SPACE dominates over one bit length.
4. **Timing fit** - 22 start instants x 7 bit lengths (+/-3.6 %) are scored for the whole character.
5. **Decision** - each bit: larger correlation over the full bit.
6. **Validation** - start bit is a real SPACE tone of matching strength, first
   stop bit is MARK, parity, and tone confidence above the threshold.

*Confidence* is the share of in-band energy explained by pure tones: near 100 %
for a modem, about 50 % for noise. Below the threshold (62 %) a candidate is
counted as "noise rejected", not as a framing error.

### Why this method

Alternatives were measured, not assumed. Correlation (equivalent to Goertzel
over one bit) makes the best *bit decisions*: with ideal timing there were no
errors at 0 dB. But at 300 baud the tones are only 0.67 x baud apart and
correlation is nearly blind to *timing*: used alone it gave 5.6 % character
errors at 0 dB. A frequency discriminator has sharp edges. Combining the two
gave 0 %.

Only the first stop bit is mandatory, as in a hardware UART. A receiver set to
7E2 therefore also accepts 7E1.

## Results (synthetic audio, 332 characters each, `python tools/benchmark.py`)

SNR is measured over 0-22 kHz; in the modem's own bandwidth it is much higher.

| Baud | SNR dB | CER | FER | Valid frames | Latency | Speed | v0.6.2 live CER |
|---|---|---|---|---|---|---|---|
| 110 | clean | 0.00% | 0.00% | 100.0% | 15 ms | 11x | 51% |
| 110 | 20 | 0.00% | 0.00% | 100.0% | 15 ms | 10x | 51% |
| 110 | 10 | 0.00% | 0.00% | 100.0% | 15 ms | 10x | 51% |
| 110 | 3 | 0.00% | 0.00% | 100.0% | 15 ms | 10x | 51% |
| 110 | 0 | 0.00% | 0.00% | 100.0% | 15 ms | 8x | 51% |
| 110 | -3 | 0.00% | 0.00% | 100.0% | 16 ms | 9x | 51% |
| 110 | -6 | 0.30% | 0.30% | 99.7% | 16 ms | 16x | 51% |
| 300 | clean | 0.00% | 0.00% | 100.0% | 8 ms | 8x | 0% |
| 300 | 20 | 0.00% | 0.00% | 100.0% | 8 ms | 4x | 1% |
| 300 | 10 | 0.00% | 0.00% | 100.0% | 8 ms | 5x | 1% |
| 300 | 3 | 0.00% | 0.00% | 100.0% | 8 ms | 8x | 1% |
| 300 | 0 | 0.00% | 0.00% | 100.0% | 8 ms | 6x | 1% |
| 300 | -3 | 0.00% | 0.00% | 100.0% | 8 ms | 6x | 25% |
| 300 | -6 | 1.52% | 1.52% | 98.8% | 8 ms | 6x | 34% |

At 300 baud v0.6.2 was good in mid-message but kept emitting damaged fragments
after a message ended: 91 % CER on a single 82-character message at 10 dB.

Also tested without errors: 8-48 kHz sampling, amplitude 0.003-0.9, clipping,
sender clock +/-3 %, tones off by +/-20 Hz, 5 ms echo, gaps between characters, one
carrier burst per character, any audio block size.

**None of this is a test with an ECOTEL.** Handset frequency response, room
noise and the coupler's mechanics are not modelled.
