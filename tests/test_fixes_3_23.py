"""Tests for the fixes of 3.23 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

A design package a ticket links on a design site the factory names; what a clone's removal could not delete (files a
container wrote as root): deleted through a container, else kept in <work>/_trash, and never taken for a clone.
"""

import json
import os
import shutil
import stat
import unittest
from unittest import mock

from test_project_gate import GateCase
from test_security import fx, prompt_text, sh, slurp, write

SITE = "https://design.example.test/site"
FEATURES = [{"slug": "orders", "name": "Orders", "kind": "feature", "dir": "features/orders", "package": "v1.4",
             "files": {"spec.md": "a", "screen.html": "b", "data.json": "c", "changes.md": "d",
                       "autotest-states.json": "e"}}]
PAGES = {
    SITE + "/admin/features.json": json.dumps(FEATURES).encode(),
    SITE + "/admin/features/orders/spec.md": b"# Orders - Spec\n\n## States\n",
    SITE + "/admin/features/orders/screen.html": b"<html><body>orders</body></html>",
    SITE + "/admin/features/orders/data.json": b"{}",
    SITE + "/admin/features/orders/changes.md": b"# Orders \xe2\x80\x94 g\xc3\xb3i v1.4\n",
}


def fake_get(url, limit):
    if url in PAGES:
        return PAGES[url], None
    return None, "HTTP 403"


# --------------------------------------------------------------------------
# a design package linked on a design site

class DesignSiteTest(GateCase):
    top = {"design": {"sites": [SITE + "/"]}}

    def setUp(self):
        super().setUp()
        self.job = self.job_for("be")
        write(os.path.join(self.factory, "jobs", self.job, "issue.md"),
              "# Orders\n\nDesign: %s/admin/features/orders/spec.md and the screen %s/admin/features/orders/screen.html.\n"
              "Also https://other.example.test/x/features/orders/spec.md (another host).\n" % (SITE, SITE))

    def unpack(self):
        with mock.patch.object(fx, "design_site_get", side_effect=fake_get) as got:
            ctx = self.ctx()
            job = fx.job_design_unpack(ctx, ctx.load(self.job))
        return job, got

    def test_the_feature_is_fetched_and_named_in_the_spec_prompt(self):
        job, got = self.unpack()
        pkg = os.path.join(self.factory, "jobs", self.job, "design", "orders-v1.4")
        self.assertEqual(slurp(os.path.join(pkg, "screen.html")), "<html><body>orders</body></html>")
        self.assertEqual(fx.design_packages(job["design"]["dir"]), [pkg])
        self.assertEqual(job["design"]["sites"][SITE + "/admin/features/orders"]["version"], "v1.4")
        self.assertTrue(any("autotest-states.json: HTTP 403" in p for p in job["design"]["problems"]), job["design"])
        self.assertEqual(job["design"]["unfetched"], ["https://other.example.test/x/features/orders/spec.md"])
        self.assertFalse(any("other.example.test" in c.args[0] for c in got.call_args_list), "never another host")
        with mock.patch.object(fx, "design_site_get", side_effect=fake_get):
            text = prompt_text(self.ok("ctx", self.job, "--agent", "spec"))
        self.assertIn("Design package of the ticket", text)
        self.assertIn("autotest-states.json: HTTP 403", text)
        self.assertIn("not in design.sites", text)

    def test_the_same_version_is_not_fetched_again(self):
        self.unpack()
        PAGES[SITE + "/admin/features/orders/autotest-states.json"] = b"{}"
        self.addCleanup(PAGES.pop, SITE + "/admin/features/orders/autotest-states.json")
        job, got = self.unpack()  # the earlier one had a problem: fetched again, and now it is whole
        self.assertFalse(job["design"]["sites"][SITE + "/admin/features/orders"]["problems"])
        job, got = self.unpack()
        self.assertEqual([c.args[0] for c in got.call_args_list], [SITE + "/admin/features.json"])

    def test_no_site_named_fetches_nothing(self):
        cfg = self.config()
        cfg.pop("design")
        self.write_config(cfg)
        self.commit_factory()
        job, got = self.unpack()
        got.assert_not_called()
        self.assertEqual(len(job["design"]["unfetched"]), 3)

    def test_a_file_name_that_climbs_out_is_left_out(self):
        bad = [dict(FEATURES[0], files={"../../x.md": "a", "spec.md": "b"})]
        with mock.patch.dict(PAGES, {SITE + "/admin/features.json": json.dumps(bad).encode()}):
            job, _ = self.unpack()
        self.assertTrue(any("not a plain file name" in p for p in job["design"]["problems"]), job["design"])
        self.assertFalse(os.path.exists(os.path.join(self.factory, "jobs", self.job, "x.md")))


