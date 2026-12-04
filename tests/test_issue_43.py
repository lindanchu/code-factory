"""Tests for #43 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

The sandbox VM on QEMU (Linux, WSL) gives memory back: fx starts it with a free-page-reporting balloon through a
QEMU_SYSTEM_<ARCH> wrapper, the VM drops its page cache every 5 minutes, fx sandbox install says what stays taken, and
fx capacity names the VM's process in others. Nothing of it on macOS (vz). QEMU cannot run here: the wrapper is run
against a fake QEMU, and Lima, ps and the VM are mocked.
"""

import json
import os
import subprocess
import tempfile
import shutil
import unittest
from unittest import mock

from test_security import FxTestCase, fx, not_on_this_machine, slurp, write

PS = ("  101 38912000 /usr/bin/qemu-system-x86_64 -m 40960 -name lima-fx-sandbox -pidfile /h/.lima/fx-sandbox/qemu.pid%s\n"
      "  102    40960 /usr/local/bin/limactl hostagent --pidfile /h/.lima/fx-sandbox/ha.pid fx-sandbox\n"
      "  103     8192 /usr/local/bin/limactl shell --workdir / fx-sandbox -- true\n"
      "  104     4096 ssh -F /h/.lima/fx-sandbox/ssh.config lima-fx-sandbox\n"
      "  105   900000 /usr/bin/qemu-system-x86_64 -name lima-other -pidfile /h/.lima/other/qemu.pid\n")


class Linux:
    """sys.platform and the machine as on a Linux x86_64 host, with a fake QEMU on PATH."""

    def linux(self, machine="x86_64"):
        self.bin = tempfile.mkdtemp(prefix="fx-qemu-bin-")
        self.addCleanup(shutil.rmtree, self.bin, True)
        self.real = os.path.join(self.bin, "qemu-system-%s" % {"x86_64": "x86_64", "aarch64": "aarch64"}[machine])
        write(self.real, "#!/bin/sh\nfor a in \"$@\"; do echo \"$a\"; done\n")  # prints the arguments it got
        os.chmod(self.real, 0o755)
        for p in (mock.patch.object(fx.sys, "platform", "linux"),
                  mock.patch.object(fx.platform, "machine", return_value=machine),
                  mock.patch.dict(os.environ, {"PATH": self.bin + os.pathsep + os.environ.get("PATH", "")})):
            p.start()
            self.addCleanup(p.stop)
        for k in ("QEMU_SYSTEM_X86_64", "QEMU_SYSTEM_AARCH64"):
            os.environ.pop(k, None)


