import numpy as np
import pytest
from signals import PANGRAM, RATE, cer, line, padded, raw_bits, with_noise

from ttylib.modem_config import ModemConfig
from ttylib.rx_decoder import FskDecoder, decode_all, to_text
from ttylib.serial_framing import COMMON_FRAMINGS, Framing
from ttylib.tx_encoder import Modulator, encode_message

BAUDS = (110, 300)


def rx(samples, config, rate=RATE, **kw):
    chars, stats = decode_all(samples, rate, config, **kw)
    return to_text(chars, "~"), stats


# -- framing ----------------------------------------------------------------------


def test_7e2_letter_a_bit_by_bit():
    # 'A' = 0x41 = 1000001: start, LSB first, even parity 0, two stops
    assert Framing.parse("7E2").encode(0x41) == [0, 1, 0, 0, 0, 0, 0, 1, 0, 1, 1]


@pytest.mark.parametrize("name", COMMON_FRAMINGS)
def test_framing_round_trip_and_parity(name):
    f = Framing.parse(name)
    for code in range(1 << f.data_bits):
        bits = f.encode(code)
        assert len(bits) == f.total_bits
        assert f.decode(bits[1:]) == (code, True)
        if f.parity != "N":
            bits[1] ^= 1
            assert f.decode(bits[1:])[1] is False


@pytest.mark.parametrize("bad", ["", "7X1", "9N1", "7E3", "E72"])
def test_bad_framing_rejected(bad):
    with pytest.raises(ValueError):
        Framing.parse(bad)


# -- transmitter ----------------------------------------------------------------------


def test_tx_timing_never_drifts():
    cfg = ModemConfig(baud=110, preamble_ms=300, postamble_ms=300)
    n = 5000
    s = encode_message("U" * n, cfg, RATE)
    assert abs(len(s) - RATE * (0.6 + n * 11 / 110)) <= 1


def test_tx_never_clips_and_phase_is_continuous():
    cfg = ModemConfig(baud=300, amplitude=0.9)
    s = encode_message(PANGRAM, cfg, RATE)
    assert np.abs(s).max() <= 0.9 + 1e-6
    # No step may exceed the steepest slope of the higher tone.
    assert np.abs(np.diff(s)).max() <= 0.9 * 2 * np.pi * 1180 / RATE * 1.01


def test_tx_gap_is_mark():
    cfg = ModemConfig(baud=300, char_gap_ms=2)
    m = Modulator(cfg, RATE)
    total = sum(len(m.char(65)) for _ in range(100))
    assert abs(total - RATE * 100 * (11 / 300 + 0.002)) <= 1


def test_unencodable_text_is_an_error():
    with pytest.raises(ValueError):
        encode_message("caffè", ModemConfig())


# -- receiver: clean ----------------------------------------------------------------------


@pytest.mark.parametrize("baud", BAUDS)
@pytest.mark.parametrize("framing", ["7E2", "7E1", "7N1"])
def test_clean_round_trip(baud, framing):
    cfg = ModemConfig(baud=baud, framing=framing)
    text, st = rx(line(PANGRAM, cfg), cfg)
    assert text == PANGRAM
    assert (st.valid_frames, st.invalid_frames) == (len(PANGRAM), 0)
    assert st.mark_hz == pytest.approx(980, abs=3) and st.space_hz == pytest.approx(1180, abs=3)
    assert st.baud == pytest.approx(baud, rel=0.015)


@pytest.mark.parametrize("baud", BAUDS)
def test_all_7bit_codes(baud):
    cfg = ModemConfig(baud=baud)
    every = "".join(map(chr, range(128)))
    assert rx(line(every, cfg), cfg)[0] == every


@pytest.mark.parametrize("rate", [8000, 16000, 22050, 48000])
def test_sample_rates(rate):
    for baud in BAUDS:
        cfg = ModemConfig(baud=baud)
        assert rx(line(PANGRAM, cfg, rate, snr_db=15), cfg, rate)[0] == PANGRAM


