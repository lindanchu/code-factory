"""Tests for #57 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests -p 'test_issue_57.py'

A job's clone is partial (blob:none). A package's clone and the API scan's copy fetch from it, and git serves only what
it holds (upload-pack never downloads on another clone's behalf), so after the job's branch merged a large base update,
whose older file versions the job's clone never needed, `fx wp next` failed with "could not fetch <sha> from promisor
remote" and "bad pack header". The job's clone now first downloads, from the repository's URL, what that fetch will
want. Real git repositories: a bare origin that allows filters, the job's partial clone of it, a package's clone.
"""

import os
import shutil
from unittest import mock

from test_security import fx, write, sh, FxTestCase


class PartialJobCloneTest(FxTestCase):
    def setUp(self):
        super().setUp()
        sh(["git", "config", "uploadpack.allowFilter", "true"], self.f.origin)
        # The job's clone as fx makes it from a remote: partial (a local path would be cloned whole).
        shutil.rmtree(self.f.wt)
        sh(["git", "clone", "-q", "--filter=blob:none", "file://" + self.f.origin, self.f.wt], self.tmp)
        sh(["git", "checkout", "-q", "-b", self.f.branch, "origin/main"], self.f.wt)
        self.assertTrue(fx.is_partial_clone(self.f.wt))
        self.ctx = self.f.ctx()
        self.job = self.ctx.load("T-1")
        self.pc = self.f.wt + "--wp1"
        self.job["split"] = {"mode": "split", "packages": {"wp1": {
            "clone": self.pc, "branch": self.f.branch + "--wp1", "repo": "proj", "owns": ["*"], "status": "pending",
            "title": "all of it"}}}

    def base_update(self, n=25):
        """Many commits on the base branch, each changing files: merged into the job's branch, the job's clone holds
        only their trees and the files of the merge's result, not their older versions."""
        seed = os.path.join(self.tmp, "seed")
        sh(["git", "pull", "-q", self.f.origin, "main"], seed)
        for i in range(n):
            write(os.path.join(seed, "lib", "f%d.txt" % i), "version %d\n" % i)
            write(os.path.join(seed, "big.txt"), "line\n" * (i + 1))
            sh(["git", "add", "-A"], seed)
            sh(["git", "commit", "-q", "-m", "base %d" % i], seed)
        sh(["git", "push", "-q", self.f.origin, "main"], seed)
        sh(["git", "fetch", "-q", "origin", "main"], self.f.wt)
        sh(["git", "merge", "-q", "--no-edit", "origin/main"], self.f.wt)

    def missing(self, clone):
        out = sh(["git", "rev-list", "--objects", "--all", "--missing=print"], clone)
        return [l for l in out.splitlines() if l.startswith("?")]

    def test_a_package_clone_takes_a_large_base_update_merged_into_the_job(self):
        fx.wp_open_clone(self.ctx, self.job, "wp1")  # made before the update, as in the issue
        self.base_update()
        self.assertTrue(self.missing(self.f.wt), "the job's clone should lack the update's older file versions")
        cfg_before = sh(["git", "config", "--list", "--local"], self.f.wt)
        fx.wp_open_clone(self.ctx, self.job, "wp1")
        self.assertEqual(sh(["git", "rev-parse", "HEAD"], self.pc), sh(["git", "rev-parse", "HEAD"], self.f.wt))
        with open(os.path.join(self.pc, "lib", "f24.txt")) as f:
            self.assertEqual(f.read(), "version 24\n")
        # only what the package's fetch needed, and no new promisor remote noted in the clone's config
        self.assertEqual(sh(["git", "config", "--list", "--local"], self.f.wt), cfg_before)

    def test_without_the_fill_the_fetch_fails_as_in_the_issue_and_says_so(self):
        fx.wp_open_clone(self.ctx, self.job, "wp1")
        self.base_update()
        with mock.patch.object(fx, "partial_fill", lambda *a, **kw: None):
            with self.assertRaises(fx.FxError) as cm:
                fx.wp_open_clone(self.ctx, self.job, "wp1")
        self.assertEqual(cm.exception.code, 3)
        self.assertIn("package wp1's clone could not fetch", str(cm.exception))

    def test_an_unreachable_remote_is_said_plainly(self):
        fx.wp_open_clone(self.ctx, self.job, "wp1")
        self.base_update()
        gone = os.path.join(self.tmp, "gone.git")
        with mock.patch.object(fx, "git_url", lambda ctx, repo: gone), \
                mock.patch.object(type(self.ctx), "url", lambda s, repo=None: gone):
            with self.assertRaises(fx.FxError) as cm:
                fx.wp_open_clone(self.ctx, self.job, "wp1")
        self.assertEqual(cm.exception.code, 3)
        self.assertIn("could not download", str(cm.exception))
        self.assertIn("can be reached", str(cm.exception))

    def test_integrating_a_package_after_the_update(self):
        fx.wp_open_clone(self.ctx, self.job, "wp1")
        write(os.path.join(self.pc, "pkg.txt"), "the package's work\n")
        sh(["git", "add", "pkg.txt"], self.pc)
        sh(["git", "commit", "-q", "-m", "package work"], self.pc)
        self.base_update()
        problems = fx.wp_integrate(self.ctx, self.job, "wp1")
        self.assertEqual(problems, [])
        self.assertIn("pkg.txt", sh(["git", "ls-files"], self.f.wt).split())

    def test_the_api_scans_copy_follows_the_job_after_the_update(self):
        twin = fx.zap_twin_clone(self.ctx, "proj", self.f.wt)
        self.base_update()
        head = sh(["git", "rev-parse", "HEAD"], self.f.wt).strip()
        self.assertEqual(fx.zap_twin_clone(self.ctx, "proj", self.f.wt), twin)
        self.assertEqual(sh(["git", "rev-parse", "HEAD"], twin).strip(), head)

    def test_a_full_clone_is_left_alone(self):
        full = os.path.join(self.tmp, "full")
        sh(["git", "clone", "-q", self.f.origin, full], self.tmp)
        with mock.patch.object(fx, "run_sep", side_effect=AssertionError("nothing to list")):
            self.assertIsNone(fx.partial_fill(self.ctx, full, "proj", "HEAD"))


if __name__ == "__main__":
    import unittest
    unittest.main()
