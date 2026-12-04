"""Tests for the fixes of 3.25 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

ZAP's rules turned off the way ZAP reads them; deep-style flags only where they are style; a cited dot folder
(.github/...) found in the code; a design package's git folder never unpacked. A note on the skill from an install
behind the latest release is not posted; one that may repeat an issue is shown it first; fx doctor and fx new say when
a newer release is out.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

import test_fixes_3_23 as t323
from test_fixes_3_24 import Cfg
from test_project_gate import GateCase
from test_project_init import KnowledgeCase
from test_project_repos import ProjectCase
from test_security import fx, sh, write


# --------------------------------------------------------------------------
# security.zap_disable_rules: a packaged scan stopped at once on "OFF" (exit 3, no report), and the plan's "strength"
# has no Off, so the rule ran anyway

class ZapRulesOffTest(unittest.TestCase):
    def test_the_rules_file_says_ignore(self):
        text = fx.zap_rules_text(Cfg(**{"security.zap_disable_rules": ["40026", 10202]}))
        self.assertEqual(text, "40026\tIGNORE\t(security.zap_disable_rules)\n"
                               "10202\tIGNORE\t(security.zap_disable_rules)\n")

    def test_the_plan_turns_the_rule_off_by_its_threshold(self):
        ctx = Cfg(**{"security.zap_mode": "full", "security.zap_disable_rules": ["40026"]})
        scope = {"web_routes": ["GET /a"], "starts": ["/a"]}
        with mock.patch.object(fx, "zap_mode", lambda c: "full"):
            plan = json.loads(fx.zap_web_plan(ctx, "http://app:5100/", scope, "zap.json"))
        scan = next(j for j in plan["jobs"] if j["type"] == "activeScan")
        self.assertEqual(scan["policyDefinition"]["rules"], [{"id": 40026, "threshold": "off"}])

    @unittest.skipUnless(shutil.which("docker") and subprocess.run(
        ["docker", "image", "inspect", fx.ZAP_IMAGE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=False).returncode == 0, "needs Docker and %s on this machine" % fx.ZAP_IMAGE)
    def test_zap_itself_reads_the_rules_file(self):
        """The packaged scans' own reader, in the image fx runs: a level it does not know stops the scan."""
        d = tempfile.mkdtemp(prefix="fx-zap-rules-")
        self.addCleanup(shutil.rmtree, d, True)
        write(os.path.join(d, fx.ZAP_RULES_FILE), fx.zap_rules_text(Cfg(**{"security.zap_disable_rules": ["40026"]})))
        os.chmod(d, 0o755)
        os.chmod(os.path.join(d, fx.ZAP_RULES_FILE), 0o644)
        r = subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", "%s:/w:ro" % d, "--entrypoint", "python3",
                            fx.ZAP_IMAGE, "-c", "import sys; sys.path.insert(0, '/zap'); from zap_common import load_config;"
                            " d = {}; load_config(open('/w/%s'), d, {}, {}); print(d)" % fx.ZAP_RULES_FILE],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=300, check=False)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("'40026': 'IGNORE'", r.stdout)


# --------------------------------------------------------------------------
# deep-style flags: `>>>` is a shift and `/deep/` a path in a script; they are style only in a style sheet or component

class DeepStyleTest(GateCase):
    extra = {"be": {"ui_checks": {"ds_paths": ["src/ds/**"]}}}

    def test_a_script_shift_and_a_path_are_no_flags(self):
        job = self.job_for("be")
        wt = self.work(job, "be")
        write(os.path.join(wt, "src", "hash.ts"), "import { clone } from '../deep/clone'\n"
                                                  "export const h = (x: number) => (x * 31) >>> 0\n")
        write(os.path.join(wt, "src", "Old.vue"), "<style scoped>\n.card >>> .ds-button { color: red; }\n</style>\n")
        write(os.path.join(wt, "src", "Panel.tsx"), "const css = `.panel :global(.ds-tab) { margin: 0 }`\n")
        sh(["git", "add", "-A"], wt)
        sh(["git", "commit", "-q", "-m", "screens"], wt)
        ctx = self.ctx()
        flags = fx.ds_flags(fx.repo_ctx(ctx, "be") if len(ctx.repos) > 1 else ctx, ctx.load(job))
        text = "\n".join(flags)
        self.assertNotIn("hash.ts", text)
        self.assertIn("src/Old.vue:2 restyles inside a child component", text)
        self.assertIn("src/Panel.tsx:1 restyles inside a child component", text)
        self.assertEqual(len(flags), 2, flags)

    def test_what_counts(self):
        self.assertFalse(fx.deep_style("src/a.ts", "return (h ^ k) >>> 13"))
        self.assertFalse(fx.deep_style("src/a.js", "import x from './deep/x'"))
        self.assertTrue(fx.deep_style("src/a.ts", "styles: [':host ::ng-deep .ds-x { a: b }']"))
        self.assertTrue(fx.deep_style("src/a.scss", ".a /deep/ .b { a: b }"))
        self.assertTrue(fx.deep_style("src/A.vue", ".a >>> .b { a: b }"))
        self.assertFalse(fx.deep_style("src/a.scss", "background: url(/img/deep/x.png)"))


