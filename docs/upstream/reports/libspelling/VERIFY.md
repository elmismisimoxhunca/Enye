# libspelling: verification notes (not for upstream)

Done on 2026-12-19 and 2026-12-20 on Debian 13, 16 cores. No sudo, nothing installed system-wide.

## Sources

- `git clone --filter=blob:none https://gitlab.gnome.org/GNOME/libspelling.git ~/projects/upstream/libspelling` (main 00b5c192, 2026-12-03).
- Worktrees: `~/projects/upstream/libspelling-0.4.8` (tag 0.4.8) and `~/projects/upstream/libspelling-0-4` (origin/libspelling-0-4 475bfe91, 2026-11-07).
  `git diff 0.4.11 475bfe91` only touches meson.build (the version bump). `spelling_engine_job_finished` is identical in 0.4.8 and 0.4.11.
- main's guard comes from b4e1fe0 (2026-10-13, "checker: add spelling_checker_check_ranges() using libdex"). No release tag contains it yet; main is 1.0.alpha.

## Build environment

- Debian `-dev` packages that are not installed were fetched with `apt-get download` and unpacked with `dpkg -x` into `~/projects/upstream/sysroot`. Their `.pc` files were rewritten into `~/projects/upstream/pc` (`. ~/projects/upstream/env.sh`).
- 0.4.8 and 0-4: `meson setup _build -Ddocs=false -Dintrospection=disabled -Dvapi=false -Dsysprof=false && ninja -C _build`, against the Debian GTK 4.18.6 and GtkSourceView 5.16.0.
- main needs libdex >= 1.2, which needs GLib >= 2.87. I built GLib 2.90.3 into `~/projects/upstream/prefix` (`. ~/projects/upstream/env-new.sh`). libdex 1.2.1 came in as a subproject (a `subprojects/libdex.wrap` I added locally; it is not in the patch).
- The reproducer was built once against the Debian headers (`stale-job-system`) and run with `LD_LIBRARY_PATH` pointing at each build. `ldd` confirmed which `libspelling-1.so.2` was loaded. For main it was built against main's headers (`stale-job-main`).
- Isolation for every run: `. ~/projects/upstream/run/isolate.sh` (temporary XDG_* directories, GSETTINGS_BACKEND=memory, DISPLAY and WAYLAND_DISPLAY unset), then `xvfb-run -a`.

## Results

Raw output is in `logs/repro-matrix.log`. Summary:

```
### system libspelling 0.4.8 (Debian package 0.4.8-1)       3x exit=134 _cjh_text_region_remove assertion
### libspelling-0.4.8 built from source, unpatched (07d3bbb) 3x exit=134
### libspelling-0.4.8 built from source, patched             3x "done: 10 characters left, 4 underlined, no crash"
### libspelling-0-4 built from source, unpatched (475bfe9)   3x exit=134
### libspelling-0-4 built from source, patched               3x "done: ... 4 underlined, no crash"
### main 00b5c19 (libdex 1.2.1, GLib 2.90.3)                 3x "done: ... 4 underlined, no crash"
```

On 2026-12-19 the patched builds also passed 5 of 5 extra runs each, and the system 0.4.8 aborted 3 of 3.

meson test results are in `logs/test-libspelling-0*.log`. Before and after the patch, on both 0.4.8 and 0-4: 4/4 OK (test-cursor, test-engine, test-job, test-region).

## Caveats

- On main I temporarily disabled the `self->active != job` guard (spelling-engine.c:345). The reproducer still did not abort, because main's revision check also protects it. The report therefore only says main is not affected and describes both checks. It does not credit one line.
- "4 underlined": only "helo" in the remaining "helo wrold" gets the tag. "wrold", the last word in the buffer, does not. I did not look into why. It is the same on main and on the patched 0.4 builds.
- The old Python reproducer (`docs/upstream/repro/libspelling_stale_job.py`) did not abort in 6 runs this time, although it aborted in 2 of 6 earlier. It is timing-dependent, so the report uses the deterministic C reproducer.
- The Apostrophe 3.2 crash mentioned in ISSUE.md comes from `docs/upstream/dependency-log.md`. I did not re-run it in this session.
- No regression test was added to libspelling's test suite. ISSUE.md describes what one could check.
- Debian bug tracker: not checked. If you also want to tell Debian, a bug against `libspelling` linking the upstream issue would be the way.
