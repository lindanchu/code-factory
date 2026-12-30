"""Tests for working through the schedule by itself: fx schedule work, watch, stop (standard library only). Run from the
repository root:  python3 -I -m unittest discover -s tests

A stub stands for the claude program: no session is ever started here.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from test_issues_90_93 import CLAUDE
from test_project_repos import ProjectCase
from test_schedule import MONDAY, ScheduleCase, do
from test_security import ROOT, fx, load_json, sh, slurp, write


class WorkCase(ScheduleCase):
    def setUp(self):
        super().setUp()
        claude, self.log = os.path.join(self.bin, "claude"), os.path.join(self.tmp, "claude.log")
        write(claude, CLAUDE)
        os.chmod(claude, 0o755)
        p = mock.patch.dict(os.environ, {"CLAUDE_CODE_EXECPATH": claude, "STUB_LOG": self.log,
                                         "CLAUDE_CODE_SESSION_ID": "me", "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cc")})
        p.start()
        self.addCleanup(p.stop)
        self.ok("session", "allow-background", "--yes")
        self.write_config(dict(self.config(), sessions={"side_by_side": 2}))
        self.plan()
        self.states = {}  # what the tickets' jobs say
        p = mock.patch.object(fx, "schedule_state", lambda ctx, key, marks: ("done", None, []) if key in marks else (
            self.states.get(key, "todo"), key if key in self.states else None, []))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(fx, "schedule_review_of", lambda ctx, key, jid: {"review": "needed"})
        p.start()
        self.addCleanup(p.stop)

    def plan(self):
        keys = ["SHOP-1", "SHOP-2", "SHOP-3", "SHOP-4"]
        code, got = self.propose(self.ok("schedule", "new", "3d", "--from", MONDAY), [
            do("SHOP-1", 1), do("SHOP-2", 1), do("SHOP-3", 2, ["SHOP-1"]), do("SHOP-4", 3)], found=keys)
        self.assertEqual(code, 0, got)

    def saved(self, name="current.json"):
        return load_json(os.path.join(self.factory, "jobs", "_schedules", name))

    def work(self, *more):
        return self.ok("schedule", "work", *more)

    def open(self, res):
        """Run the command fx gave, as the coordinator does."""
        self.assertIn(" session open ", res["command"])
        return self.ok(*res["command"].split(" session ", 1)[1].join(["session ", ""]).split())

    def forget_sessions(self):
        """Every session opened is gone, some time after it was opened."""
        os.remove(self.log)
        path = os.path.join(self.factory, "jobs", fx.SESSIONS_DIR, fx.BACKGROUND_FILE)
        write(path, json.dumps([dict(r, at=r["at"] - 600) for r in load_json(path)]))


class WorkTest(WorkCase):
    def test_nothing_starts_before_the_yes_and_a_new_schedule_needs_a_new_one(self):
        got = self.work()
        self.assertEqual((got["next"], got["first"]), ("ask", ["SHOP-1", "SHOP-2"]))
        self.assertNotIn("command", got)
        self.assertNotIn("agreed", self.saved())
        self.assertTrue(got["then"].endswith("schedule work --yes"))
        self.assertEqual(self.work("--yes")["next"], "open")
        self.assertEqual(self.work()["next"], "open", "the yes is kept")
        self.plan()
        self.assertEqual(self.work()["next"], "ask")

    def test_from_the_first_ticket_to_the_last_merge(self):
        res = self.work("--yes")
        self.assertEqual(res["open"], ["SHOP-1", "SHOP-2"])
        self.assertEqual([r["ref"] for r in self.open(res)["sessions"]], ["SHOP-1", "SHOP-2"])
        got = self.work()  # opened, but their jobs are not there yet: not opened a second time
        self.assertEqual((got["next"], got["open"], [t["key"] for t in got["working"]]), ("wait", [], ["SHOP-1", "SHOP-2"]))
        self.assertTrue(got["watch"].endswith("schedule watch"))
        self.states = {"SHOP-1": "review", "SHOP-2": "working"}
        got = self.work()  # a merge request that waits for its merge keeps its place
        self.assertEqual((got["next"], got["open"]), ("wait", []))
        self.assertEqual(got["not_merged_yet"], [{"key": "SHOP-1", "job": "SHOP-1", "review": "needed"}])
        self.assertEqual(got["later"], [{"key": "SHOP-3", "waits_for": ["SHOP-1"]}, {"key": "SHOP-4"}])
        self.states["SHOP-1"] = "merged"
        got = self.work()
        self.assertEqual((got["next"], [m["key"] for m in got["merged"]]), ("follow-up", ["SHOP-1"]))
        self.assertTrue(got["merged"][0]["command"].endswith(" merged SHOP-1"))
        fx.schedule_followed_up(self.ctx(), {"issue_key": "SHOP-1"})
        fx.schedule_followed_up(self.ctx(), {"issue_key": "SHOP-77"})  # not of this schedule
        self.assertEqual(list(self.saved()["followed_up"]), ["SHOP-1"])
        got = self.work()
        self.assertEqual((got["next"], got["open"]), ("open", ["SHOP-3"]))
        self.states = {"SHOP-1": "merged", "SHOP-2": "closed", "SHOP-3": "merged", "SHOP-4": "merged"}
        for key in ("SHOP-3", "SHOP-4"):
            fx.schedule_followed_up(self.ctx(), {"issue_key": key})
        got = self.work()
        self.assertEqual((got["next"], [t["key"] for t in got["needs_a_decision"]]), ("decide", ["SHOP-2"]))
        self.ok("schedule", "done", "SHOP-2")
        self.assertEqual(self.work()["next"], "finished")

    def test_a_session_that_is_gone_is_named_with_the_command_that_goes_on(self):
        self.open(self.work("--yes"))
        self.states = {"SHOP-1": "working"}
        self.forget_sessions()
        got = self.work()
        self.assertEqual([t["key"] for t in got["stopped"]], ["SHOP-1", "SHOP-2"])
        self.assertTrue(got["stopped"][0]["command"].endswith("session open SHOP-1 --background --yes"))
        self.assertEqual((got["next"], got["open"]), ("wait", []), "it keeps its place")
        with mock.patch.object(fx, "claude_sessions", return_value=[]):  # the list could not be read
            self.assertEqual(self.work()["stopped"], [])

    def test_stop_starts_no_other_ticket(self):
        self.work("--yes")
        self.assertTrue(self.ok("schedule", "stop")["stopped"])
        self.assertEqual(self.work()["next"], "ask")
        self.assertFalse(self.ok("schedule", "stop")["stopped"])

    def test_fx_merged_tells_the_schedule_only_when_everything_is_merged(self):
        ctx, job = self.ctx(), {"id": "SHOP-1", "issue_key": "SHOP-1", "repos": {"be": {}, "fe": {}}}
        for fe, told in (("open", 0), ("merged", 1)):
            with mock.patch.object(ctx, "load", return_value=job), mock.patch.object(fx, "job_names", return_value=["be", "fe"]), \
                    mock.patch.object(fx, "repo_merged", lambda c, j, n: fe if n == "fe" else "merged"), \
                    mock.patch.object(fx, "staged_logic", return_value=(None, [])), \
                    mock.patch.object(fx, "schedule_followed_up") as tell, mock.patch.object(fx, "out"):
                fx.cmd_merged(ctx, mock.Mock(job="SHOP-1"))
            self.assertEqual(tell.call_count, told)


class WatchTest(WorkCase):
    def watch(self, *steps):
        """Run the watch; each step is what the jobs say after one more wait."""
        steps = list(steps)

        def sleep(sec):
            self.assertEqual(sec, fx.SCHEDULE_WATCH_SEC)
            self.states.update(steps.pop(0))
        with mock.patch.object(fx.time, "sleep", sleep):
            res = self.ok("schedule", "watch")
        self.assertEqual(steps, [], "it ended too early")
        return [(c["key"], c["was"], c["now"]) for c in res["changed"]], res

    def test_it_ends_when_a_merge_request_moves_and_not_before(self):
        self.open(self.work("--yes"))
        self.work()
        changed, res = self.watch({"SHOP-1": "working"}, {}, {"SHOP-1": "review"})
        self.assertEqual((changed, res["next"]), ([("SHOP-1", "working", "review")], "work"))
        self.work()
        # sent back to its builder, then handed off again: that merge request is news too
        self.assertEqual(self.watch({"SHOP-1": "working"}, {"SHOP-1": "review"})[0], [("SHOP-1", "working", "review")])
        self.work()
        self.assertEqual(self.watch({"SHOP-1": "merged"})[0], [("SHOP-1", "review", "merged")])

    def test_it_ends_when_a_session_is_gone_or_the_person_stopped(self):
        self.open(self.work("--yes"))
        self.work()
        self.forget_sessions()
        self.assertEqual(self.watch()[0], [("SHOP-1", "working", "stopped"), ("SHOP-2", "working", "stopped")])
        self.work()
        self.ok("schedule", "stop")
        self.assertEqual(self.watch()[1]["next"], "stopped")


class ReviewOfTest(unittest.TestCase):
    def state(self, reviews, pr="u", sessions=()):
        job = {"id": "SHOP-1", "repos": {n: {"pr_url": pr, "pushed_head": "new-" + n} for n in ("be", "fe")}}
        ctx = mock.Mock()
        ctx.load_exact.return_value = job
        rows = [dict({"id": "r%d" % i, "issue_key": "SHOP-1", "updated_at": "2026-03-0%d" % (i + 1)}, **r)
                for i, r in enumerate(reviews)]
        with mock.patch.object(fx, "job_pr_names", return_value=["be", "fe"]), \
                mock.patch.object(fx, "review_jobs", return_value=rows), \
                mock.patch.object(fx, "claude_sessions", return_value=[]), \
                mock.patch.object(fx, "background_rows", return_value=list(sessions)), \
                mock.patch.object(fx, "background_state", return_value="open"):
            return fx.schedule_review_of(ctx, "SHOP-1", "SHOP-1")["review"]

    def test_only_a_review_of_the_commit_that_is_there_now_counts(self):
        be, fe = ({"repo": n, "stage": "done", "head": "new-" + n, "outcome": "closed"} for n in ("be", "fe"))
        self.assertEqual(self.state([], pr=None), "open-first")
        self.assertEqual(self.state([]), "needed")
        self.assertEqual(self.state([], sessions=[{"review": True, "ref": "SHOP-1"}]), "running")
        self.assertEqual(self.state([be]), "needed", "the other repository's is not reviewed")
        self.assertEqual(self.state([be, fe]), "done")
        self.assertEqual(self.state([be, dict(fe, head="old")]), "needed")
        self.assertEqual(self.state([dict(fe, head="old"), be, fe]), "done", "the latest one of a repository")
        self.assertEqual(self.state([be, dict(fe, stage="review")]), "running")
        self.assertEqual(self.state([dict(be, issue_key="SHOP-10"), fe]), "needed")


class RefetchTest(ProjectCase):
    def test_a_merge_made_meanwhile_is_seen_without_gh(self):
        ctx = self.ctx()
        copy = ctx.git("be")
        seed = os.path.join(self.tmp, "seed-be")
        write(os.path.join(seed, "new.txt"), "new\n")
        sh(["git", "add", "-A"], seed)
        sh(["git", "commit", "-q", "-m", "merged"], seed)
        sh(["git", "push", "-q", self.origin["be"], "main"], seed)
        tip = lambda where: fx.git(["rev-parse", "refs/heads/main"], where).stdout.strip()
        self.assertNotEqual(tip(copy), tip(seed))
        fx.schedule_refetch(ctx)
        self.assertEqual(tip(copy), tip(seed))


class InstallTest(unittest.TestCase):
    def test_install_sh_installs_the_three_commands_under_their_names(self):
        home = tempfile.mkdtemp(prefix="fx-inst-")
        self.addCleanup(shutil.rmtree, home, True)
        env = {"HOME": home, "PATH": os.environ["PATH"], "CLAUDE_CONFIG_DIR": os.path.join(home, "cc")}
        for _ in range(2):  # a second run is an update
            p = subprocess.run(["bash", os.path.join(ROOT, "install.sh")], env=env, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
        for name in ("code", "review", "schedule"):
            text = slurp(os.path.join(home, "cc", "skills", "auto-factory-" + name, "SKILL.md"))
            self.assertTrue(re.match(r"---\nname: auto-factory-%s\n" % name, text))
        self.assertTrue(os.path.isfile(os.path.join(home, "cc", "skills", "auto-factory-code", "plan.md")))


if __name__ == "__main__":
    unittest.main()
