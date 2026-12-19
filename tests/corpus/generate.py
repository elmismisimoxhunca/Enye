#!/usr/bin/env python3
"""Command-line entry for the synthetic corpus (tests/harness/corpus.py).

    python3 tests/corpus/generate.py [--list] [--out DIR]
"""

import importlib.util
import sys
from pathlib import Path

_p = Path(__file__).resolve().parents[1] / "harness" / "_loader.py"
_spec = importlib.util.spec_from_file_location("_enye_harness_loader", _p)
_ldr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ldr)

if __name__ == "__main__":
    sys.exit(_ldr.load().corpus.main())