@pytest.mark.parametrize("baud", BAUDS)
def test_repeated_characters_are_neither_merged_nor_multiplied(baud):
    cfg = ModemConfig(baud=baud)
    text = "AAAAAAAAAA BOOKKEEPER 1111111111 GAGAGA"
    assert rx(line(text, cfg, snr_db=15), cfg)[0] == text


# -- receiver: continuity ---------------------------------------------------------------------


@pytest.mark.parametrize("baud", BAUDS)
def test_output_does_not_depend_on_block_size(baud):
    cfg = ModemConfig(baud=baud)
    s = line(PANGRAM, cfg, snr_db=3)
    reference = decode_all(s, RATE, cfg, block=len(s))[0]
    for block in (37, 512, 4096, 30011):
        got = decode_all(s, RATE, cfg, block=block)[0]
        assert [(c.code, c.parity_ok) for c in got] == [(c.code, c.parity_ok) for c in reference]
        assert np.allclose([c.time for c in got], [c.time for c in reference], atol=1e-6)


@pytest.mark.parametrize("baud", BAUDS)
def test_message_in_separate_bursts(baud):
    """Carrier drops between characters, as when someone types slowly."""
    cfg = ModemConfig(baud=baud, preamble_ms=40, postamble_ms=20)
    s = np.concatenate([padded(encode_message(c, cfg, RATE), seconds=0.3) for c in "HELLO GA"])
    assert rx(with_noise(s, 10), cfg)[0] == "HELLO GA"


@pytest.mark.parametrize("baud", BAUDS)
def test_consecutive_transmissions_one_decoder(baud):
    cfg = ModemConfig(baud=baud)
    dec, out = FskDecoder(cfg, RATE), []
    for i in range(6):
        out += dec.push(line(f"MESSAGE {i} GA ", cfg, snr_db=10, seed=i))
    out += dec.flush()
    assert to_text(out) == "".join(f"MESSAGE {i} GA " for i in range(6))
    assert all(b.time > a.time for a, b in zip(out, out[1:]))


def test_no_garbage_when_the_carrier_appears():
    for baud in BAUDS:
        cfg = ModemConfig(baud=baud)
        for seed in range(25):
            assert rx(line("GA", cfg, snr_db=10, seed=seed), cfg)[0] == "GA"


def test_latency_is_a_few_bits():
    """A character is delivered soon after its last bit, without waiting for silence."""
    for baud in BAUDS:
        cfg = ModemConfig(baud=baud, preamble_ms=300, postamble_ms=2000)
        s = encode_message("A", cfg, RATE)
        dec, block = FskDecoder(cfg, RATE), 128
        for i in range(0, len(s), block):
            if dec.push(s[i:i + block]):
                break
        delay_bits = ((i + block) / RATE - 0.3 - 11 / baud) * baud
        assert 0 <= delay_bits < 4


# -- receiver: errors ---------------------------------------------------------------------------


@pytest.mark.parametrize("baud", BAUDS)
def test_parity_error_is_flagged_and_sync_kept(baud):
    cfg = ModemConfig(baud=baud)
    f = cfg.frame
    bits = f.encode(65) + f.encode(66) + f.encode(67)
    bits[11 + 3] ^= 1  # one data bit of the second character
    chars, st = decode_all(raw_bits(bits, cfg), RATE, cfg)
    assert [c.parity_ok for c in chars] == [True, False, True]
    assert to_text(chars, "?") == "A?C"
    assert (st.valid_frames, st.parity_errors, st.framing_errors) == (2, 1, 0)


@pytest.mark.parametrize("baud", BAUDS)
def test_bad_stop_bit_is_rejected_and_reception_recovers(baud):
    cfg = ModemConfig(baud=baud)
    f = cfg.frame
    broken = f.encode(0x55)[:9] + [0, 0]  # SPACE where both stop bits belong
    bits = f.encode(65) + broken + [1] * 12 + f.encode(66) + f.encode(67)
    chars, st = decode_all(raw_bits(bits, cfg), RATE, cfg)
    assert to_text(chars, "?")[0] == "A" and to_text(chars, "?")[-2:] == "BC"
    assert st.framing_errors >= 1