# --------------------------------------------------------------------------
# a cited dot file or folder: `.github/workflows/ci.yml` was read as github/workflows/ci.yml

class DotPathCitationTest(KnowledgeCase):
    def test_a_dot_folder_is_found(self):
        self.push("be", {".github/workflows/ci.yml": "on: push\n", ".eslintrc.json": "{}\n"})
        write(os.path.join(self.factory, "knowledge", "be", "testing.md"),
              "# Testing\n\nCI is `be:.github/workflows/ci.yml:1`, lint `be:.eslintrc.json`.\n")
        res = self.check()
        self.assertTrue(res["clean"], res["problems"])
        self.assertEqual(res["citations_checked"], 5)

    def test_rel_cited(self):
        for given, want in (("./a/b.py", "a/b.py"), ("../a", "a"), ("/a", "a"), (".github/x.yml", ".github/x.yml"),
                            ("./.env.example", ".env.example"), ("a", "a")):
            self.assertEqual(fx.rel_cited(given), want)


# --------------------------------------------------------------------------
# a design package is untrusted data: a git folder in it would hand git its config and hooks when run in there

class DesignGitFolderTest(GateCase):
    top = {"design": {"sites": [t323.SITE + "/"]}}

    def test_a_zip_s_git_folder_is_not_unpacked(self):
        src = os.path.join(self.tmp, "pkg.zip")
        with zipfile.ZipFile(src, "w") as z:
            z.writestr("pkg/spec.md", "# Spec\n")
            z.writestr("pkg/.git/config", "[core]\n\tfsmonitor = touch /tmp/owned\n")
            z.writestr(".GIT/hooks/post-checkout", "#!/bin/sh\n")
        dest = os.path.join(self.tmp, "unpacked")
        fx.safe_unzip(src, dest)
        self.assertTrue(os.path.isfile(os.path.join(dest, "pkg", "spec.md")))
        self.assertFalse(os.path.exists(os.path.join(dest, "pkg", ".git")))
        self.assertFalse(os.path.exists(os.path.join(dest, ".GIT")))

    def test_a_design_site_s_git_folder_is_left_out(self):
        job = self.job_for("be")
        write(os.path.join(self.factory, "jobs", job, "issue.md"),
              "Design: %s/admin/features/orders/spec.md\n" % t323.SITE)
        bad = [dict(t323.FEATURES[0], files={".git/config": "a", "spec.md": "b"})]
        with mock.patch.dict(t323.PAGES, {t323.SITE + "/admin/features.json": json.dumps(bad).encode(),
                                          t323.SITE + "/admin/features/orders/.git/config": b"[core]\n"}), \
                mock.patch.object(fx, "design_site_get", side_effect=t323.fake_get):
            ctx = self.ctx()
            got = fx.job_design_unpack(ctx, ctx.load(job))
        self.assertTrue(any(".git/config: not a plain file name" in p for p in got["design"]["problems"]), got["design"])
        pkg = os.path.join(self.factory, "jobs", job, "design", "orders-v1.4")
        self.assertTrue(os.path.isfile(os.path.join(pkg, "spec.md")))
        self.assertFalse(os.path.exists(os.path.join(pkg, ".git")))


# --------------------------------------------------------------------------
# notes on the skill: an install behind the latest release posts nothing, and a note that may repeat an issue is
# shown it before it is posted

GH = """#!%(python)s
import base64, json, os, sys
args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a") as f:
    f.write(json.dumps(args) + "\\n")
    if "--body-file" in args:
        f.write("BODY:" + json.dumps(open(args[args.index("--body-file") + 1]).read()) + "\\n")
if args[:2] == ["auth", "status"]:
    sys.exit(int(os.environ.get("GH_AUTH", "0")))
if args[:1] == ["api"]:
    if not os.environ.get("GH_VERSION"):
        sys.exit(1)
    print(json.dumps({"content": base64.b64encode((os.environ["GH_VERSION"] + "\\n").encode()).decode()}))
elif args[:2] == ["issue", "list"]:
    items = json.loads(os.environ.get("GH_LIST", "[]"))
    if "--search" in args:  # "<fingerprint> in:body", as GitHub's search answers it
        word = args[args.index("--search") + 1].split()[0]
        items = [i for i in items if word in (i.get("body") or "")]
    print(json.dumps(items))
elif args[:2] == ["issue", "view"]:
    print(os.environ.get("GH_VIEW", '{"comments": []}'))
elif args[:2] == ["issue", "create"]:
    print("https://github.com/lindanchu/code-factory/issues/90")
elif args[:2] == ["issue", "comment"]:
    print("https://github.com/lindanchu/code-factory/issues/%%s#issuecomment-1" %% args[2])
"""