# --------------------------------------------------------------------------
# what a clone's removal could not delete

def undeletable(folder):
    """A folder this user cannot empty, as files a container wrote as root are: a subfolder without write access."""
    sub = os.path.join(folder, "vendor")
    write(os.path.join(sub, "lib.php"), "x\n")
    os.chmod(sub, stat.S_IRUSR | stat.S_IXUSR)


def free(top):
    for d, dirs, _ in os.walk(top):
        for x in dirs:
            os.chmod(os.path.join(d, x), stat.S_IRWXU)


class LeftoverTest(GateCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(free, self.tmp)
        self.job = self.job_for("be")
        self.wt = self.work(self.job, "be")

    def test_no_git_clone_is_no_clone_for_setup(self):
        shutil.rmtree(os.path.join(self.wt, ".git"))
        code, res = self.fx("setup", self.job)
        self.assertEqual(code, 3, res)
        self.assertEqual(res.get("next"), "rework")
        self.assertFalse(self.raw(self.job)["repos"]["be"]["setup_done"])

    def test_a_merged_repository_s_leftover_goes_to_the_trash(self):
        shutil.rmtree(os.path.join(self.wt, ".git"))
        undeletable(self.wt)
        notes = []
        with mock.patch.object(fx, "leftover_delete_as_root", return_value=False):
            ctx = self.ctx()
            job = ctx.load(self.job)
            fx.rework_merged(ctx, job, "be", [], notes)
        self.assertFalse(os.path.exists(self.wt))
        trash = fx.trash_leftovers(self.ctx())
        self.assertEqual(len(trash), 1, trash)
        self.assertIn(os.sep + "_trash" + os.sep, trash[0])
        self.assertTrue(any("moved to" in n for n in notes), notes)
        res = self.ok("doctor")
        row = next(c for c in res["checks"] if c["check"] == "files fx could not delete (advice)")
        self.assertIn("sudo rm -rf", row["detail"])

    def test_busybox_is_pulled_only_when_no_image_here_deletes_it(self):
        calls = []
        os.makedirs(os.path.join(self.tmp, "gone"))

        def try_out(cmd, timeout=20, env=None):
            calls.append(cmd)
            if cmd[:2] == ["docker", "run"] and "busybox:latest" in cmd:
                shutil.rmtree(os.path.join(self.tmp, "gone"))
            return ""
        with mock.patch.dict(os.environ, {"FACTORY_FAKE_MACHINE": ""}), \
                mock.patch.object(fx.shutil, "which", return_value="/usr/bin/docker"), \
                mock.patch.object(fx, "leftover_images", return_value=["app:dev"]), \
                mock.patch.object(fx, "try_out", side_effect=try_out):
            self.assertTrue(fx.leftover_delete_as_root(os.path.join(self.tmp, "gone")))
        self.assertIn(["docker", "pull", "-q", "busybox:latest"], calls)
        runs = [c for c in calls if c[:2] == ["docker", "run"]]
        self.assertEqual([c[c.index("--entrypoint") + 4] for c in runs], ["app:dev", "busybox:latest"])


if __name__ == "__main__":
    unittest.main()