def test_continuous_space_is_not_text():
    cfg = ModemConfig(baud=110)
    chars, st = decode_all(raw_bits([0] * 200 + [1] * 20 + cfg.frame.encode(65), cfg), RATE, cfg)
    assert to_text(chars) == "A"


@pytest.mark.parametrize("baud", BAUDS)
def test_noise_produces_no_characters(baud):
    cfg = ModemConfig(baud=baud)
    noise = np.random.default_rng(3).normal(0, 0.1, RATE * 60)
    assert decode_all(noise, RATE, cfg)[0] == []


def test_silence_tones_and_garbage_input():
    cfg = ModemConfig()
    t = np.arange(RATE * 5) / RATE
    for x in (np.zeros(RATE * 5), 0.3 * np.sin(2 * np.pi * 980 * t), 0.3 * np.sin(2 * np.pi * 440 * t),
              0.3 * np.sin(2 * np.pi * 1180 * t), np.full(RATE, np.nan)):
        assert decode_all(x, RATE, cfg)[0] == []


# -- receiver: impairments --------------------------------------------------------------------------


@pytest.mark.parametrize("baud,snr,limit", [(110, 10, 0), (110, 0, 0), (110, -3, 0.005), (300, 10, 0),
                                            (300, 0, 0.005), (300, -3, 0.02)])
def test_noise_performance(baud, snr, limit):
    cfg = ModemConfig(baud=baud)
    text = PANGRAM * 4
    assert cer(text, rx(line(text, cfg, snr_db=snr, seed=7), cfg)[0]) <= limit


@pytest.mark.parametrize("amplitude", [0.003, 0.03, 0.9])
def test_amplitudes(amplitude):
    for baud in BAUDS:
        cfg = ModemConfig(baud=baud)
        s = with_noise(line(PANGRAM, cfg), 15) * amplitude / 0.25
        assert rx(s, cfg)[0] == PANGRAM


def test_clipped_input():
    for baud in BAUDS:
        cfg = ModemConfig(baud=baud)
        assert rx(np.clip(line(PANGRAM, cfg, snr_db=20) * 30, -1, 1), cfg)[0] == PANGRAM


@pytest.mark.parametrize("factor", [0.97, 0.985, 1.015, 1.03])
def test_sender_clock_error(factor):
    for baud in BAUDS:
        cfg = ModemConfig(baud=baud)
        assert rx(line(PANGRAM, cfg.with_(baud=baud * factor), snr_db=10), cfg)[0] == PANGRAM


@pytest.mark.parametrize("offset", [-20, 20])
def test_tone_frequency_error(offset):
    for baud in BAUDS:
        cfg = ModemConfig(baud=baud)
        sent = cfg.with_(mark_hz=980 + offset, space_hz=1180 + offset)
        text, st = rx(line(PANGRAM, sent, snr_db=10), cfg)
        assert text == PANGRAM
        assert st.mark_hz == pytest.approx(980 + offset, abs=6)


def test_echo():
    for baud in BAUDS:
        cfg = ModemConfig(baud=baud)
        s = line(PANGRAM, cfg)
        d = int(0.005 * RATE)
        s[d:] += 0.4 * s[:-d].copy()
        assert rx(with_noise(s, 15), cfg)[0] == PANGRAM


def test_sender_with_gaps_or_one_stop_bit():
    for baud in BAUDS:
        cfg = ModemConfig(baud=baud)
        for sent in (cfg.with_(char_gap_ms=2), cfg.with_(char_gap_ms=37.3), cfg.with_(framing="7E1")):
            assert rx(line(PANGRAM, sent, snr_db=15), cfg)[0] == PANGRAM


def test_long_message():
    cfg = ModemConfig(baud=300)
    text = PANGRAM * 40
    got, st = rx(line(text, cfg, snr_db=10), cfg)
    assert got == text and st.valid_percent == 100


def test_other_v21_channel():
    cfg = ModemConfig(baud=300, rx_mark_hz=1650, rx_space_hz=1850)
    assert rx(line(PANGRAM, ModemConfig(baud=300, mark_hz=1650, space_hz=1850), snr_db=10), cfg)[0] == PANGRAM
