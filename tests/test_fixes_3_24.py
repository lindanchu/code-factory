"""Tests for the fixes of 3.24 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

A factory of one repository that gets a second; protected paths told by fx checks; an earlier run's leftovers never
block a clone; a split-build package's UI check; ZAP's threads and rules; an accessibility violation a person
accepted; what a job did to the design system; the design compared with the design system in the pull request.
"""

import json
import os
import shutil
import stat
import types
import unittest
from unittest import mock

from test_project_gate import GateCase
from test_project_init import InitCase
from test_project_repos import ProjectCase
from test_security import fx, prompt_text, sh, slurp, write


# --------------------------------------------------------------------------
# #67 one repository becomes several

class OneToSeveralTest(InitCase):
    def test_the_permission_file_and_plain_citations_take_the_first_name(self):
        seed = os.path.join(self.tmp, "seed-more-be")
        sh(["git", "clone", "-q", self.origin["be"], seed], self.tmp)
        write(os.path.join(seed, "src", "api.ts"), "export const a = 1;\n")
        sh(["git", "add", "-A"], seed)
        sh(["git", "commit", "-q", "-m", "api"], seed)
        sh(["git", "push", "-q", "origin", "HEAD:main"], seed)
        self.init("--project-name", "shop", "--repo", "be=%s" % self.origin["be"])
        write(self.path("stack", "permissions.json"), json.dumps({"none": "no app yet"}))
        write(self.path("knowledge", "be", "api.md"),
              "# API\n\nSee `src/api.ts:1` and `missing/file.ts`.\n\n```\n`src/api.ts`\n```\n")
        os.makedirs(self.path("jobs", "LOCAL-1"))
        write(self.path("jobs", "LOCAL-1", "permissions.json"), "{}")
        write(self.path("jobs", "LOCAL-1", "job.json"), json.dumps({"id": "LOCAL-1", "stage": "build"}))
        res = self.init("--repo", "fe=%s" % self.origin["fe"])
        self.assertTrue(os.path.isfile(self.path("stack", "permissions-be.json")))
        self.assertFalse(os.path.exists(self.path("stack", "permissions.json")))
        self.assertTrue(os.path.isfile(self.path("jobs", "LOCAL-1", "permissions-be.json")))
        text = slurp(self.path("knowledge", "be", "api.md"))
        self.assertIn("`be:src/api.ts:1`", text)
        self.assertIn("`missing/file.ts`", text, "a path the repository does not have stays as it is")
        self.assertIn("```\n`src/api.ts`\n```", text, "nothing inside a code block changes")
        self.assertTrue(any("now name their repository" in n for n in res["notes"]), res["notes"])
        self.assertIn("fx new refuses jobs until", res["next"])
        ctx = self.ctx()
        self.assertTrue(fx.perm_file(fx.repo_ctx(ctx, "be")).endswith("stack/permissions-be.json"))


# --------------------------------------------------------------------------
# #68 fx checks says what the gate would refuse first

class ChecksGuardTest(GateCase):
    extra = {"be": {"protected_paths": ["tests/*"]}}

    def setUp(self):
        super().setUp()
        self.marker = os.path.join(self.tmp, "checks-ran")
        write(os.path.join(self.factory, "checks", "be.sh"), "#!/usr/bin/env bash\ntouch %s\n" % self.marker)
        self.commit_factory()
        self.push_base("be", {"tests/a.test.ts": "old\n"})
        self.job = self.job_for("be")
        self.commit_in(self.work(self.job, "be"), "tests/a.test.ts", "old\nnew describe\n")

    def test_a_protected_test_fails_before_the_script(self):
        code, res = self.fx("checks", self.job)
        self.assertEqual(code, 1, res)
        self.assertIn("Protected file modified: tests/a.test.ts", res["problems"][0])
        self.assertFalse(os.path.exists(self.marker), "the script did not run")

    def test_what_a_human_allowed_runs(self):
        write(os.path.join(self.factory, "overrides", "%s.json" % self.job),
              json.dumps({"unprotect": ["be:tests/a.test.ts"], "accepted_rules": [], "approved": "the lead"}))
        code, res = self.fx("checks", self.job)
        self.assertEqual(code, 0, res)
        self.assertTrue(os.path.exists(self.marker))


# --------------------------------------------------------------------------
# #69 an earlier run's leftovers never block a clone

