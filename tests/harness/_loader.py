"""Import this harness as the package ``enye_harness``.

The directory is called ``harness``, a name too generic for
``sys.modules`` (and tests/stats has its own ``corpus.py``); importing ours
as ``harness``/``corpus`` could shadow or be shadowed by other modules. Everything therefore loads it under a unique name:

    sys.path.insert(0, "<repo>/tests/harness"); from _loader import load
    enye_harness = load()
"""

import importlib.util
import sys
from pathlib import Path

NAME = "enye_harness"
HERE = Path(__file__).resolve().parent


def load():
    mod = sys.modules.get(NAME)
    if mod is not None:
        return mod
    spec = importlib.util.spec_from_file_location(
        NAME, HERE / "__init__.py", submodule_search_locations=[str(HERE)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[NAME] = mod
    spec.loader.exec_module(mod)
    return mod
