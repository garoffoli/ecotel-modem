# ecotel-modem

Two independent Windows programs for the ECOTEL DTS text telephone and its acoustic coupler:

* **ECOTEL Modem Studio** - FSK modem, 40-column terminal, telnet/BBS client, SIP telephone, file transmission.
  [Manual](packaging/ecotel_studio/README.md)
* **ELIZATTY** - the 1966 ELIZA/DOCTOR on the telephone. [Manual](packaging/elizatty/README.md)

| Folder | Contents |
|---|---|
| `ttylib/` | shared modem library (each release ZIP has its own copy) |
| `apps/` | the two programs |
| `tests/`, `tools/` | tests, benchmark, release builder |
| `docs/` | [assessment](docs/ASSESSMENT.md), [modem](docs/MODEM.md), [ELIZA](docs/ELIZA.md) |

```
python -m pip install -r requirements.txt pytest
python -m pytest tests
python apps/run_studio.py
python apps/run_elizatty.py
python tools/build_release.py
```

`.github/workflows/windows.yml` tests on Windows and builds stand-alone programs.