class CloneOverLeftoversTest(ProjectCase):
    def test_a_fresh_clone_where_a_root_owned_folder_was(self):
        ctx = self.ctx()
        dest = os.path.join(ctx.work, "_audit-be")
        sub = os.path.join(dest, "vendor")
        write(os.path.join(sub, "lib.php"), "x\n")
        os.chmod(sub, stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(lambda: [os.chmod(os.path.join(d, x), stat.S_IRWXU) for d, ds, _ in os.walk(ctx.work)
                                 for x in ds])
        with mock.patch.object(fx, "leftover_delete_as_root", return_value=False):
            fx.clone_project(ctx, dest, repo="be")
        self.assertTrue(os.path.isdir(os.path.join(dest, ".git")))
        self.assertEqual(len(fx.trash_leftovers(ctx)), 1)


# --------------------------------------------------------------------------
# #77 a package's UI check on its own clone

class PackageUiTest(GateCase):
    def test_the_package_clone_and_ports(self):
        job_id = self.job_for("be,fe")
        ctx = self.ctx()
        job = ctx.load(job_id)
        clone = os.path.join(self.tmp, "wp1-clone")
        os.makedirs(clone)
        job["split"] = {"packages": {"wp1": {"repo": "fe", "clone": clone, "port": 6123, "db": "x"}}}
        who = fx.wp_ui_job(ctx, job, "wp1")
        self.assertEqual(who["repos"]["fe"]["worktree"], clone)
        self.assertEqual(who["repos"]["be"]["worktree"], job["repos"]["be"]["worktree"])
        self.assertEqual((who["port"], who["of"]), (6123, job_id))
        with self.assertRaises(fx.FxError):
            fx.wp_ui_job(ctx, job, "wp9")
        self.assertEqual(fx.build_parser().parse_args(["ui", job_id, "--wp", "wp1"]).wp, "wp1")


# --------------------------------------------------------------------------
# #70 ZAP's threads and rules

class Cfg:
    def __init__(self, **kv):
        self.kv = kv

    def c(self, key, default=None):
        return self.kv.get(key, default)


class ZapLimitsTest(unittest.TestCase):
    def runs(self, **kv):
        ctx = Cfg(**dict({"security.zap_mode": "full", "security.zap_openapi": "/openapi.json"}, **kv))
        with mock.patch.object(fx, "zap_mode", lambda c: "full"):
            return {r[0]: " ".join(r[2]) for r in fx.zap_runs(ctx, "http://app/")}

    def test_a_web_scan_takes_four_threads_by_default(self):
        got = self.runs()
        self.assertIn("scanner.threadPerHost=4", got["zap"])
        self.assertNotIn("threadPerHost", got["zap-api"])
        got = self.runs(**{"security.zap_threads": 2})
        self.assertIn("scanner.threadPerHost=2", got["zap"])
        self.assertIn("scanner.threadPerHost=2", got["zap-api"])

    def test_rules_turned_off(self):
        got = self.runs(**{"security.zap_disable_rules": ["40026"]})
        self.assertIn("-c %s" % fx.ZAP_RULES_FILE, got["zap"])
        self.assertEqual(fx.zap_rules_text(Cfg(**{"security.zap_disable_rules": [40026]})),
                         "40026\tIGNORE\t(security.zap_disable_rules)\n")


# --------------------------------------------------------------------------
# #75 #76 an accessibility violation a person accepted

A11Y = {"steps": [], "a11y": [{"id": "color-contrast", "impact": "serious", "page": "dialog: delete", "help": "x",
                               "nodes": [".dlg .btn-primary"]},
                              {"id": "label", "impact": "critical", "page": "form", "help": "y", "nodes": ["#name"]}]}


class A11yAcceptedTest(GateCase):
    def test_only_what_was_accepted_is_a_note(self):
        job_id = self.job_for("be")
        write(os.path.join(self.factory, "overrides", "%s.json" % job_id), json.dumps({
            "unprotect": [], "approved": "the lead, today",
            "accepted_rules": [{"rule": "color-contrast", "path": "dialog:*", "reason": "axe reads the backdrop"}]}))
        ctx = self.ctx()
        rep_ = fx.ui_judge(ctx, json.loads(json.dumps(A11Y)), ctx.load(job_id))
        self.assertEqual(len(rep_["blocking"]), 1, rep_["blocking"])
        self.assertIn("label", rep_["blocking"][0])
        self.assertTrue(any("accepted by a human" in n and "axe reads the backdrop" in n for n in rep_["notes"]))
        rep_ = fx.ui_judge(ctx, json.loads(json.dumps(A11Y)))
        self.assertEqual(len(rep_["blocking"]), 2, "without the job, nothing of its own is accepted")


# --------------------------------------------------------------------------
# #72 what a job did to the design system; #73 the design compared with it

class DesignSystemTest(GateCase):
    extra = {"be": {"ui_checks": {"ds_paths": ["src/ds/**"]}}}

    def test_the_gate_names_them_for_the_reviewers(self):
        job = self.job_for("be")
        wt = self.work(job, "be")
        write(os.path.join(wt, "src", "ds", "Progress.vue"), "<template/>\n")
        write(os.path.join(wt, "src", "Splash.vue"),
              "<style scoped>\n.splash :deep(.ds-progress__bar) { transition: none; }\n</style>\n")
        sh(["git", "add", "-A"], wt)
        sh(["git", "commit", "-q", "-m", "splash"], wt)
        code, res = self.gate(job)
        md = self.checks_md(job)
        self.assertIn(fx.DS_FLAGS_MD, md)
        self.assertIn("design system file changed: src/ds/Progress.vue", md)
        self.assertIn("src/Splash.vue:2 restyles inside a child component", md)
        self.assertEqual(len(self.raw(job)["ds_flags"]), 2)

    def test_design_vs_ds_goes_into_the_pull_request(self):
        job = self.job_for("be")
        write(os.path.join(self.factory, "jobs", job, fx.DESIGN_VS_DS),
              "# Design vs design system\n\n| Part | Design | DS | Decision |\n|---|---|---|---|\n"
              "| Progress | 3 px | 4 px | DS as it is |\n")
        ctx = self.ctx()
        body = fx.pr_body(ctx, ctx.load(job))
        self.assertIn("## Design and design system", body)
        self.assertIn("| Progress | 3 px | 4 px | DS as it is |", body)


if __name__ == "__main__":
    unittest.main()
