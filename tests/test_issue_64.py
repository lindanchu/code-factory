"""Tests for #64 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

A ZAP tunnel into the sandbox VM that does not open is a reason to fall back, with what ssh said: it used to crash
with "read of closed file", because the tunnel's stderr was closed before it was read.
"""

import os
import subprocess
import unittest
from unittest import mock

from test_security import fx, write, FxTestCase

REAL_POPEN = subprocess.Popen


class TunnelThatDoesNotOpenTest(FxTestCase):
    def tunnel(self, script, probe_rc=1, exits=True):
        cfg = os.path.join(self.tmp, "ssh.config")
        write(cfg, "Host lima-fx-sandbox\n")
        started = []

        def popen(argv, **kw):  # a real process stands in for ssh, with ssh's pipes
            p = REAL_POPEN(["sh", "-c", script], **kw)
            if exits:
                p.wait(timeout=30)  # the probe takes seconds in the VM: an ssh that gives up is over by then
            started.append(p)
            return p
        with mock.patch.object(fx, "sandbox_vm_row", return_value={"sshConfigFile": cfg, "hostname": "lima-fx-sandbox"}), \
                mock.patch.object(fx.subprocess, "Popen", popen), \
                mock.patch.object(fx, "vm_run", return_value=subprocess.CompletedProcess([], probe_rc, b"")):
            got = fx.zap_vm_tunnel("172.17.0.1", [5100])
        return got, started[0]

    def test_ssh_that_gave_up_says_why(self):
        (proc, why), p = self.tunnel('echo "Warning: remote port forwarding failed for listen port 5100" >&2; exit 255')
        self.assertIsNone(proc)
        self.assertIn("the tunnel into the VM did not open", why)
        self.assertIn("remote port forwarding failed for listen port 5100", why)
        self.assertIsNotNone(p.poll())
        self.assertTrue(p.stderr.closed)

    def test_ssh_still_running_when_the_probe_failed_is_stopped(self):
        (proc, why), p = self.tunnel('echo "connecting" >&2; exec sleep 60', exits=False)
        self.assertIsNone(proc)
        self.assertIn("the tunnel into the VM did not open", why)
        self.assertIsNotNone(p.poll())
        self.assertTrue(p.stderr.closed)

    def test_ssh_that_said_nothing(self):
        (proc, why), _ = self.tunnel("exit 255")
        self.assertIsNone(proc)
        self.assertEqual(why, "the tunnel into the VM did not open")

    def test_a_tunnel_that_opened_keeps_its_ssh(self):
        (proc, why), p = self.tunnel("exec sleep 60", probe_rc=0, exits=False)
        self.addCleanup(fx.zap_vm_tunnel_close, proc)
        self.assertIsNone(why)
        self.assertIs(proc, p)
        self.assertIsNone(p.poll())


if __name__ == "__main__":
    unittest.main()
