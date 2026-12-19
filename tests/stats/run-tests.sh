#!/bin/bash
# Statistics tests: equivalence with upstream (no display needed), then the
# GTK tests under a private virtual display.  Runs from the source tree.
#   tests/stats/run-tests.sh
# Optional: ENYE_STATS_DOCS=<dir of .md files>  ENYE_STATS_FUZZ_SECONDS=<n>
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
python3 "$here/test_equivalence.py"
exec xvfb-run -a python3 "$here/test_gtk.py"
