"""Tests for #54 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

#47 made a rework clone again over a folder of leftovers. What was still open: a cleanup that could neither delete nor
move the folder aside marked the clone removed all the same, and a rework over such a folder stopped with a traceback.
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from test_security import fx
from test_issue_47 import REAL_RMTREE, keep_leftovers


_NO_ROOT_DELETE = mock.patch.object(fx, "leftover_delete_as_root", lambda *a, **kw: False)


def setUpModule():
    _NO_ROOT_DELETE.start()  # these tests are about what stays: no Docker of this machine deletes it for them


def tearDownModule():
    _NO_ROOT_DELETE.stop()


def cannot_rename(src, dst):
    raise PermissionError(13, "Permission denied", src)


class DropCloneThatStaysTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fx-54-")
        self.addCleanup(REAL_RMTREE, self.tmp, True)
        self.wt = os.path.join(self.tmp, "work", "T-9")
        os.makedirs(os.path.join(self.wt, "vendor"))
        open(os.path.join(self.wt, "vendor", "root-owned.bin"), "w").close()
        self.job = {"id": "T-9", "repos": {"app": {"worktree": self.wt, "role": "change"}}}
        self.ctx = mock.Mock(work=os.path.join(self.tmp, "work"))
        self.ctx.job_dir.return_value = os.path.join(self.tmp, "jobs", "T-9")

    def drop(self, rename=os.rename):
        with mock.patch.object(fx.shutil, "rmtree", keep_leftovers), \
                mock.patch.object(fx.os, "rename", rename), \
                mock.patch.object(fx, "job_names", lambda j, *a: list(j["repos"])), \
                mock.patch.object(fx, "app_stop", lambda *a: None), \
                mock.patch.object(fx, "clone_containers_stop", lambda *a: None), \
                mock.patch.object(fx, "job_boxes_rest", lambda *a, **kw: None):
            return fx.drop_clone(self.ctx, self.job, force=True)

    def test_a_folder_that_could_not_go_is_not_marked_removed(self):
        got = self.drop(rename=cannot_rename)
        self.assertTrue(os.path.lexists(self.wt))
        self.assertNotIn("clone_removed_at", self.job["repos"]["app"])
        self.assertIn("could not be moved aside", got)

    def test_a_folder_moved_aside_is_marked_removed(self):
        self.drop()
        self.assertFalse(os.path.lexists(self.wt))
        self.assertIn("clone_removed_at", self.job["repos"]["app"])


class ReworkOverAFolderThatStaysTest(unittest.TestCase):
    def test_it_fails_plainly_naming_the_folder(self):
        tmp = tempfile.mkdtemp(prefix="fx-54-rw-")
        self.addCleanup(REAL_RMTREE, tmp, True)
        wt = os.path.join(tmp, "T-1")
        os.makedirs(os.path.join(wt, "vendor"))
        open(os.path.join(wt, "vendor", "root-owned.bin"), "w").close()
        job = {"id": "T-1", "repos": {"app": {"worktree": wt, "role": "change", "branch": "b"}}}
        with mock.patch.object(fx.shutil, "rmtree", keep_leftovers), \
                mock.patch.object(fx.os, "rename", cannot_rename), \
                mock.patch.object(fx, "job_clone", lambda *a, **kw: self.fail("cloned over leftovers")):
            with self.assertRaises(fx.FxError) as cm:
                fx.rework_clone(mock.Mock(work=tmp), job, "app", [], {"b": "x"})
        self.assertEqual(cm.exception.code, 3)
        self.assertIn(wt, str(cm.exception))
        self.assertIn("sudo rm -rf", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
