"""Tests for the SEO review (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

seo.web: yes adds the reviewer that runs the claude-seo plugin, only for a website's screens and only where the plugin
is installed; a machine without it says the review was skipped.
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from test_project_gate import GateCase
from test_security import fx, prompt_text, write


class SeoCase(GateCase):
    def setUp(self):
        super().setUp()
        self.home = tempfile.mkdtemp(prefix="fx-seo-")
        self.addCleanup(shutil.rmtree, self.home, True)
        p = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.home})
        p.start()
        self.addCleanup(p.stop)

    def install(self):
        root = os.path.join(self.home, "plugins", "cache", "seo")
        os.makedirs(root, exist_ok=True)
        write(os.path.join(self.home, "plugins", "installed_plugins.json"), json.dumps(
            {"version": 2, "plugins": {fx.SEO_PLUGIN: [{"scope": "user", "installPath": root}]}}))
        return root

    def settings(self, **seo):
        """The fe repository's seo block and an app.up, in factory.json."""
        path = os.path.join(self.factory, "factory.json")
        with open(path) as f:
            cfg = json.load(f)
        for r in cfg["repos"]:
            if r["name"] == "fe":
                r["seo"] = seo
                r["ui_paths"] = ["src/**"]
                r.setdefault("app", {})["up"] = "true"
        write(path, json.dumps(cfg))

    def routed(self, surfaces=("ui",), repo="fe"):
        job_id = self.job_for(repo)
        ctx = self.ctx()
        job = ctx.load(job_id)
        job["surfaces"] = list(surfaces)
        fx.route(ctx, job)
        return ctx, job


class SeoRouteTest(SeoCase):
    def test_a_website_with_seo_gets_the_reviewer(self):
        self.install()
        self.settings(web="yes")
        ctx, job = self.routed()
        self.assertIn("seo", job["reviewers"])
        self.assertIn("seo", job["models"])
        self.assertFalse(fx.seo_moved(ctx, job))

    def test_not_without_a_yes_a_screen_or_the_plugin(self):
        self.settings(web="yes")
        ctx, job = self.routed()
        self.assertNotIn("seo", job["reviewers"], "the plugin is not installed")
        job["skipped_checks"] = []
        fx.seo_skip_note(ctx, job)
        self.assertIn("claude-seo plugin is not installed", job["skipped_checks"][0])
        self.install()
        self.assertTrue(fx.seo_moved(ctx, job), "installed since: the next gate chooses again")
        self.assertNotIn("seo", self.routed(surfaces=("api",))[1]["reviewers"])
        for answer in ("no", ""):
            self.settings(web=answer)
            ctx, job = self.routed()
            self.assertNotIn("seo", job["reviewers"])
            job["skipped_checks"] = []
            fx.seo_skip_note(ctx, job)
            self.assertEqual(job["skipped_checks"], [])

    def test_a_broken_plugin_list_is_no_plugin(self):
        for text in ("{", "[]", '{"plugins": {"%s": [{"installPath": "/not/there"}]}}' % fx.SEO_PLUGIN):
            write(os.path.join(self.home, "plugins", "installed_plugins.json"), text)
            self.assertIsNone(fx.seo_plugin())

    def test_its_prompt_names_the_plugin_and_the_pages(self):
        root = self.install()
        self.settings(web="yes", pages="the shop, not /admin")
        ctx, job = self.routed()
        ctx.save(job)
        ctx.move(job, "review", force=True)
        text = prompt_text(self.ok("ctx", job["id"], "--agent", "seo"))
        for words in (root, "claude-seo:seo-page", "CLAUDE_SEO_LOCAL_TARGETS", "the shop, not /admin", "review-seo.md"):
            self.assertIn(words, text)

    def test_the_light_lane_can_leave_it_out_and_the_diff_puts_it_back(self):
        self.install()
        self.settings(web="yes")
        _, job = self.routed()
        job["lane"] = {"name": "light", "skip": ["reviewers"], "forced": {}}
        fx.lane_reviewers(job)
        self.assertNotIn("seo", job["reviewers"])
        job["lane"]["forced"] = {"seo": "a screen"}
        fx.lane_reviewers(job)
        self.assertEqual(job["reviewers"], ["seo"])


