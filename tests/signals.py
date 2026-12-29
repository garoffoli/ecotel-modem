"""Synthetic line conditions and measurements shared by tests and benchmark."""
import numpy as np

from ttylib.tx_encoder import encode_message

RATE = 44100
PANGRAM = "THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG 0123456789 HELLO HOW ARE YOU TODAY GA "


def cer(sent, got):
    """Character error rate: edit distance / length, so extra characters count too."""
    d = list(range(len(got) + 1))
    for i, x in enumerate(sent, 1):
        prev, d[0] = d[0], i
        for j, y in enumerate(got, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (x != y))
    return d[-1] / len(sent)


def padded(signal, rate=RATE, seconds=0.4):
    return np.concatenate([np.zeros(int(rate * seconds)), signal, np.zeros(int(rate * seconds))])


def with_noise(signal, snr_db, seed=1, amplitude=0.25):
    """White noise over the full audio band, SNR against the tone's power."""
    sigma = amplitude / np.sqrt(2) / 10 ** (snr_db / 20)
    return signal + np.random.default_rng(seed).normal(0, sigma, len(signal))


def line(text, config, rate=RATE, snr_db=None, seed=1):
    s = padded(encode_message(text, config, rate), rate)
    return s if snr_db is None else with_noise(s, snr_db, seed, config.amplitude)


def raw_bits(bit_list, config, rate=RATE):
    """FSK for an arbitrary bit sequence, for frames no encoder would produce."""
    n = rate / config.baud
    lead = [1] * 30
    bits = lead + list(bit_list) + lead
    edges = np.round(np.arange(len(bits) + 1) * n).astype(int)
    f = np.repeat([config.mark_hz if b else config.space_hz for b in bits], np.diff(edges))
    return padded(config.amplitude * np.sin(2 * np.pi * np.cumsum(f) / rate), rate)
