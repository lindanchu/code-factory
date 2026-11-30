"""Tests for #61 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests -p 'test_issue_61.py'

semgrep's baseline scan checks the merge base out in the job's clone itself (git reset --hard while the clone is clean,
back to the commit after). One that failed part way, git unable to unlink files in a root-owned .pnpm-store, left the
job's branch on the base, and the next gate saw the job's own work as hundreds of uncommitted and untracked files. Now
the clone is always put back on its branch and commit and checked; a round whose clone was moved is void (the factory's
problem, not the job's), and a package manager's cache is never scanned.
"""

import json
import os
import stat
import sys
from unittest import mock

from test_security import fx, write, sh, load_json, FxTestCase

# semgrep as it fails in the issue: its baseline checkout done (git reset --hard to the merge base), then it dies before
# its way back. STUB_61=lock: the folder git must write to get back is not this user's any more.
SEMGREP_61 = r'''#!%s -I
import json, os, subprocess, sys
args = sys.argv[1:]
if "--baseline-commit" in args and os.environ.get("STUB_61") != "fine":
    subprocess.run(["git", "reset", "-q", "--hard", args[args.index("--baseline-commit") + 1]], check=True)
    if os.environ.get("STUB_61") == "lock":
        os.makedirs("cache", exist_ok=True)
        os.chmod("cache", 0o555)
    sys.stderr.write(os.environ.get("STUB_61_SAY", "error: something went wrong\n"))
    sys.exit(128)
print(json.dumps({"results": [], "errors": []}))
'''


class SemgrepBaselineTest(FxTestCase):
    def setUp(self):
        super().setUp()
        p = os.path.join(self.f.bin, "semgrep")
        write(p, SEMGREP_61 % sys.executable)
        os.chmod(p, 0o755)
        self.addCleanup(self.unlock)
        self.f.commit({"app.py": "x = 1\n", "cache/kept.txt": "the job's file\n"})
        self.head = self.rev("HEAD")

    def unlock(self):
        d = os.path.join(self.f.wt, "cache")
        if os.path.isdir(d):
            os.chmod(d, stat.S_IRWXU)

    def rev(self, what):
        return sh(["git", "rev-parse", what], self.f.wt).strip()

    def assert_back_on_the_job(self):
        self.assertEqual(self.rev("HEAD"), self.head)
        self.assertEqual(sh(["git", "symbolic-ref", "--short", "HEAD"], self.f.wt).strip(), self.f.branch)
        self.assertEqual(sh(["git", "status", "--porcelain"], self.f.wt).strip(), "")

    def test_the_clone_is_put_back_and_the_round_is_void(self):
        code, res = self.gate()
        self.assertEqual(code, 3, res)
        self.assertTrue(res.get("void"), res)
        self.assertEqual(res.get("next"), "gate")  # the cause may be gone: the gate runs again
        self.assertIn("baseline checkout", res["error"])
        self.assertIn("put the clone back", res["error"])
        self.assert_back_on_the_job()
        job = load_json(os.path.join(self.f.jd, "job.json"))
        self.assertEqual(job["void"]["round"], 1)
        # the next gate sees the job's work as committed, not as hundreds of changed files
        os.environ["STUB_61"] = "fine"
        code, res = self.gate()
        self.assertEqual(res.get("gate"), "PASS", res)

    def test_git_that_cannot_unlink_in_a_cache_folder_goes_to_a_human(self):
        os.environ["STUB_61_SAY"] = "error: unable to unlink old '.pnpm-store/v3/files/00/abc': Permission denied\n"
        code, res = self.gate()
        self.assertEqual(code, 3, res)
        self.assertTrue(res.get("void"), res)
        self.assertEqual(res.get("next"), "stop")
        self.assertIn(".pnpm-store", res["error"])
        self.assertIn("sudo chown -R \"$(id -un)\" %s" % os.path.join(self.f.wt, ".pnpm-store"), res["error"])
        self.assert_back_on_the_job()

    def test_a_clone_that_cannot_be_put_back_says_how(self):
        os.environ["STUB_61"] = "lock"
        code, res = self.gate()
        self.assertEqual(code, 3, res)
        self.assertTrue(res.get("void"), res)
        self.assertEqual(res.get("next"), "stop")
        self.assertIn("could not put it back", res["error"])
        self.assertIn("reset --hard %s" % self.head, res["error"])
        self.assertIn("git could not change cache/kept.txt", res["error"])  # what git said when fx tried
        self.assertNotEqual(self.rev("HEAD"), self.head)  # really stuck, as the error says
        self.unlock()
        fx.clone_put_back(self.f.wt, ("refs/heads/" + self.f.branch, self.head, ""))
        self.assert_back_on_the_job()


