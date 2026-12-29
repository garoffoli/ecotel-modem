"""Starts ECOTEL Modem Studio."""
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
sys.path[:0] = [str(here), str(here.parent)]  # release ZIP layout / repository layout

from ecotel_studio.app import main  # noqa: E402

if __name__ == "__main__":
    main()
