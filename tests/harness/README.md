# Enye test harness

The harness runs the real editor headlessly, drives it like a user, and
measures it. Enye uses it to keep its promises: **no freezes, ever** and
**text safety first**. The suite is the quality gate for every contribution,
human or AI-assisted.

## Running the tests

```sh
scripts/run-tests            # quick tier (default): unit tests, harness self-tests, smoke (~1-2 min)
scripts/run-tests full       # + perf limits, stress, 3-min session, hygiene (~15-20 min)
scripts/run-tests long       # + the 20-minute mixed session
scripts/run-tests perf       # one suite: perf | stress | hygiene
scripts/run-tests full --report               # perf limits reported, not enforced (CI)
scripts/run-tests quick --target apostrophe-debian   # run against another editor
scripts/run-tests quick -k harness -x         # extra arguments go to pytest
```

Each suite directory (`tests/<suite>/`, plus the top-level `tests/test_*.py`)
runs in its own pytest process, so suites that use GTK in-process or have
modules with common names (`harness.py`, `corpus.py`) can't interfere.
Results (one JSON per measured run plus `summary.md`) go to
`build/test-results/<tier>/<suite>/`.

The pytest process itself also gets the private display, bus, XDG dirs and
in-memory GSettings (from `tests/conftest.py`), so suites that create GTK
widgets in-process never touch your desktop either. This harness is imported
as `enye_harness` (never as `harness`; see `_loader.py`). The terminal shows an "Enye measurements"
section with the numbers of every measured run.

If `pytest` is not installed the runner creates a venv in
`~/.cache/enye-tests/venv` (with system site packages, so `gi` and `regex`
come from Debian). On Debian 13: `apt install python3-pytest python3-gi
python3-regex xvfb dbus-daemon meson pandoc`.

The quick tier also runs the styling-engine tests
(`tests/run-engine-tests.sh`).

### Isolation guarantees

* The editor never runs inside pytest: every run is a child process in its
  own session, killed with everything it spawned (by PID) on timeout.
* A private **Xvfb** is started for the test session (no window ever appears
  on your desktop, even from a graphical terminal) and a private **D-Bus**
  session bus with *no activatable services* (no portals, keyring or a11y
  bus: the editor can't reach your running apps or a running Enye, and
  starts in seconds instead of waiting for activation timeouts).
* Every process of a run carries `ENYE_TEST_TAG` in its environment, so
  leftovers are found (and killed by PID) even after reparenting.
* Each run gets its own temporary `HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`,
  `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`; GSettings uses the in-memory backend.
* Documents are copied into the run directory before they are opened.
* A session guard fails the run if anything under the real
  `~/.local/share/enye`, `~/.local/state/enye`, `~/.config/enye` or
  `~/.cache/enye` changes.