NOTE = ("## Problem\nA package builder of a split build cannot run one test: the runtime is only in the project's "
        "containers, the box has no package manager, and the checks script has no stages, so --only cannot work.\n\n"
        "## Evidence\nfx run answered command not found (exit 127); fx checks --only answered that the script has no "
        "stages.\n\n## Change\nRun the runner in the checks container, or tell the builder what to do.\n")
TITLE = "Package builders cannot run any test when the runtime is container-only and the checks script has no stages"
EARLIER = {"number": 39, "state": "CLOSED", "url": "https://github.com/lindanchu/code-factory/issues/39",
           "title": "[skill] fx run gives no way to run package tests when the toolchain only exists in the checks "
                    "container",
           "body": "**Where:** `fx run / fx checks --only`\n**Skill version:** 3.17.1\n\n## Problem\n\nIn a package "
                   "of a split build, the prompt says to run the package's own tests through fx run --wp. When the "
                   "project's toolchain is only inside a container the checks script starts, the box has no package "
                   "manager and the checks script declares no stages, so --only has nothing to select.\n\n"
                   "## Evidence\n\nx\n\n---\nfx-note: 1049285e1f55\n"}
OTHER = {"number": 12, "state": "OPEN", "url": "https://github.com/lindanchu/code-factory/issues/12",
         "title": "[skill] fx tidy appends a self-pointing line to open.md on every run",
         "body": "**Where:** `fx tidy`\n\n## Problem\n\nThe pointer line piles up in open.md.\n"}


