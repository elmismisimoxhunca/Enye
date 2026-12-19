import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
if SRC not in sys.path:
    sys.path.insert(0, SRC)

# Private XDG directories before anything loads GLib/enchant: the personal
# dictionaries (XDG_CONFIG_HOME/enchant) must never be the user's.
_TMP = tempfile.mkdtemp(prefix="enye-spell-unit-")
for _var in ("CONFIG", "DATA", "STATE", "CACHE"):
    os.environ["XDG_%s_HOME" % _var] = os.path.join(_TMP, _var.lower())
    os.makedirs(os.environ["XDG_%s_HOME" % _var], exist_ok=True)
os.environ["GSETTINGS_BACKEND"] = "memory"
