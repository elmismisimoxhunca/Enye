"""Unit tests for enye/gpu_warmup.py, on fake /dev/dri and sysfs trees.

Run:  python3 -m unittest discover -s tests/startup -p 'test_gpu*' -v
"""

import errno
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, SRC)

from enye import gpu_warmup  # noqa: E402


class FakeMachine:
    """A temp dir with dev/dri and sys/class/drm laid out like Linux's."""

    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="enye-gpu-test-")
        self.dri = os.path.join(self.root, "dev", "dri")
        self.drm = os.path.join(self.root, "sys", "class", "drm")
        os.makedirs(self.drm)

    def make_dri(self):
        os.makedirs(self.dri, exist_ok=True)

    def add_gpu(self, node, pci, driver, status="active", boot_vga=False,
                card=None):
        self.make_dri()
        open(os.path.join(self.dri, node), "w").close()
        if card:
            open(os.path.join(self.dri, card), "w").close()
        dev = os.path.join(self.root, "sys", "devices", "pci0000:00", pci)
        os.makedirs(os.path.join(dev, "power"))
        drivers = os.path.join(self.root, "sys", "bus", "pci", "drivers", driver)
        os.makedirs(drivers, exist_ok=True)
        os.symlink(drivers, os.path.join(dev, "driver"))
        with open(os.path.join(dev, "power", "runtime_status"), "w") as f:
            f.write(status + "\n")
        with open(os.path.join(dev, "boot_vga"), "w") as f:
            f.write("1\n" if boot_vga else "0\n")
        os.makedirs(os.path.join(self.drm, node))
        os.symlink(dev, os.path.join(self.drm, node, "device"))

    def hybrid(self, dgpu_status="suspended", dgpu_driver="nouveau",
               igpu_driver="amdgpu"):
        self.add_gpu("renderD128", "0000:01:00.0", dgpu_driver, dgpu_status,
                     card="card0")
        self.add_gpu("renderD129", "0000:05:00.0", igpu_driver, "active",
                     boot_vga=True, card="card1")
        return self

    def prepare(self, environ, opener=None):
        return gpu_warmup.prepare(environ, dri_dir=self.dri, sys_drm=self.drm,
                                  opener=opener)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.m = FakeMachine()
        self.addCleanup(self.m.cleanup)


class TestListGpus(Base):
    def test_missing_dev_dri(self):
        self.assertEqual(gpu_warmup.list_gpus(self.m.dri, self.m.drm), [])

    def test_no_render_nodes(self):
        self.m.make_dri()
        open(os.path.join(self.m.dri, "card0"), "w").close()
        self.assertEqual(gpu_warmup.list_gpus(self.m.dri, self.m.drm), [])

    def test_hybrid(self):
        self.m.hybrid()
        gpus = gpu_warmup.list_gpus(self.m.dri, self.m.drm)
        self.assertEqual([(g.node, g.driver, g.suspended, g.boot_vga) for g in gpus],
                         [("renderD128", "nouveau", True, False),
                          ("renderD129", "amdgpu", False, True)])

    def test_node_without_sysfs(self):
        # e.g. a container with /dev/dri bind-mounted but no /sys/class/drm
        self.m.make_dri()
        open(os.path.join(self.m.dri, "renderD128"), "w").close()
        gpus = gpu_warmup.list_gpus(self.m.dri, self.m.drm)
        self.assertEqual(len(gpus), 1)
        self.assertEqual((gpus[0].driver, gpus[0].runtime_status), ("", ""))
        self.assertFalse(gpus[0].suspended)

    def test_unreadable_dev_dri(self):
        self.m.hybrid()
        if os.geteuid() == 0:
            self.skipTest("root ignores permissions")
        os.chmod(self.m.dri, 0)
        self.addCleanup(os.chmod, self.m.dri, 0o755)
        self.assertEqual(gpu_warmup.list_gpus(self.m.dri, self.m.drm), [])