class AnythingElseMovingTheCloneTest(FxTestCase):
    def test_a_checks_script_that_moves_head_voids_the_round(self):
        self.f.commit({"app.py": "x = 1\n"})
        self.f.commit({"app.py": "x = 2\n"}, msg="second")
        head = sh(["git", "rev-parse", "HEAD"], self.f.wt).strip()
        write(os.path.join(self.f.factory, "checks.sh"), "git checkout -q --detach HEAD~1\nexit 0\n")
        code, res = self.gate()
        self.assertEqual(code, 3, res)
        self.assertTrue(res.get("void"), res)
        self.assertIn("moved off the commit this round judged", res["error"])
        self.assertEqual(sh(["git", "rev-parse", "HEAD"], self.f.wt).strip(), head)
        self.assertEqual(sh(["git", "symbolic-ref", "--short", "HEAD"], self.f.wt).strip(), self.f.branch)


class PutBackTest(FxTestCase):
    def test_uncommitted_changes_are_carried_not_dropped(self):
        self.f.commit({"app.py": "x = 1\n"})
        before = fx.clone_state(self.f.wt)
        sh(["git", "checkout", "-q", "--detach", "HEAD~1"], self.f.wt)
        write(os.path.join(self.f.wt, "README.md"), "edited by hand\n")
        moved, why = fx.clone_put_back(self.f.wt, before, files=False)
        self.assertTrue(moved)
        self.assertIsNone(why)
        self.assertEqual(fx.clone_state(self.f.wt)[:2], before[:2])
        with open(os.path.join(self.f.wt, "README.md")) as f:
            self.assertEqual(f.read(), "edited by hand\n")

    def test_nothing_moved(self):
        self.assertEqual(fx.clone_put_back(self.f.wt, fx.clone_state(self.f.wt)), (False, None))


class CacheFoldersTest(FxTestCase):
    def test_semgrep_skips_package_manager_caches_even_with_an_older_list(self):
        cfg = load_json(os.path.join(self.f.factory, "factory.json"))
        cfg["security"] = {"semgrep_exclude": ["node_modules", "vendor"]}  # as an older template wrote it
        write(os.path.join(self.f.factory, "factory.json"), json.dumps(cfg))
        skip = fx.semgrep_excludes(self.f.ctx())
        for d in (".pnpm-store", ".yarn/cache", "node_modules"):
            self.assertIn(d, skip)
        self.assertTrue(fx.semgrep_skips(".pnpm-store/v3/files/00/index.js", skip))
        self.assertTrue(fx.semgrep_skips("web/.pnpm-store/x.js", skip))
        self.f.commit({"app.py": "x = 1\n"})
        self.gate()
        argv = self.f.calls("semgrep")[0]["argv"]
        self.assertIn(".pnpm-store", [argv[i + 1] for i, a in enumerate(argv) if a == "--exclude"])

    def test_the_default_list_has_them(self):
        self.assertTrue(set(fx.PM_CACHE_DIRS) <= set(fx.SEMGREP_EXCLUDE))


if __name__ == "__main__":
    import unittest
    unittest.main()
