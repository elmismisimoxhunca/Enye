# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License version 3, as published
# by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful, but
# WITHOUT ANY WARRANTY; without even the implied warranties of
# MERCHANTABILITY, SATISFACTORY QUALITY, or FITNESS FOR A PARTICULAR
# PURPOSE.  See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Keep sleeping GPUs from freezing the main thread.

The problem
-----------
On hybrid-graphics laptops the discrete GPU is runtime-suspended most of the
time. Opening its DRM node wakes it, and ``open()`` blocks until it has
resumed: about 1.2 s for an NVIDIA GTX 1650 Ti on nouveau (state D, wchan
``msleep`` / ``rpm_resume`` / ``r535_gsp_msgq_wait``).

GTK opens it on the main thread whenever it creates a Vulkan instance, because
``vkEnumeratePhysicalDevices`` makes every Vulkan driver probe its devices
(measured stack: ``gsk_renderer_new_for_surface`` or
``gdk_display_get_dmabuf_formats`` -> ``vkEnumeratePhysicalDevices`` ->
``VK_LAYER_MESA_device_select`` -> loader -> ``libvulkan_nouveau`` ->
``open("/dev/dri/renderD128")``). That happens

* when the window is first shown, with the Vulkan renderer
  (``GSK_RENDERER=vulkan``; GTK's default on Wayland since 4.16);
* the first time WebKit asks GDK for the display's dmabuf formats, i.e. when
  the preview is first shown, with *any* renderer.

GTK then renders on the GPU that drives the display anyway (the Mesa device
selection layer puts it first); the sleeping GPU is only woken to be listed.

What this module does (``prepare()``, called before GDK creates any Vulkan
instance)
------------------------------------------------------------------------
``auto`` (default):

1. *Hide*: if some GPUs are runtime-suspended, at least one GPU is awake, and
   the suspended GPUs' kernel drivers are not also driving an awake GPU, tell
   the Vulkan loader to skip those drivers (``VK_LOADER_DRIVERS_DISABLE``,
   Vulkan loader >= 1.3.234). Nothing opens the sleeping GPU, so there is no
   freeze and no wasted battery. Rendering is unchanged: same renderer, same
   (awake) GPU.
2. Otherwise (the sleeping GPU can not be hidden, for example two AMD GPUs
   share one driver), and only if GTK would render with Vulkan:

   * *Renderer*: if ``GSK_RENDERER`` is unset (GTK's default, Vulkan on
     Wayland), use GTK's GL renderer (``ngl``) instead. It runs on the same
     GPU and does not enumerate the Vulkan devices.
   * *Warm*: if the user asked for Vulkan (``GSK_RENDERER=vulkan``), keep it
     and open the sleeping GPUs' render nodes in a background thread right
     away, so the GPU is (or is being) resumed by the time GTK gets to it.
     That shortens the freeze (measured 1.45 s -> 1.0 s) but can not remove
     it.

   With the GL renderer (GTK's default on X11) nothing is needed at startup:
   EGL/GLX get the display server's GPU and never open the sleeping one.

Nothing is done when the user chose a GPU or Vulkan driver themselves
(``DRI_PRIME``, ``MESA_VK_DEVICE_SELECT``, ``__NV_PRIME_RENDER_OFFLOAD``,
``VK_ICD_FILENAMES``, ``VK_DRIVER_FILES``, ``VK_LOADER_DRIVERS_SELECT``,
``VK_LOADER_DRIVERS_DISABLE``), or on machines with a single GPU or no
sleeping GPU.

Environment
-----------
``ENYE_GPU_STARTUP=auto``  default, see above.
``ENYE_GPU_STARTUP=warm``  never hide; warm every render node in the
                           background at startup.
``ENYE_GPU_STARTUP=off``   do nothing.

The variables set are listed in ``ENYE_GPU_STARTUP_ADDED``; child processes
inherit them. ``child_environ()`` returns an environment without them, for
launching other applications.

This module only reads sysfs and opens render nodes (which needs no
privileges and changes nothing); it never writes power settings. It must not
import Gtk: it runs before GDK is initialised.
"""

import logging
import os
import threading
import time

LOGGER = logging.getLogger('enye')

ENV = "ENYE_GPU_STARTUP"
MODES = ("auto", "warm", "off")

# Variables with which the user (or a launcher such as switcherooctl or
# prime-run) picks a GPU or Vulkan driver. If any is set, we stay out.
USER_GPU_CHOICE_VARS = (
    "DRI_PRIME", "MESA_VK_DEVICE_SELECT", "__NV_PRIME_RENDER_OFFLOAD",
    "VK_ICD_FILENAMES", "VK_DRIVER_FILES", "VK_LOADER_DRIVERS_SELECT",
    "VK_LOADER_DRIVERS_DISABLE",
)

# Kernel driver -> Vulkan loader driver-manifest name globs.
VULKAN_DRIVER_GLOBS = {
    "nouveau": ("*nouveau*",),               # Mesa NVK
    "nvidia": ("*nvidia*",),                 # NVIDIA proprietary
    "amdgpu": ("*radeon*", "amd_icd*"),      # Mesa RADV, AMDVLK
    "radeon": ("*radeon*",),
    "i915": ("*intel*",),                    # Mesa ANV / HASVK
    "xe": ("*intel*",),
}

# Names of the variables prepare() set, comma-separated (see child_environ).
ADDED_ENV = "ENYE_GPU_STARTUP_ADDED"

DRI_DIR = "/dev/dri"
SYS_DRM = "/sys/class/drm"


class Gpu:
    """A DRM render node and the state of its device, from sysfs."""

    def __init__(self, node, driver, runtime_status, boot_vga):
        self.node = node                    # e.g. "renderD128"
        self.driver = driver                # kernel driver, e.g. "nouveau"
        self.runtime_status = runtime_status  # "active", "suspended", ...
        self.boot_vga = boot_vga            # True if it drove the boot display

    @property
    def suspended(self):
        # "suspending": about to sleep; waking it would cost the same.
        return self.runtime_status in ("suspended", "suspending")

    def __repr__(self):
        return "Gpu(%s, %s, %s%s)" % (self.node, self.driver,
                                      self.runtime_status,
                                      ", boot_vga" if self.boot_vga else "")


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def list_gpus(dri_dir=DRI_DIR, sys_drm=SYS_DRM):
    """The render nodes in ``dri_dir`` with driver and runtime PM state.
    Never raises; returns [] when there is no /dev/dri."""
    try:
        nodes = sorted(n for n in os.listdir(dri_dir) if n.startswith("renderD"))
    except OSError:
        return []
    gpus = []
    for node in nodes:
        device = os.path.join(sys_drm, node, "device")
        try:
            driver = os.path.basename(os.readlink(os.path.join(device, "driver")))
        except OSError:
            driver = ""
        gpus.append(Gpu(node, driver,
                        _read(os.path.join(device, "power", "runtime_status")),
                        _read(os.path.join(device, "boot_vga")) == "1"))
    return gpus


def hide_globs(gpus):
    """Vulkan driver globs that skip every sleeping GPU without touching an
    awake one, or None if that is not possible (or not needed)."""
    awake = [g for g in gpus if not g.suspended]
    asleep = [g for g in gpus if g.suspended]
    if not asleep or not awake:
        return None
    awake_drivers = {g.driver for g in awake}
    globs = []
    for gpu in asleep:
        if gpu.boot_vga or gpu.driver in awake_drivers \
                or gpu.driver not in VULKAN_DRIVER_GLOBS:
            return None
        awake_globs = {glob for d in awake_drivers
                       for glob in VULKAN_DRIVER_GLOBS.get(d, ())}
        for glob in VULKAN_DRIVER_GLOBS[gpu.driver]:
            if glob in awake_globs:
                return None
            if glob not in globs:
                globs.append(glob)
    return globs


def vulkan_renderer_likely(environ):
    """True if GTK will probably render with Vulkan (and so enumerate the
    Vulkan devices when the first window is shown)."""
    renderer = environ.get("GSK_RENDERER", "")
    if renderer:
        return renderer.startswith("vulkan")
    backend = environ.get("GDK_BACKEND", "")
    if backend and not backend.startswith("wayland"):
        return False
    # GTK >= 4.16 defaults to Vulkan on Wayland; ngl on X11.
    return bool(environ.get("WAYLAND_DISPLAY")) or \
        environ.get("XDG_SESSION_TYPE") == "wayland"


class WarmUp:
    """Opens (and closes) render nodes in a daemon thread. A sleeping GPU
    resumes while it waits in open(); the main thread never waits for it."""

    def __init__(self, nodes, dri_dir=DRI_DIR, opener=None):
        self.nodes = list(nodes)
        self.dri_dir = dri_dir
        self.results = {}      # node -> seconds, or the error string
        self.done = threading.Event()
        self._open = opener or (lambda path: os.close(
            os.open(path, os.O_RDWR | os.O_CLOEXEC)))
        self.thread = threading.Thread(target=self._run, name="gpu-warm-up",
                                       daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        try:
            for node in self.nodes:
                start = time.monotonic()
                try:
                    self._open(os.path.join(self.dri_dir, node))
                    self.results[node] = round(time.monotonic() - start, 3)
                except OSError as error:   # EACCES, ENOENT, ...
                    self.results[node] = "%s: %s" % (
                        type(error).__name__, error.strerror or error)
        except Exception as error:  # pylint: disable=broad-except
            self.results["error"] = repr(error)
        finally:
            self.done.set()

    def wait(self, timeout):
        """True if every node was opened (or failed) within ``timeout`` s."""
        return self.done.wait(timeout)


class Decision:
    def __init__(self, mode, action, reason, gpus=(), hidden=(), warm_up=None):
        self.mode = mode
        self.action = action      # "none", "hide", "renderer" or "warm"
        self.reason = reason
        self.gpus = list(gpus)
        self.hidden = list(hidden)
        self.warm_up = warm_up

    def __repr__(self):
        return "<gpu startup: %s (%s) gpus=%r hidden=%r>" % (
            self.action, self.reason, self.gpus, self.hidden)


_decision = None


def prepare(environ=None, dri_dir=DRI_DIR, sys_drm=SYS_DRM, opener=None):
    """Decide (once per process) how to keep sleeping GPUs off the main
    thread; see the module docstring. Must run before GDK creates a Vulkan
    instance (before the first window is realized). Never raises."""
    global _decision
    if environ is None:
        if _decision is not None:
            return _decision
        environ = os.environ
    try:
        decision = _prepare(environ, dri_dir, sys_drm, opener)
    except Exception as error:  # pylint: disable=broad-except
        decision = Decision("auto", "none", "error: %r" % error)
    if environ is os.environ:
        _decision = decision
    LOGGER.debug("%r", decision)
    return decision


def _prepare(environ, dri_dir, sys_drm, opener):
    mode = environ.get(ENV, "auto").strip().lower() or "auto"
    if mode not in MODES:
        LOGGER.warning("%s=%s: unknown value, using auto", ENV, mode)
        mode = "auto"
    if mode == "off":
        return Decision(mode, "none", ENV + "=off")
    gpus = list_gpus(dri_dir, sys_drm)
    if not gpus:
        return Decision(mode, "none", "no render nodes")
    if mode == "warm":
        warm = WarmUp([g.node for g in gpus], dri_dir, opener).start()
        return Decision(mode, "warm", ENV + "=warm", gpus, warm_up=warm)

    asleep = [g for g in gpus if g.suspended]
    if not asleep:
        return Decision(mode, "none", "no suspended GPU", gpus)
    chosen = [v for v in USER_GPU_CHOICE_VARS if environ.get(v)]
    if chosen:
        return Decision(mode, "none", "GPU chosen by the user (%s)"
                        % ", ".join(chosen), gpus)
    globs = hide_globs(gpus)
    if globs:
        _set(environ, "VK_LOADER_DRIVERS_DISABLE", ",".join(globs))
        return Decision(mode, "hide", "suspended GPU hidden from Vulkan",
                        gpus, hidden=globs)
    if vulkan_renderer_likely(environ):
        if not environ.get("GSK_RENDERER"):
            # GTK's default would be Vulkan (Wayland). Its GL renderer runs
            # on the same GPU and does not enumerate the Vulkan devices.
            _set(environ, "GSK_RENDERER", "ngl")
            return Decision(mode, "renderer", "can not hide the suspended "
                            "GPU; GL renderer instead of Vulkan", gpus)
        # The user asked for Vulkan: keep it, shorten the freeze.
        warm = WarmUp([g.node for g in asleep], dri_dir, opener).start()
        return Decision(mode, "warm", "can not hide the suspended GPU; "
                        "Vulkan renderer requested", gpus, warm_up=warm)
    return Decision(mode, "none", "can not hide the suspended GPU; "
                    "Vulkan renderer unlikely", gpus)


def _set(environ, name, value):
    environ[name] = value
    added = [v for v in environ.get(ADDED_ENV, "").split(",") if v]
    if name not in added:
        environ[ADDED_ENV] = ",".join(added + [name])


def child_environ(environ=None):
    """A copy of the environment without the variables prepare() added, for
    launching other applications (a browser opened from a link should see
    every GPU). Enye's own helpers (pandoc, WebKit) may keep them."""
    env = dict(os.environ if environ is None else environ)
    for name in env.pop(ADDED_ENV, "").split(","):
        if name:
            env.pop(name, None)
    return env


def get_decision():
    return _decision