class WrapperTest(Linux, FxTestCase):
    def run_wrapper(self, env, *argv):
        key = [k for k in env if k.startswith("QEMU_SYSTEM_")][0]
        return subprocess.run([env[key]] + list(argv), stdout=subprocess.PIPE, text=True, check=True).stdout.split()

    def test_only_the_real_start_gets_the_balloon(self):
        self.linux()
        env = fx.sandbox_start_env()
        wrapper = env["QEMU_SYSTEM_X86_64"]
        self.assertTrue(wrapper.startswith(fx.state_dir()))
        self.assertTrue(os.access(wrapper, os.X_OK))
        self.assertIn(self.real, slurp(wrapper))
        self.assertEqual(self.run_wrapper(env, "-version"), ["-version"])  # Lima's probes pass through as they are
        self.assertEqual(self.run_wrapper(env, "-accel", "help"), ["-accel", "help"])
        got = self.run_wrapper(env, "-m", "4096", "-pidfile", "/x/qemu.pid", "-name", "lima-fx-sandbox")
        self.assertEqual(got[-2:], ["-device", "virtio-balloon-pci,free-page-reporting=on"])
        self.assertEqual(got[:6], ["-m", "4096", "-pidfile", "/x/qemu.pid", "-name", "lima-fx-sandbox"])
        got = self.run_wrapper(env, "-pidfile", "/x", "-device", "virtio-balloon-pci")  # Lima added one: never two
        self.assertEqual(got.count("-device"), 1)

    def test_aarch64(self):
        self.linux("aarch64")
        env = fx.sandbox_start_env()
        self.assertTrue(env["QEMU_SYSTEM_AARCH64"].endswith("qemu-system-aarch64"))
        self.assertNotIn("QEMU_SYSTEM_X86_64", env)

    def test_nothing_on_macos_and_nothing_against_the_persons_own_qemu(self):
        with mock.patch.object(fx.sys, "platform", "darwin"):
            self.assertIsNone(fx.sandbox_start_env())
        self.linux()
        with mock.patch.dict(os.environ, {"QEMU_SYSTEM_X86_64": "/opt/my/qemu"}):
            self.assertIsNone(fx.sandbox_start_env())
        os.remove(self.real)  # no QEMU at all: Lima says so itself
        with not_on_this_machine("qemu-system-x86_64"):  # nor the one a machine with the sandbox VM has in /usr/bin
            self.assertIsNone(fx.sandbox_start_env())

    def test_every_start_sets_it(self):
        self.linux()
        seen = []

        def run(argv, *a, **k):
            seen.append((argv[:2], (k.get("env") or {}).get("QEMU_SYSTEM_X86_64")))
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        states = iter([(False, "stopped"), (False, "stopped"), (True, "")])
        with mock.patch.object(fx, "sandbox_state", lambda: next(states)), \
                mock.patch.object(fx, "sandbox_vm_row", return_value={"status": "Stopped"}), \
                mock.patch.object(fx, "sandbox_kvm", return_value=""), \
                mock.patch.object(fx.subprocess, "run", run):
            self.assertEqual(fx.sandbox_up(), (True, ""))
        self.assertEqual(seen[0][0], ["limactl", "start"])
        self.assertTrue(seen[0][1] and seen[0][1].endswith("qemu-system-x86_64"))
        seen.clear()  # a resize: stop, edit, then the caller's start
        with mock.patch.object(fx, "sandbox_vm_row", return_value={"status": "Stopped", "memory": 6 * 2 ** 30,
                                                                   "cpus": 4}), \
                mock.patch.object(fx.subprocess, "run", run):
            fx.sandbox_resize({"memory_gib": 8, "cpus": 4}, False)
        self.assertEqual([s[0] for s in seen], [["limactl", "edit"]])
        self.assertTrue(seen[0][1])

    def test_install_and_reset_start_it_with_the_wrapper(self):
        self.linux()
        fx.sandbox_choose(memory=6, cpus=2)
        with mock.patch.object(fx, "sandbox_kvm", return_value=""), \
                mock.patch.dict(os.environ, {"STUB_LIMACTL": "stopped"}):
            real_run = fx.subprocess.run
            envs = []

            def run(argv, *a, **k):
                if argv[:2] == ["limactl", "start"]:
                    envs.append((k.get("env") or {}).get("QEMU_SYSTEM_X86_64"))
                return real_run(argv, *a, **k)
            with mock.patch.object(fx.subprocess, "run", run), \
                    mock.patch.object(fx, "sandbox_vm_process", return_value=None):
                code, res = self.fx("sandbox", "install")
        self.assertEqual(code, 0, res)
        self.assertEqual(len(envs), 1)
        self.assertTrue(envs[0].endswith("qemu-system-x86_64"))
        self.assertIn("stays taken from this machine", res["memory_note"])
        self.assertIn("fx sandbox reset", res["memory_note"])


class TemplateTest(FxTestCase):
    def test_the_page_cache_timer_only_on_qemu(self):
        with mock.patch.object(fx.sys, "platform", "linux"):
            text = slurp(fx.sandbox_template({"memory_gib": 8, "cpus": 4}))
        self.assertIn("fx-drop-caches.timer", text)
        self.assertIn("OnUnitActiveSec=5min", text)
        self.assertIn("sync; echo 1 > /proc/sys/vm/drop_caches", text)
        self.assertIn("\nprobes:\n", text)
        # the timer is a provision script of its own, at the same level as the first one
        self.assertEqual(text.count("\n- mode: system\n"), 2)
        with mock.patch.object(fx.sys, "platform", "darwin"):
            text = slurp(fx.sandbox_template({"memory_gib": 8, "cpus": 4}))
        self.assertNotIn("drop_caches", text)
        self.assertNotIn("fx-qemu-only-begin", text)
        self.assertEqual(text.count("\n- mode: system\n"), 1)
        self.assertIn("touch /etc/fx-sandbox-ready\nprobes:\n", text)  # the yaml goes on where the block was
        self.assertIn('\nmemory: "8GiB"\n', text)