* `GSK_RENDERER=cairo` and `GDK_DISABLE=gl,vulkan` by default (software GL
  adds shader-compile stalls and threads real GPUs don't have); override with
  `ENYE_TEST_GSK_RENDERER=ngl`.

## Writing a test

A test passes a *scenario* to the `editor` fixture. A scenario is a
generator function that runs **inside the editor process**; it receives a
`Session` `s` and `yield`s how long to wait (seconds) between steps.

```python
# tests/mysuite/scenarios_mine.py  (keep scenarios in their own module)
def type_and_save(s):
    yield from s.type("Hola, señor ñandú.\n", cps=20, where="end")
    yield from s.action("win.save")
    yield from s.until(lambda: not s.window.did_change, timeout=10)
    s.record("text", s.text[-20:])

# tests/mysuite/test_mine.py
import pytest
from mysuite import scenarios_mine

pytestmark = pytest.mark.gui

def test_save(editor, corpus, record):
    res = editor.run(scenarios_mine.type_and_save, corpus["mixed-35k"])
    record("save on 35k", res)                 # adds it to the summary
    assert res.ok, res.describe()
    assert res.custom["text"].endswith("ñandú.\n")
    assert res.max_stall_ms() < 250, res.describe()
```

`editor.run(scenario, doc, **options)` copies `doc` into a fresh run
directory, starts the editor with it, waits until it is shown, lets it
settle (`settle_s=3`), runs the scenario, writes the result and quits.

Options: `params={...}` (read as `s.params`), `timeout=300` (hard limit;
on expiry all threads' stacks are dumped and the process tree is killed),
`hang_s=20` (main loop silent this long = hang: stacks dumped, exit 3),
`stall_ms=250`, `settle_s=3.0`, `quit="normal"|"stay"`, `home=` (share a
HOME/XDG profile between runs: `home = editor.new_home()`), `raw=True`
(keep per-keystroke records), `profile=True` (cProfile of the main thread),
`doc_label=` (name shown in reports instead of the file name),
`env={...}` (extra environment variables; `None` removes one, e.g.
`{"GSK_RENDERER": None}` for GTK's default renderer),
`settings={...}` (GSettings keys of the editor, set in memory before the
application is created, e.g. `{"spellcheck": False}`).

### Fixtures (tests/conftest.py)

| fixture | scope | what |
|---|---|---|
| `editor` | session | `harness.Editor`: `.run()`, `.start()`, `.new_home()` |
| `corpus` | session | `{"mixed-35k", "prose-75k", "tables-140k", "mixed-1m"}` -> path |
| `doc_copy` | function | `doc_copy(path)` -> copy in `tmp_path` |
| `perf` | session | `perf.check(cond, msg)`: fail, or only report with `--perf-mode=report` |
| `record` | session | `record(name, result)`: add a run to the summary/JSON output |
| `sandbox`, `target` | session | the Xvfb/D-Bus sandbox and the editor build |
| `real_dirs_guard` | session | `.changes()`: files changed under the real Enye dirs |
| `stress_seconds`, `long_minutes` | session | from `--stress-seconds`, `--long-minutes` |

Markers: `gui` (starts the editor), `perf`, `stress`, `long`, `hygiene`.
GUI tests are skipped (not failed) when Xvfb, dbus-daemon, meson or gi are
missing.

### Session API (inside the editor)

Objects: `s.app`, `s.window`, `s.view` (the text view), `s.buffer`,
`s.params`, `s.rng` (seeded `random.Random`), `s.text`, `s.char_count`,
`s.cursor`, `s.Gtk`, `s.Gdk`, `s.GLib`, `s.workdir`, `s.doc_path`.

Positions (`where=`): an offset, a fraction (`0.25`), `"start"`,
`"middle"`, `"end"`, `"paragraph"` (middle of the longest line), `"table"`
(inside a body cell of the first table after the middle), `"line:N"`.

Timed actions (use `yield from`). Each records, under its label:

* `cpu_ms`: main-thread CPU time from the action until the next one of the
  same label (the edit plus everything it caused: re-styling, layout,
  drawing, idle handlers). **This is the "per-keystroke main-thread time"
  of the perf limits.**
* `sync_ms`: wall time of the synchronous call.
* `settle_ms`: wall time until the main loop had handled everything more
  urgent than `PRIORITY_DEFAULT_IDLE` (input lag as the user feels it).
* `late_ms`: for paced actions, how late the key was dispatched (the app
  was busy); `done_ms` for pastes.

| method | does |
|---|---|
| `s.type(text, cps=40, where=None, label="type")` | one character per key, like the IM commit path (one user action, replaces the selection, keeps the cursor visible) |
| `s.backspace(n, cps=33, where=None)` | key-repeat backspace |
| `s.paste(text, where=None)` | real clipboard + `paste-clipboard`, waits until inserted |
| `s.insert(text, where=None)` | one big insertion without the clipboard |
| `s.undo()`, `s.redo()` | buffer undo/redo |
| `s.jump(where)`, `s.jumps(n, rate=20)` | cursor jumps (random with `jumps`) |
| `s.arrows(n, rate=30, forward=True)` | held arrow key |
| `s.scroll(fraction)`, `s.scrolls(n, rate=30)` | scrolling |
| `s.select_all()` | select all |
| `s.toggle_preview(on=None)` | preview on/off |
| `s.action("win.save")` | activate any window action |

Paced actions are deadline based: if the editor stalls, the backlog is
replayed immediately, like queued X events.

Waiting and reporting:

* `yield 0.5` / `yield from s.wait(0.5)`; `yield from s.until(pred, timeout)`
  (raises `ScenarioTimeout` inside the scenario);
  `yield from s.settle(quiet_ms=500)` (no main-loop gap > 50 ms for that long).
* `s.record(key, value)` -> `result.custom[key]`.
* `s.emit(**data)`: send an event *while the editor runs*; the test reads it
  with `running.read_until(pred)` (see below).
* `yield None`: park the scenario. Results are written, the editor keeps
  running until the test signals or kills it.
* `s.mark_unmodified()`: so quitting won't ask to save.
* `s.phases`: startup timings measured so far (see below), e.g. wait for
  `"process_to_first_frame_ms" in s.phases`.

In-editor helpers (`from enye_harness import inapp`): `stall_mark()` /
`stalls_since(mark)` (events of Enye's own stall recorder, `enye.watchdog`,
recorded after the mark: the oracle of the watchdog and spell tests),
`stall_durations(events)`, `recorder_total()`, `wait_until(cond, timeout)`
(generator, returns False on timeout instead of raising), `type_text(win,
text, interval)`, `doc_loaded(win, n)`, `tagged_processes()` ((pid, comm)
of every live process of this run).

### Controlling the process (`editor.start`)

For tests that kill or signal the editor (recovery, hygiene):

```python
def test_kill_then_recover(editor, corpus):
    home = editor.new_home()                      # shared by both runs
    r = editor.start(scen.type_then_park, corpus["mixed-35k"], home=home)
    try:
        ev = r.read_until(lambda e: e.get("event") == "typed", timeout=60)
        r.send(signal.SIGKILL)
        assert r.wait_exit(10) is not None
    finally:
        r.kill_all()                              # editor + everything it spawned
    res = editor.run(scen.check_recovery_dialog, corpus["mixed-35k"], home=home)
```

`Running`: `.pid`, `.home`, `.read_until(pred, timeout)`, `.events()`,
`.wait_result(t)`, `.wait_exit(t)`, `.send(sig)`, `.survivors()` (processes
it spawned that are still alive), `.kill_all()`, `.finish()` -> `RunResult`,
`.stderr()`.

### Results (`RunResult`)

`.ok`, `.error`, `.hang`, `.timed_out`, `.returncode`, `.custom`,
`.action(label)` (stats dicts with `n, mean, p50, p95, p99, max`),
`.stalls`, `.max_stall_ms()`, `.trend()` (CPU % first/last quarter, RSS
slope), `.describe()` (text summary with the worst stall's stack),
`.stack_evidence()`, `.survivors`, `.seen_processes`, `.stderr`,
`.workdir`, and `.data` (the raw JSON):

```text
ok, error, target, doc{label,bytes,chars}, params, env{gsk_renderer,gtk,pid},
phases{startup_ms, settle_ms, settle_main_cpu_pct, scenario_s},
actions{label: {count, cpu_ms, sync_ms, settle_ms, late_ms}},
heartbeat / heartbeat_scenario{max_gap_ms, gaps_over_100ms, gaps_over_250ms, gaps_over_1s},
stalls[{start_s, duration_ms, phase, label, samples[{count, stack}], wchan{main, child/...}, hang}],
samples[{t, cpu_self_s, cpu_children_s, rss_self_kb, rss_children_kb, threads, children}],
custom{}, exit{rc, quit_ms, python_threads, non_daemon_threads, os_threads, children},
profile{by_tottime, by_cumulative}   # with profile=True
```

### How the probes work

* **Heartbeat**: a `PRIORITY_HIGH` GLib timeout every 10 ms. The gap
  between beats is the main-loop latency; gaps over `stall_ms` are stalls.
* **Watchdog thread**: while a stall lasts, samples the main thread's Python
  stack every 20 ms (`sys._current_frames`) and the kernel wait channel of
  every thread and child process (`/proc/*/wchan` + `/proc/*/syscall`).
  Two processes both in `sock_alloc_send_pskb [write]` = pipe deadlock.
  It also samples CPU (process + children) and RSS once per second.
* **Hang**: no heartbeat for `hang_s` -> faulthandler dump of all threads
  into `stderr.txt`, partial result, exit code 3. A C-level
  `faulthandler.dump_traceback_later` backs this up even if the GIL is stuck.
* **Hard timeout** (parent side): signal `SIGRTMIN+6` (faulthandler dump;
  not SIGUSR1, which WebKit takes over), then SIGKILL of the editor and
  every process it spawned.

### Enye's stall recorder

When the target has `enye/watchdog.py`, the run sets `ENYE_STALL_LOG` to
`<run dir>/stalls.log` and returns the recorder's events as
`result.app_stalls`; `result.max_stall_ms()` takes them into account. The
harness heartbeat stays as an independent check (and is the only detector
for Apostrophe baselines).

### Scenarios in the `steps(app, out)` style

A scenario with two parameters is called as `steps(app, out)`, where
`out(**event)` is `s.emit`; `done`/`error` events are emitted at the end.
Read them with `running.read_until`. tests/save uses this style (the
`start_app` fixture in tests/save/conftest.py writes the scenario source to
a file and calls `editor.start("<file>.py:steps", doc, copy_doc=False)`).

When the scenario ends, every window of the app is closed without the
"save changes?" dialog (`close_anyway`); only the main window is also
marked unmodified.

### Authoritative performance numbers

Xvfb numbers are relative (software rendering, shared machines). For
numbers that match what a user feels, run on a real display:
`ENYE_TEST_REAL_DISPLAY=1 scripts/run-tests perf` (X11 or Wayland; GTK's
default renderer unless `ENYE_TEST_GSK_RENDERER` is set; windows appear on
that display; the bus, HOME/XDG dirs and settings stay private).
`MESA_SHADER_CACHE_DIR` always points to the persistent
`~/.cache/enye-tests/mesa-shader-cache`, so GL first frames don't pay a
shader compile that real users see only once after a Mesa upgrade.

Startup is measured in every run, from before Gtk is imported:

* `phases.process_to_window_ms`, `phases.process_to_first_frame_ms` (from
  process start to the first `after-paint` of the first window, hooked when
  it is realized), `phases.first_frame_t_s` (on the heartbeat's clock);
* `heartbeat_before_first_frame` / `heartbeat_after_first_frame`: the
  heartbeat summary split at the first frame (after = until the scenario
  ends; quitting is not included);
* `phases.main_blocked_startup`: every interval >= 20 ms until the first
  frame in which the main thread was blocked in the kernel -- in
  uninterruptible sleep (state D) or continuously inside one system call
  other than the main loop's poll -- with `start_ms`, `duration_ms`,
  `states`, `wchan` (all seen), `syscall` and the Python `stack`. Opening a
  runtime-suspended GPU's render node shows up as one long `openat` with
  wchans like `rpm_resume`. `phases.main_blocked_before_window` is the
  subset in state D that started before the window was found;
* `gpus.process_start` / `gpus.first_frame` / `gpus.end`: the runtime PM
  state (`/sys/bus/pci/devices/*/power/runtime_status`) of every display
  PCI device, to check that starting does not wake a suspended dGPU
  (`procfs.gpu_runtime_states()`, `procfs.wait_for_suspended_gpu(t)` on
  the test side). tests/startup asserts on all of these.

## Other editors (baselines)

`--target` accepts `enye` (this tree, built with meson into
`~/.cache/enye-tests/builds/`), `enye:/path/to/tree`, `apostrophe-debian`
(Debian's packaged 3.2) and `apostrophe-upstream[:rev]` (default f7c518a,
the commit Enye forked from, built from this repository's history in a
temporary worktree).

`tests/harness/baseline.py` runs the perf + stress scenarios against one
target and writes compact JSON (no document content; private documents are
reported by label and size only):

```sh
python3 tests/harness/baseline.py --target apostrophe-upstream \
    --out tests/baselines/apostrophe-upstream.json --doc private-A=/path/to/copy.md
```

## Synthetic corpus

`tests/corpus/generate.py` writes deterministic documents (seeded; checked
against `tests/corpus/CHECKSUMS`): Spanish-like prose with accents and ñ,
~1000-character paragraphs, headings, emphasis, links, lists, quotes,
fenced code, math and pipe tables. `python3 tests/corpus/generate.py --list`
shows them. Change the generator only with a `VERSION` bump.