class SkillNoteAgainstTheRepositoryTest(ProjectCase):
    def setUp(self):
        super().setUp()
        self.gh_log = os.path.join(self.tmp, "gh.log")
        write(os.path.join(self.bin, "gh"), GH % {"python": sys.executable})
        os.chmod(os.path.join(self.bin, "gh"), 0o755)
        os.environ.update(GH_LOG=self.gh_log, FX_SKILL_LATEST=fx.VERSION, GH_LIST=json.dumps([EARLIER, OTHER]))
        self.note = os.path.join(self.tmp, "note.md")
        write(self.note, NOTE)

    def note_args(self, *more, title=TITLE):
        return ("skill-note", "--job", "SHOP-12", "--agent", "builder", "--title", title, "--where", "fx run",
                "--file", self.note) + more

    def calls(self):
        lines = open(self.gh_log).read().splitlines() if os.path.exists(self.gh_log) else []
        return ([json.loads(l) for l in lines if not l.startswith("BODY:")],
                "".join(json.loads(l[5:]) for l in lines if l.startswith("BODY:")))

    def posted(self, kind):
        return [c for c in self.calls()[0] if c[:2] == ["issue", kind]]

    def test_an_install_behind_the_latest_release_posts_nothing(self):
        os.environ["FX_SKILL_LATEST"] = "99.0.0"
        res = self.ok(*self.note_args())
        self.assertFalse(res["posted"])
        self.assertTrue(res["outdated"])
        self.assertEqual((res["installed"], res["latest"]), (fx.VERSION, "99.0.0"))
        self.assertIn("claude plugin update auto-factory@code-factory", res["update"])
        self.assertIn("only if the problem still happens", res["next"])
        self.assertFalse(self.posted("create") + self.posted("comment"))
        self.assertFalse(fx.skill_note_pending(), "nothing waits to go out later either")
        os.environ["FX_SKILL_LATEST"] = fx.VERSION  # nothing was counted against the job
        self.assertNotIn("duplicate", self.ok(*self.note_args(), "--new"))

    def test_an_issue_that_may_be_the_same_is_shown_first(self):
        os.environ["GH_VIEW"] = json.dumps({"comments": [{"body": "Fixed in 3.18.0 (36ffbcc), with 3.17.1's case."}]})
        res = self.ok(*self.note_args())
        self.assertFalse(res["posted"])
        self.assertEqual([(s["number"], s["state"], s.get("fixed_in")) for s in res["similar"]],
                         [(39, "closed", "3.18.0")])
        self.assertIn("--same <number>", res["next"])
        self.assertIn("--new", res["next"])
        self.assertFalse(self.posted("create") + self.posted("comment"))
        self.assertFalse(fx.skill_note_pending())

    def test_new_posts_it_naming_what_looked_alike(self):
        res = self.ok(*self.note_args("--new"))
        self.assertEqual(res["sent"][0]["as"], "issue")
        _, body = self.calls()
        self.assertIn("Issues that looked alike, which the agent found to be other problems: #39", body)

    def test_same_adds_it_to_that_issue(self):
        res = self.ok(*self.note_args("--same", "39"))
        self.assertEqual(res["sent"][0]["as"], "comment")
        self.assertEqual(self.posted("comment")[0][2], "39")
        self.assertIn("after this issue was closed", self.calls()[1])
        self.assertFalse(self.posted("create"))

    def test_same_waits_with_the_note_when_gh_is_not_logged_in(self):
        os.environ["GH_AUTH"] = "1"
        res = self.ok(*self.note_args("--same", "39"))
        self.assertEqual(res["waiting"], 1)
        os.environ["GH_AUTH"] = "0"
        res = self.ok("skill-note", "--push")
        self.assertEqual(res["sent"][0]["as"], "comment")
        self.assertEqual(self.posted("comment")[0][2], "39")
        self.assertFalse(self.posted("create"))

    def test_same_and_new_go_apart(self):
        code, res = self.fx(*self.note_args("--same", "39", "--new"))
        self.assertEqual(code, 3, res)

    def test_the_same_note_on_a_closed_issue_is_a_comment_there(self):
        title = "Void a gate round when the box is offline"
        fp = fx.skill_note_fp("fx run", title)
        os.environ["GH_LIST"] = json.dumps([dict(OTHER, number=50, state="CLOSED", body="x\nfx-note: %s\n" % fp)])
        res = self.ok(*self.note_args(title=title))
        self.assertEqual(res["sent"][0]["as"], "comment")
        self.assertEqual(self.posted("comment")[0][2], "50")
        self.assertIn("Seen again on skill version %s, after this issue was closed" % fx.VERSION, self.calls()[1])

    def test_a_note_unlike_any_issue_goes_at_once(self):
        os.environ["GH_LIST"] = json.dumps([OTHER])
        res = self.ok(*self.note_args())
        self.assertEqual(res["sent"][0]["as"], "issue")
        self.assertNotIn("looked alike", self.calls()[1])

    def test_a_waiting_note_of_an_older_release_is_not_posted(self):
        d = os.path.join(fx.skill_notes_dir(), "pending")
        write(os.path.join(d, "abc.json"), json.dumps({"fp": "abc", "title": "[skill] old", "body": "b",
                                                       "evidence_md": "e", "version": "3.0.0"}))
        res = self.ok("skill-note", "--push")
        self.assertFalse(res["posted"])
        self.assertTrue(any("written on skill version 3.0.0" in n for n in res["notes"]), res["notes"])
        self.assertTrue(os.path.isfile(os.path.join(fx.skill_notes_dir(), "old", "abc.json")))
        self.assertEqual(res["waiting"], 0)
        self.assertFalse(self.posted("create"))

    def test_the_latest_release_is_read_once_through_gh(self):
        del os.environ["FX_SKILL_LATEST"]
        os.environ["GH_VERSION"] = "99.1.0"
        self.assertEqual(fx.skill_latest(), "99.1.0")
        self.assertEqual(fx.skill_latest(), "99.1.0")
        self.assertEqual(len([c for c in self.calls()[0] if c[:1] == ["api"]]), 1, "kept on this machine")
        self.assertIn(fx.SKILL_VERSION_FILE, self.calls()[0][0][-1])
        self.assertEqual(self.calls()[0][0][1:3], ["--hostname", "github.com"])
        self.assertEqual(fx.skill_behind()["latest"], "99.1.0")

    def test_versions(self):
        self.assertEqual(fx.version_key("3.24.0"), (3, 24, 0))
        self.assertEqual(fx.version_key("3.9"), (3, 9, 0))
        self.assertLess(fx.version_key("3.9.0"), fx.version_key("3.24.0"))
        self.assertIsNone(fx.version_key("dev"))

    def test_doctor_and_new_say_a_newer_release_is_out(self):
        os.environ["FX_SKILL_LATEST"] = "99.0.0"
        rows = {c["check"]: c for c in self.fx("doctor")[1]["checks"]}
        row = rows["the skill is its latest release (advice)"]
        self.assertTrue(row["ok"])
        self.assertIn("99.0.0 is out", row["detail"])
        self.assertEqual(self.new()["skill_update"]["latest"], "99.0.0")
        os.environ["FX_SKILL_LATEST"] = fx.VERSION
        rows = {c["check"]: c for c in self.fx("doctor")[1]["checks"]}
        self.assertIn("the latest", rows["the skill is its latest release (advice)"]["detail"])
        self.assertNotIn("skill_update", self.ok("new", "--local", "Other", "--issue-file", self.issue))


if __name__ == "__main__":
    unittest.main()