class VmProcessTest(FxTestCase):
    def ps(self, balloon):
        text = PS % (" -device virtio-balloon-pci,free-page-reporting=on" if balloon else "")
        return mock.patch.object(fx, "try_out", lambda cmd, **k: text if cmd[0] == "ps" else None)

    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"FACTORY_FAKE_MACHINE": ""})
        p.start()
        self.addCleanup(p.stop)

    def test_qemu_and_limactl_of_the_sandbox_only(self):
        with self.ps(False):
            vm = fx.sandbox_vm_process()
        self.assertEqual(sorted(x["pid"] for x in vm["processes"]), [101, 102])  # no shell, no ssh, no other VM
        self.assertEqual(vm["memory_mb"], 38000 + 40)
        self.assertIs(vm["balloon"], False)
        with self.ps(True):
            self.assertIs(fx.sandbox_vm_process()["balloon"], True)
        with mock.patch.object(fx, "try_out", return_value=""):
            self.assertIsNone(fx.sandbox_vm_process())

    def test_the_words_install_says(self):
        with mock.patch.object(fx.sys, "platform", "darwin"):
            self.assertIsNone(fx.sandbox_memory_words())
        with mock.patch.object(fx.sys, "platform", "linux"):
            self.assertIn("runs without one", fx.sandbox_memory_words({"balloon": False}))
            self.assertIn("runs with one", fx.sandbox_memory_words({"balloon": True}))
            self.assertIn("unless its balloon gives it back", fx.sandbox_memory_words(None))

    def test_status_on_qemu(self):
        with mock.patch.object(fx.sys, "platform", "linux"), self.ps(False), \
                mock.patch.object(fx, "vm_run", lambda argv, **k: subprocess.CompletedProcess(argv, 3, b"inactive\n",
                                                                                               b"")):
            st = fx.sandbox_balloon_status()
        self.assertIn("off", st["balloon"])
        self.assertIn("fx sandbox reset", st["balloon"])
        self.assertIn("fx sandbox reset", st["page_cache_drop"])
        with mock.patch.object(fx.sys, "platform", "linux"), self.ps(True), \
                mock.patch.object(fx, "vm_run", lambda argv, **k: subprocess.CompletedProcess(argv, 0, b"active\n",
                                                                                               b"")):
            st = fx.sandbox_balloon_status()
        self.assertEqual((st["balloon"][:2], st["page_cache_drop"][:2]), ("on", "on"))

    def test_the_size_offer_says_it_on_qemu_only_and_suggests_the_same(self):
        with mock.patch.object(fx, "meter_host", return_value={"total_mb": 56 * 1024.0}):
            with mock.patch.object(fx.sys, "platform", "darwin"):
                mac = fx.sandbox_size_offer()
            with mock.patch.object(fx.sys, "platform", "linux"):
                lin = fx.sandbox_size_offer()
        self.assertNotIn("memory_note", mac)
        self.assertIn("stays taken from this machine", lin["memory_note"])
        self.assertEqual(lin["suggest"], mac["suggest"])  # the sizing itself does not change


class CapacityTest(FxTestCase):
    def test_capacity_names_the_vm_in_others(self):
        vm = {"memory_mb": 38040, "balloon": False,
              "processes": [{"pid": 101, "program": "qemu-system-x86_64", "memory_mb": 38000},
                            {"pid": 102, "program": "limactl", "memory_mb": 40}]}
        machine = os.path.join(self.tmp, "machine.json")
        write(machine, json.dumps({"cpus": 8, "host": {"total_mb": 56000, "other_mb": 43000}}))
        with mock.patch.dict(os.environ, {"FACTORY_FAKE_MACHINE": machine}), \
                mock.patch.object(fx, "sandbox_vm_process", return_value=vm):
            res = fx.capacity_data()
        room = res["room"]["host_mb"]
        self.assertEqual(room["others_sandbox_vm"], 38040)
        self.assertLessEqual(room["others_sandbox_vm"], room["others_use"])
        self.assertEqual(res["sandbox_vm"]["processes"][0]["program"], "qemu-system-x86_64")
        note = [n for n in res["notes"] if "sandbox VM" in n][0]
        self.assertIn("limactl, qemu-system-x86_64", note)
        self.assertIn("no balloon", note)
        with mock.patch.dict(os.environ, {"FACTORY_FAKE_MACHINE": machine}), \
                mock.patch.object(fx, "sandbox_vm_process", return_value=None):
            res = fx.capacity_data()
        self.assertNotIn("others_sandbox_vm", res["room"]["host_mb"])
        self.assertFalse([n for n in res["notes"] if "sandbox VM" in n])


if __name__ == "__main__":
    unittest.main()
