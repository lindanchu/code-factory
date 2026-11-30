"""Tests for #62 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

What a project's container wrote as root into a clone (dist/, node_modules/, vendor/ on a Linux or WSL Docker engine)
is deleted the way it was written, as root through a container from an image already on the machine, before the clone
is moved aside; only what even that leaves is moved aside.
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from test_security import fx
from test_issue_47 import REAL_RMTREE, keep_leftovers


class LeftoverDeleteAsRootTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fx-62-")
        self.addCleanup(REAL_RMTREE, self.tmp, True)
        self.wt = os.path.join(self.tmp, "work", "T-1", "app")
        os.makedirs(os.path.join(self.wt, "node_modules"))
        open(os.path.join(self.wt, "node_modules", "root-owned.bin"), "w").close()
        self.calls = []
        env = dict(os.environ)
        env.pop("FACTORY_FAKE_MACHINE", None)
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def docker(self, images="node:22-alpine\nphp:8.3-cli\nbusybox:latest\n<none>:<none>\n", deletes=True):
        def try_out(cmd, timeout=20, env=None):
            self.calls.append(cmd)
            if cmd[:3] == ["docker", "image", "ls"]:
                return images
            if cmd[:2] == ["docker", "run"] and deletes:
                REAL_RMTREE(self.wt)
                return ""
            return None
        return mock.patch.multiple(fx, try_out=try_out), mock.patch.object(fx.shutil, "which", lambda n, **kw: "/x/docker")

    def test_a_small_shell_image_goes_first_and_nothing_is_pulled(self):
        self.assertEqual(fx.leftover_images.__name__, "leftover_images")
        a, b = self.docker()
        with a, b:
            self.assertTrue(fx.leftover_delete_as_root(self.wt))
        run = [c for c in self.calls if c[:2] == ["docker", "run"]]
        self.assertEqual(len(run), 1)
        cmd = run[0]
        self.assertIn("--pull=never", cmd)
        self.assertEqual(cmd[cmd.index("--network") + 1], "none")
        self.assertEqual(cmd[cmd.index("--entrypoint") + 1], "rm")
        self.assertEqual(cmd[cmd.index("-v") + 1], "%s:%s" % (os.path.realpath(os.path.dirname(self.wt)),
                                                             fx.LEFTOVER_MOUNT))
        self.assertEqual(cmd[cmd.index("-v") + 2], "busybox:latest")
        self.assertEqual(cmd[-2:], ["--", fx.LEFTOVER_MOUNT + "/app"])
        self.assertNotIn("<none>:<none>", [c for c in cmd])

    def test_the_clone_path_is_freed_without_moving_aside(self):
        a, b = self.docker()
        with a, b, mock.patch.object(fx.shutil, "rmtree", keep_leftovers):
            self.assertIsNone(fx.clone_leftover_aside(self.wt))
        self.assertFalse(os.path.lexists(self.wt))
        self.assertEqual([d for d in os.listdir(os.path.dirname(self.wt)) if ".leftover-" in d], [])

    def test_when_no_image_deletes_it_the_leftovers_are_moved_aside(self):
        a, b = self.docker(deletes=False)
        with a, b, mock.patch.object(fx.shutil, "rmtree", keep_leftovers):
            aside = fx.clone_leftover_aside(self.wt)
        self.assertTrue(aside.startswith(self.wt + ".leftover-"))
        self.assertLessEqual(len([c for c in self.calls if c[:2] == ["docker", "run"]]), 3)

    def test_no_docker_or_a_fake_machine_runs_nothing(self):
        with mock.patch.object(fx.shutil, "which", lambda n, **kw: None), \
                mock.patch.object(fx, "try_out", lambda *a, **kw: self.fail("docker called")):
            self.assertFalse(fx.leftover_delete_as_root(self.wt))
        with mock.patch.dict(os.environ, {"FACTORY_FAKE_MACHINE": "x"}), \
                mock.patch.object(fx, "try_out", lambda *a, **kw: self.fail("docker called")):
            self.assertFalse(fx.leftover_delete_as_root(self.wt))

    def test_a_root_folder_is_never_mounted(self):
        a, b = self.docker()
        with a, b:
            self.assertFalse(fx.leftover_delete_as_root("/"))
            self.assertFalse(fx.leftover_delete_as_root("/usr"))
        self.assertEqual([c for c in self.calls if c[:2] == ["docker", "run"]], [])


if __name__ == "__main__":
    unittest.main()