class SeoInstallTest(SeoCase):
    def cli(self, works=True):
        """A claude command that writes what it was asked, and (works) installs a plugin whose set-up makes it ready."""
        root, log = os.path.join(self.home, "plugins", "cache", "seo"), os.path.join(self.home, "log")
        launcher = os.path.join(self.home, "launcher")
        write(launcher, "#!/bin/sh\necho \"seo $*\" >> '%s'\nd=$(dirname \"$0\")\n[ \"$1\" = setup ] && touch \"$d/ready\"\n"
                        "if [ -e \"$d/ready\" ]; then echo '{\"ready\": true, \"plugin_version\": \"3.0.0\"}'; else "
                        "echo '{\"ready\": false, \"reasons\": [\"no runtime\"]}'; exit 3; fi\n" % log)
        path = os.path.join(self.home, "claude")
        listing = json.dumps({"plugins": {fx.SEO_PLUGIN: [{"installPath": root}]}})
        write(path, "#!/bin/sh\necho \"claude $*\" >> '%s'\n" % log + ("" if not works else (
            "[ \"$2\" = install ] || exit 0\nmkdir -p '%s/scripts'\ncp '%s' '%s/scripts/claude-seo'\n"
            "chmod +x '%s/scripts/claude-seo'\necho '%s' > '%s/plugins/installed_plugins.json'\n" % (
                root, launcher, root, root, listing, self.home))) + ("" if works else "echo no network; exit 1\n"))
        os.chmod(path, 0o755)
        self.log = log
        return mock.patch.dict(os.environ, {"CLAUDE_CODE_EXECPATH": path})

    def asked(self):
        with open(self.log) as f:
            return f.read()

    def test_fx_installs_and_sets_it_up(self):
        with self.cli():
            ok, what = fx.install_one("claude-seo")
            self.assertTrue(ok, what)
            self.assertIn("/reload-plugins", what)
            self.assertEqual(fx.seo_state(), (True, "", "3.0.0"))
            self.assertIn("claude plugin marketplace add AgriciDaniel/claude-seo\nclaude plugin install %s\n" % fx.SEO_PLUGIN,
                          self.asked())
            before = self.asked().count("claude plugin")
            self.assertTrue(fx.install_one("claude-seo")[0])
            self.assertEqual(self.asked().count("claude plugin"), before, "installed already: not installed again")

    def test_a_failed_install_says_why(self):
        with self.cli(works=False):
            ok, what = fx.install_one("claude-seo")
        self.assertFalse(ok)
        self.assertIn("no network", what)
        self.assertTrue(any("/plugin install" in c for c in fx.admin_commands("claude-seo")))

    def test_only_a_factory_with_seo_is_offered_it(self):
        names = lambda: [t["name"] for t in fx.machine_status(self.ctx())["tools"]]
        self.settings(web="no")
        self.assertNotIn("claude-seo", names())
        self.settings(web="yes")
        self.assertIn("claude-seo", names())


class SeoDocsTest(unittest.TestCase):
    def test_the_agent_calls_the_skill(self):
        root = os.path.dirname(os.path.dirname(fx.SKILL_DIR))
        with open(os.path.join(root, "agents", "factory-reviewer-seo.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("tools: Read, Grep, Glob, Bash, Write, Skill\n", text)
        self.assertIn("claude-seo:seo-page", text)
        with open(os.path.join(fx.SKILL_DIR, "init.md"), encoding="utf-8") as f:
            self.assertIn("**Does the website do SEO?**", f.read())


if __name__ == "__main__":
    unittest.main()