class TestPrepare(Base):
    def test_no_dev_dri(self):
        env = {}
        d = self.m.prepare(env)
        self.assertEqual(d.action, "none")
        self.assertEqual(env, {})

    def test_no_render_nodes(self):
        self.m.make_dri()
        env = {"WAYLAND_DISPLAY": "wayland-0"}
        d = self.m.prepare(env)
        self.assertEqual((d.action, d.reason), ("none", "no render nodes"))
        self.assertNotIn("VK_LOADER_DRIVERS_DISABLE", env)
        self.assertNotIn("GSK_RENDERER", env)

    def test_single_gpu(self):
        self.m.add_gpu("renderD128", "0000:05:00.0", "amdgpu", "active", True)
        env = {"WAYLAND_DISPLAY": "wayland-0"}
        self.assertEqual(self.m.prepare(env).action, "none")
        self.assertEqual(env, {"WAYLAND_DISPLAY": "wayland-0"})

    def test_hybrid_awake_dgpu_untouched(self):
        self.m.hybrid(dgpu_status="active")
        env = {}
        d = self.m.prepare(env)
        self.assertEqual((d.action, d.reason), ("none", "no suspended GPU"))
        self.assertEqual(env, {})

    def test_hybrid_suspended_dgpu_is_hidden_from_vulkan(self):
        self.m.hybrid()
        opened = []
        env = {}
        d = self.m.prepare(env, opener=opened.append)
        self.assertEqual(d.action, "hide")
        self.assertEqual(env, {"VK_LOADER_DRIVERS_DISABLE": "*nouveau*",
                               "ENYE_GPU_STARTUP_ADDED": "VK_LOADER_DRIVERS_DISABLE"})
        self.assertEqual(opened, [], "hiding must not wake the GPU")
        self.assertEqual(gpu_warmup.child_environ(dict(env, PATH="/bin")),
                         {"PATH": "/bin"})

    def test_suspending_counts_as_asleep(self):
        self.m.hybrid(dgpu_status="suspending")
        env = {}
        self.assertEqual(self.m.prepare(env).action, "hide")

    def test_intel_igpu_amd_dgpu(self):
        self.m.hybrid(dgpu_driver="amdgpu", igpu_driver="i915")
        env = {}
        self.assertEqual(self.m.prepare(env).action, "hide")
        self.assertEqual(env["VK_LOADER_DRIVERS_DISABLE"], "*radeon*,amd_icd*")

    def test_user_choice_is_respected(self):
        for var in gpu_warmup.USER_GPU_CHOICE_VARS:
            with self.subTest(var=var):
                m = FakeMachine().hybrid()
                self.addCleanup(m.cleanup)
                env = {var: "1", "WAYLAND_DISPLAY": "wayland-0"}
                d = m.prepare(env)
                self.assertEqual(d.action, "none")
                self.assertEqual(env, {var: "1", "WAYLAND_DISPLAY": "wayland-0"})

    def test_off(self):
        self.m.hybrid()
        env = {"ENYE_GPU_STARTUP": "off"}
        self.assertEqual(self.m.prepare(env).action, "none")
        self.assertEqual(env, {"ENYE_GPU_STARTUP": "off"})

    def test_unknown_mode_means_auto(self):
        self.m.hybrid()
        env = {"ENYE_GPU_STARTUP": "bogus"}
        self.assertEqual(self.m.prepare(env).action, "hide")

    def test_forced_warm_opens_every_node_off_the_main_thread(self):
        self.m.hybrid()
        threads = []
        d = self.m.prepare({"ENYE_GPU_STARTUP": "warm"},
                           opener=lambda p: threads.append(
                               (os.path.basename(p), threading.current_thread())))
        self.assertEqual(d.action, "warm")
        self.assertTrue(d.warm_up.wait(5))
        self.assertEqual(sorted(n for n, _t in threads), ["renderD128", "renderD129"])
        self.assertTrue(all(t is not threading.main_thread() for _n, t in threads))

    def test_same_driver_x11_does_nothing(self):
        # Two AMD GPUs: can not be told apart by the Vulkan loader. With the
        # GL renderer (X11 default) nothing at startup opens the dGPU.
        self.m.hybrid(dgpu_driver="amdgpu", igpu_driver="amdgpu")
        env = {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"}
        d = self.m.prepare(env)
        self.assertEqual(d.action, "none")
        self.assertEqual(env, {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"})

    def test_same_driver_wayland_default_uses_gl_renderer(self):
        self.m.hybrid(dgpu_driver="amdgpu", igpu_driver="amdgpu")
        env = {"WAYLAND_DISPLAY": "wayland-0"}
        d = self.m.prepare(env)
        self.assertEqual(d.action, "renderer")
        self.assertEqual(env["GSK_RENDERER"], "ngl")
        self.assertNotIn("VK_LOADER_DRIVERS_DISABLE", env)
        self.assertEqual(gpu_warmup.child_environ(env), {"WAYLAND_DISPLAY": "wayland-0"})

    def test_same_driver_explicit_vulkan_warms_suspended_node_only(self):
        self.m.hybrid(dgpu_driver="amdgpu", igpu_driver="amdgpu")
        opened = []
        env = {"GSK_RENDERER": "vulkan"}
        d = self.m.prepare(env, opener=opened.append)
        self.assertEqual(d.action, "warm")
        self.assertTrue(d.warm_up.wait(5))
        self.assertEqual([os.path.basename(p) for p in opened], ["renderD128"])
        self.assertEqual(env, {"GSK_RENDERER": "vulkan"})

    def test_suspended_boot_vga_is_never_hidden(self):
        self.m.add_gpu("renderD128", "0000:01:00.0", "nouveau", "suspended",
                       boot_vga=True)
        self.m.add_gpu("renderD129", "0000:05:00.0", "amdgpu", "active")
        env = {}
        self.assertNotEqual(self.m.prepare(env).action, "hide")
        self.assertNotIn("VK_LOADER_DRIVERS_DISABLE", env)

    def test_unknown_driver_is_not_hidden(self):
        self.m.hybrid(dgpu_driver="somegpu")
        env = {}
        self.assertEqual(self.m.prepare(env).action, "none")
        self.assertEqual(env, {})

    def test_all_gpus_suspended_hides_nothing(self):
        self.m.add_gpu("renderD128", "0000:01:00.0", "nouveau", "suspended")
        env = {}
        self.assertNotEqual(self.m.prepare(env).action, "hide")
        self.assertNotIn("VK_LOADER_DRIVERS_DISABLE", env)

    def test_never_raises(self):
        self.m.hybrid()
        original = gpu_warmup.list_gpus

        def boom(*_args):
            raise RuntimeError("sysfs exploded")
        gpu_warmup.list_gpus = boom
        try:
            d = self.m.prepare({})
        finally:
            gpu_warmup.list_gpus = original
        self.assertEqual(d.action, "none")
        self.assertIn("sysfs exploded", d.reason)


class TestWarmUp(Base):
    def test_slow_open_does_not_block_caller(self):
        """A GPU that takes long to resume: prepare() returns at once, the
        caller can wait with a timeout, and the open finishes later."""
        self.m.hybrid(dgpu_driver="amdgpu", igpu_driver="amdgpu")
        release = threading.Event()

        def slow_open(_path):
            release.wait(10)
        start = time.monotonic()
        d = self.m.prepare({"GSK_RENDERER": "vulkan"}, opener=slow_open)
        self.assertLess(time.monotonic() - start, 0.5)
        self.assertFalse(d.warm_up.wait(0.05), "wait(timeout) must time out")
        release.set()
        self.assertTrue(d.warm_up.wait(5))
        self.assertIsInstance(d.warm_up.results["renderD128"], float)

    def test_permission_error(self):
        def denied(path):
            raise PermissionError(errno.EACCES, "Permission denied", path)
        w = gpu_warmup.WarmUp(["renderD128", "renderD129"], self.m.dri,
                              opener=denied).start()
        self.assertTrue(w.wait(5))
        self.assertTrue(all(r.startswith("PermissionError")
                            for r in w.results.values()), w.results)

    def test_real_open_of_missing_and_unreadable_nodes(self):
        self.m.make_dri()
        readable = os.path.join(self.m.dri, "renderD129")
        open(readable, "w").close()
        locked = os.path.join(self.m.dri, "renderD130")
        open(locked, "w").close()
        os.chmod(locked, 0)
        w = gpu_warmup.WarmUp(["renderD128", "renderD129", "renderD130"],
                              self.m.dri).start()
        self.assertTrue(w.wait(5))
        self.assertTrue(w.results["renderD128"].startswith("FileNotFoundError"))
        self.assertIsInstance(w.results["renderD129"], float)
        if os.geteuid() != 0:
            self.assertTrue(w.results["renderD130"].startswith("PermissionError"))

    def test_unexpected_error_still_finishes(self):
        def broken(_path):
            raise ValueError("not an OSError")
        w = gpu_warmup.WarmUp(["renderD128"], self.m.dri, opener=broken).start()
        self.assertTrue(w.wait(5))
        self.assertIn("ValueError", w.results["error"])

    def test_no_nodes(self):
        w = gpu_warmup.WarmUp([], self.m.dri).start()
        self.assertTrue(w.wait(5))
        self.assertEqual(w.results, {})


class TestRendererGuess(unittest.TestCase):
    def test_guess(self):
        likely = gpu_warmup.vulkan_renderer_likely
        self.assertTrue(likely({"GSK_RENDERER": "vulkan"}))
        self.assertFalse(likely({"GSK_RENDERER": "ngl", "WAYLAND_DISPLAY": "w"}))
        self.assertTrue(likely({"WAYLAND_DISPLAY": "wayland-0"}))
        self.assertTrue(likely({"XDG_SESSION_TYPE": "wayland"}))
        self.assertFalse(likely({"WAYLAND_DISPLAY": "w", "GDK_BACKEND": "x11"}))
        self.assertFalse(likely({"DISPLAY": ":0"}))


if __name__ == "__main__":
    unittest.main()
