"""Tests for #47 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

A clone folder that only kept what could not be deleted (files a container wrote as another user) is no clone: the
cleanup moves it aside and says so, and a rework clones again instead of handing the builder a folder without git.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from test_security import fx
import test_jobs_store
from test_security import sh

REAL_RMTREE = shutil.rmtree


_NO_ROOT_DELETE = mock.patch.object(fx, "leftover_delete_as_root", lambda *a, **kw: False)


def setUpModule():
    _NO_ROOT_DELETE.start()  # these tests are about what stays: no Docker of this machine deletes it for them


def tearDownModule():
    _NO_ROOT_DELETE.stop()


def keep_leftovers(path, ignore_errors=False, **kw):
    """rmtree as it goes for a folder holding a file of another user: what it may delete goes, the rest stays."""
    for root, dirs, files in os.walk(path, topdown=False):
        for f in files:
            if f != "root-owned.bin":
                os.remove(os.path.join(root, f))
        for d in dirs:
            try:
                os.rmdir(os.path.join(root, d))
            except OSError:
                pass


class ClonePresentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fx-47-")
        self.addCleanup(REAL_RMTREE, self.tmp, True)

    def test_only_the_top_of_a_work_tree_is_a_clone(self):
        wt = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(wt, "sub"))
        subprocess.run(["git", "init", "-q", wt], check=True)
        self.assertTrue(fx.clone_present(wt))
        self.assertFalse(fx.clone_present(os.path.join(wt, "sub")))
        self.assertFalse(fx.clone_present(os.path.join(self.tmp, "missing")))
        self.assertFalse(fx.clone_present(None))

    def test_a_folder_of_leftovers_is_no_clone(self):
        wt = os.path.join(self.tmp, "left")
        os.makedirs(os.path.join(wt, "vendor"))
        open(os.path.join(wt, "vendor", "root-owned.bin"), "w").close()
        self.assertFalse(fx.clone_present(wt))

    def test_leftovers_that_cannot_be_deleted_are_moved_aside(self):
        wt = os.path.join(self.tmp, "left")
        os.makedirs(os.path.join(wt, "vendor"))
        open(os.path.join(wt, "vendor", "root-owned.bin"), "w").close()
        with mock.patch.object(fx.shutil, "rmtree", keep_leftovers):
            aside = fx.clone_leftover_aside(wt)
        self.assertFalse(os.path.lexists(wt))
        self.assertTrue(aside.startswith(wt + ".leftover-"))
        self.assertTrue(os.path.isfile(os.path.join(aside, "vendor", "root-owned.bin")))

    def test_what_can_be_deleted_leaves_nothing_aside(self):
        wt = os.path.join(self.tmp, "gone")
        os.makedirs(wt)
        self.assertIsNone(fx.clone_leftover_aside(wt))
        self.assertFalse(os.path.lexists(wt))
        self.assertIsNone(fx.clone_leftover_aside(wt))


class ReworkOverLeftoversTest(test_jobs_store.FinishedJobMovesTest):
    """The job was handed off and its clone removed, but the clone's folder kept files of another user."""

    def leftover_clone(self):
        wt = os.path.join(self.f.ctx().work, "T-1")
        os.makedirs(os.path.join(wt, "vendor"), exist_ok=True)
        open(os.path.join(wt, "vendor", "root-owned.bin"), "w").close()
        return wt

    def test_rework_clones_again_and_moves_the_leftovers_aside(self):
        sh(["git", "push", "-q", "origin", self.f.branch], self.f.wt)
        wt = self.leftover_clone()
        with mock.patch.object(fx.shutil, "rmtree", keep_leftovers):
            code, res = self.fx("rework", "T-1", "again please")
        self.assertEqual(code, 0, res)
        job = self.restored()
        self.assertEqual(job["worktree"], wt)
        self.assertTrue(fx.clone_present(wt))
        self.assertTrue(res["setup_needed"])
        self.assertTrue(any(".leftover-" in n and "moved to" in n for n in res["notes"]), res["notes"])
        trash = os.path.join(self.f.ctx().work, fx.TRASH_DIR)  # 3.23: into <work>/_trash, which fx doctor names
        asides = [d for d in os.listdir(trash) if "T-1.leftover-" in d]
        self.assertEqual(len(asides), 1)

    def test_a_rework_that_still_has_no_clone_fails_plainly(self):
        sh(["git", "push", "-q", "origin", self.f.branch], self.f.wt)
        self.leftover_clone()
        with mock.patch.object(fx, "rework_clone", lambda *a, **kw: None):
            code, res = self.fx("rework", "T-1", "again please")
        self.assertEqual(code, 3, res)
        self.assertIn("no git clone", res["error"])

    # the inherited tests run in their own class already
    test_paths_move_and_the_rest_stays = None
    test_what_only_the_old_machine_knew_goes = None
    test_it_says_so_in_its_history = None
    test_show_status_and_board = None
    test_it_is_not_asking_for_a_human = None
    test_rework_clones_the_branch_from_the_remote = None
    test_rework_when_the_branch_is_gone_says_so = None


class DropCloneLeftoversTest(unittest.TestCase):
    def test_the_answer_names_what_was_left(self):
        tmp = tempfile.mkdtemp(prefix="fx-47-drop-")
        self.addCleanup(REAL_RMTREE, tmp, True)
        wt = os.path.join(tmp, "work", "T-9")
        os.makedirs(os.path.join(wt, "vendor"))
        open(os.path.join(wt, "vendor", "root-owned.bin"), "w").close()
        job = {"id": "T-9", "repos": {"app": {"worktree": wt, "role": "change"}}}
        ctx = mock.Mock(work=os.path.join(tmp, "work"))
        ctx.job_dir.return_value = os.path.join(tmp, "jobs", "T-9")
        with mock.patch.object(fx.shutil, "rmtree", keep_leftovers), \
                mock.patch.object(fx, "job_names", lambda j, *a: list(j["repos"])), \
                mock.patch.object(fx, "app_stop", lambda *a: None), \
                mock.patch.object(fx, "clone_containers_stop", lambda *a: None), \
                mock.patch.object(fx, "job_boxes_rest", lambda *a, **kw: None):
            got = fx.drop_clone(ctx, job, force=True)
        self.assertIn("moved to %s" % os.path.join(tmp, "work", fx.TRASH_DIR, ""), got)
        self.assertIn("T-9.leftover-", job["repos"]["app"]["clone_leftover"])
        self.assertFalse(os.path.lexists(wt))
        self.assertIn("clone_removed_at", job["repos"]["app"])


if __name__ == "__main__":
    unittest.main()
