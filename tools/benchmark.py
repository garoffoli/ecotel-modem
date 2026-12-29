"""Decoder benchmark on synthetic audio.

    python tools/benchmark.py [--legacy path/to/v0.6.2/ecotel_modem_studio.py]

Reports character error rate (edit distance, so inserted characters count),
frame error rate, valid-frame percentage, delivery latency and false characters
in pure noise.  With --legacy, the old program's live receive path is driven
with the same audio for comparison (needs tkinter to import the old file).
"""
import argparse
import importlib.util
import queue
import sys
import threading
import time
import types
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from signals import PANGRAM, RATE, cer, line  # noqa: E402

from ttylib.modem_config import ModemConfig  # noqa: E402
from ttylib.rx_decoder import FskDecoder, to_text  # noqa: E402

TEXT = PANGRAM * 4


def new(baud, snr, seed):
    cfg = ModemConfig(baud=baud)
    x = line(TEXT, cfg, snr_db=snr, seed=seed)
    dec, chars, late, t0 = FskDecoder(cfg, RATE), [], [], time.perf_counter()
    for i in range(0, len(x), 256):
        for c in dec.push(x[i:i + 256]):
            chars.append(c)
            late.append((i + 256) / RATE - c.time - 11 / baud)
    chars += dec.flush()
    st = dec.stats
    ok = sum(a == b.char and b.parity_ok for a, b in zip(TEXT, chars)) if len(chars) == len(TEXT) else st.valid_frames
    return (cer(TEXT, to_text(chars, "~")), 1 - ok / len(TEXT), st.valid_percent or 0,
            1000 * float(np.mean(late)) if late else 0, len(x) / RATE / (time.perf_counter() - t0))


def false_chars(baud, seconds=60):
    from ttylib.rx_decoder import decode_all
    return len(decode_all(np.random.default_rng(9).normal(0, 0.05, RATE * seconds), RATE, ModemConfig(baud=baud))[0])


def legacy_live(path, x, baud):
    """The old App.process_live, unmodified, called as its 900 ms timer did."""
    spec = importlib.util.spec_from_file_location("legacy", path)
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    out = []
    me = types.SimpleNamespace(
        rx_lock=threading.Lock(), rx_chunks=[], rx_queue=queue.Queue(), last_live_decoded="",
        params=lambda: (baud, 980, 1180, 7, "E", 2), forward_ecotel_to_bbs=out.append,
        chat=types.SimpleNamespace(insert=lambda *_: None, see=lambda _: None))
    step = int(0.9 * RATE)
    for i in range(0, len(x), step):
        me.rx_chunks.append(x[i:i + step].astype("f4"))
        old.App.process_live(me)
    return "".join(out)


def job(args):
    baud, snr, legacy = args
    r = new(baud, snr, 11)
    old = cer(TEXT, legacy_live(legacy, line(TEXT, ModemConfig(baud=baud), snr_db=snr, seed=11), baud)) if legacy else None
    return baud, snr, r, old


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--legacy")
    legacy = ap.parse_args().legacy
    print("SNR is over 0-22 kHz. FER = characters lost or damaged / sent.\n")
    print("| Baud | SNR dB | CER | FER | Valid frames | Latency | Speed |" + (" v0.6.2 live CER |" if legacy else ""))
    print("|---|---|---|---|---|---|---|" + ("---|" if legacy else ""))
    with ProcessPoolExecutor(4) as pool:
        for baud, snr, (c, f, v, lat, sp), old in pool.map(
                job, [(b, s, legacy) for b in (110, 300) for s in (None, 20, 10, 3, 0, -3, -6)]):
            print(f"| {baud} | {'clean' if snr is None else snr} | {c:.2%} | {f:.2%} | {v:.1f}% | {lat:.0f} ms | "
                  f"{sp:.0f}x |" + (f" {old:.0%} |" if legacy else ""))
        for baud, n in zip((110, 300), pool.map(false_chars, (110, 300))):
            print(f"\nFalse characters in 60 s of noise at {baud} baud: {n}")
