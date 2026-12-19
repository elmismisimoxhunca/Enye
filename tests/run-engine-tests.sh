#!/bin/bash
# Build Enye into a private prefix and run the markup engine tests under a
# virtual X display. Usage: tests/run-engine-tests.sh [extra test args]
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
build="$here/_build/engine-build"
prefix="$here/_build/engine-prefix"
docs="$here/_build/testdocs"
export PATH="$HOME/.local/bin:$PATH"
if [ ! -d "$build" ]; then
  meson setup "$build" "$here" --prefix="$prefix" >/dev/null
fi
ninja -C "$build" install >/dev/null
[ -f "$docs/mixed1m.md" ] || python3 "$here/tests/engine/gen_docs.py" "$docs" >/dev/null
mkdir -p "$docs/fuzz"
cp -f "$docs/prose35k.md" "$docs/tables140k.md" "$docs/fuzz/"
cp -f "$here/data/media/enye_markdown.md" "$docs/fuzz/tutorial.md"
export ENYE_PREFIX="$prefix"
exec python3 "$here/tests/isolation.py" -- xvfb-run -a -s "-screen 0 1600x1000x24" \
  python3 "$here/tests/engine/test_markup_incremental.py" --docs "$docs/fuzz" "$@"
