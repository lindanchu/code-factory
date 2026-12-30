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
        p = mock.patch.object(fx, "machine_full", return_value=None)  # never this machine's real load
        self.full = p.start()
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


class RoomTest(WatchTest):
    def test_a_ticket_is_held_until_the_machine_has_room(self):
        self.full.return_value = "the system says memory is short"
        got = self.work("--yes")
        self.assertEqual((got["next"], got["open"], got["held"]["tickets"]), ("wait", [], ["SHOP-1", "SHOP-2"]))
        self.assertNotIn("command", got)
        self.assertTrue(got["watch"].endswith("schedule watch --room"))
        with mock.patch.object(fx.time, "sleep", lambda s: setattr(self.full, "return_value", None)):
            res = self.ok("schedule", "watch", "--room")
        self.assertEqual((res["changed"], res["room"], res["next"]), ([], True, "work"))
        self.open(self.work())
        self.full.return_value = "the system says memory is short"
        got = self.work()  # both places are taken: nothing is held, and the wait is for the tickets only
        self.assertNotIn("held", got)
        self.assertTrue(got["watch"].endswith("schedule watch"))
        self.forget_sessions()
        self.assertEqual(self.work()["held"]["tickets"], ["SHOP-1", "SHOP-2"], "a session opened again waits as well")

    # what the parent class tests is tested there
    test_it_ends_when_a_merge_request_moves_and_not_before = None
    test_it_ends_when_a_session_is_gone_or_the_person_stopped = None


class MachineFullTest(ProjectCase):
    """The machine is a file (FACTORY_FAKE_MACHINE), the line is fx's own."""

    def setUp(self):
        super().setUp()
        self.machine = os.path.join(self.tmp, "machine.json")
        p = mock.patch.dict(os.environ, {"FACTORY_FAKE_MACHINE": self.machine})
        p.start()
        self.addCleanup(p.stop)
        self.memory(0)

    def memory(self, pressure, left=16000):
        write(self.machine, json.dumps({"pressure": pressure, "host": {"total_mb": 16000, "other_mb": 16000 - left}}))

    def line(self, *steps, held=()):
        with fx.ledger_lock():
            st = fx.ledger_load()
            st["leases"] = {"l1": dict(fx.proc_me(), id="l1", kind="lane", exclusive=list(held), started=1)} if held else {}
            st["queue"] = [dict(fx.proc_me(), id="q%d" % i, seq=i, kind="gate", job="SHOP-9", enqueued=fx.time.time() - 300,
                                need={"docker_mb": 1000.0}, why="Docker's memory", **s) if "enqueued" not in s else
                           dict(fx.proc_me(), id="q%d" % i, seq=i, kind="gate", need={"docker_mb": 1000.0}, **s)
                           for i, s in enumerate(steps)]
            fx.ledger_save(st)

    def test_memory_and_the_line_of_every_factory(self):
        self.assertIsNone(fx.machine_full())
        mode = lambda how: mock.patch.object(fx, "ledger_settings", return_value=dict(fx.MACHINE_DEFAULTS, pressure=how))
        self.memory(1, left=5600)
        self.assertIsNone(fx.machine_full(), "the system says short, and a third is still there")
        with mode("strict"):
            self.assertIn("memory is short", fx.machine_full())
        self.memory(1, left=3000)
        self.assertIn("memory is short, 3000 of 16000 MB to be had", fx.machine_full())
        with mode("critical"):
            self.assertIsNone(fx.machine_full(), "this machine's own setting: only when it is critical")
        self.memory(2, left=5600)
        self.assertIn("memory is critical", fx.machine_full())
        self.memory(0)
        self.line({})
        self.assertIn("gate of SHOP-9 has waited 5 min for room on this machine: Docker's memory", fx.machine_full())
        self.line({"kept_until": fx.time.time() + 60})  # an agent's command that asks again in a moment
        self.assertIsNotNone(fx.machine_full())
        self.line({"enqueued": fx.time.time() - 10})
        self.assertIsNone(fx.machine_full(), "every step passes through the line")
        self.line({"exclusive": ["lane|qa"]}, held=["lane|qa"])
        self.assertIsNone(fx.machine_full(), "it waits for a name, not for the machine")


class NightTest(WorkCase):
    SAID = ("--base", "main", "--target", "be=develop", "--target", "fe=main")

    def setUp(self):
        super().setUp()
        self.jobs = {}  # key: stage
        p = mock.patch.object(fx, "schedule_job", lambda ctx, key: {"id": key, "stage": self.jobs[key]} if key in self.jobs
                              else None)
        p.start()
        self.addCleanup(p.stop)

    def night(self, *keys, said=SAID):
        return self.ok("schedule", "night", *keys, *said, "--yes")

    def saved_night(self):
        return self.saved("night.json")

    def test_the_branches_are_asked_before_the_night(self):
        got = self.ok("schedule", "night")
        self.assertEqual(([t["key"] for t in got["tickets"]], got["waits_for_a_merge"], got["suggest"], got["next"]), (
            ["SHOP-1", "SHOP-2", "SHOP-4"], ["SHOP-3"], ["SHOP-1", "SHOP-2"], "ask-night"))
        self.assertIn("a guess", got["suggest_from"])
        code, got = self.fx("schedule", "night", "SHOP-1", "--base", "be=main", "--yes")
        self.assertEqual((code, got["missing"]), (3, ["--base for fe", "--target for be", "--target for fe"]))
        self.assertNotEqual(self.fx("schedule", "night", "SHOP-1", "--base", "main", "--target", "nope", "--yes")[0], 0)
        self.assertNotEqual(self.fx("schedule", "night", "SHOP-3", *self.SAID, "--yes")[0], 0, "it waits for a merge")
        self.assertEqual(self.ok("schedule", "night", "SHOP-1", *self.SAID)["next"], "ask")
        self.assertFalse(os.path.exists(os.path.join(self.factory, "jobs", "_schedules", "night.json")))
        with mock.patch.object(fx, "zap_ask", return_value={"baseline": True, "why": "w", "yes": "", "no": ""}):
            self.assertIn("ask_zap", self.ok("schedule", "night"))
            self.assertEqual(self.fx("schedule", "night", "SHOP-1", *self.SAID, "--yes")[1]["missing"], ["--zap"])
        self.write_config(dict(self.config(), pr={"target": "main"}))  # said once for all
        self.night("SHOP-1", said=("--base", "main"))

    def test_every_ticket_opens_at_once_with_what_was_said(self):
        self.night("SHOP-1,SHOP-2", "SHOP-4")
        self.night("SHOP-4", said=("--base", "develop", "--target", "main"))  # this one is different
        res = self.work()  # the yes to the night is the yes to its tickets
        self.assertEqual((res["next"], res["open"]), ("open", ["SHOP-1", "SHOP-2", "SHOP-4"]))
        self.assertEqual(res["night"], {"asleep": False, "may_still_ask": ["SHOP-1", "SHOP-2", "SHOP-4"]})
        self.assertEqual(len(self.open(res)["sessions"]), 3, "more than side_by_side: only the building takes turns")
        prompts = [json.loads(x)["argv"][5] for x in slurp(self.log).splitlines()]
        self.assertIn("go into: --target be=develop --target fe=main", prompts[0])
        self.assertIn("--base develop", prompts[2])
        self.assertIn("In the night", prompts[0])
        ctx = self.ctx()
        job = {"issue_key": "SHOP-1", "repos": {n: {"base_branch": "main", "role": "change"} for n in ("be", "fe")}}
        with mock.patch.object(fx, "job_names", return_value=["be", "fe"]):
            self.assertEqual(fx.pr_targets(ctx, job, []), {"be": "develop", "fe": "main"})
            self.assertEqual(fx.pr_targets(ctx, job, ["be=main"])["be"], "main")
            self.assertEqual(fx.pr_targets(ctx, dict(job, issue_key="SHOP-9"), []), {"be": "main", "fe": "main"})

    def turn(self, key, *steps):
        """fx schedule turn: goes at once, or after the steps (each what changes during one wait)."""
        steps, waited = list(steps), []

        def sleep(sec):
            waited.append(sec)
            self.assertTrue(steps, "%s waits and nothing would let it go" % key)
            steps.pop(0)()
        with mock.patch.object(fx.time, "sleep", sleep), mock.patch.object(fx, "keep_awake"):
            self.assertEqual(self.ok("schedule", "turn", key)["next"], "go")
        self.assertEqual(steps, [])
        return len(waited)

    def test_building_takes_turns_and_a_question_gives_the_turn_away(self):
        self.night("SHOP-1", "SHOP-2", "SHOP-4")
        self.open(self.work())
        self.jobs = {k: "build" for k in ("SHOP-1", "SHOP-2", "SHOP-4")}
        self.assertEqual([self.turn("SHOP-1"), self.turn("SHOP-2"), self.turn("SHOP-1")], [0, 0, 0])
        self.assertEqual(self.turn("SHOP-9"), 0, "not a ticket of the night")
        park = lambda: self.ok("schedule", "park", "SHOP-1", "Who may delete? A or B, I recommend A")
        self.assertEqual(self.turn("SHOP-4", lambda: None, park), 2)
        self.assertEqual(sorted(self.saved_night()["turns"]), ["SHOP-2", "SHOP-4"])
        # answered: it asks for a turn again, and gets it when another one is handed off
        self.assertEqual(self.turn("SHOP-1", lambda: self.jobs.update({"SHOP-2": "handed-off"})), 1)
        self.assertEqual(self.saved_night()["parked"], {})
        self.assertNotEqual(self.fx("schedule", "park", "SHOP-1")[0], 0)

    def test_the_machine_holds_a_turn_back_but_never_the_only_one(self):
        self.night("SHOP-1", "SHOP-2")
        self.jobs = {"SHOP-1": "build", "SHOP-2": "build"}
        self.full.return_value = "memory is short"
        self.assertEqual(self.turn("SHOP-1"), 0)
        self.assertEqual(self.turn("SHOP-2", lambda: setattr(self.full, "return_value", None)), 1)

    def test_from_the_last_question_to_the_morning(self):
        self.night("SHOP-1", "SHOP-2")
        self.open(self.work())
        self.states = {"SHOP-1": "working", "SHOP-2": "working"}
        self.jobs = {"SHOP-1": "spec", "SHOP-2": "build"}
        self.work()
        with mock.patch.object(fx.time, "sleep", lambda s: self.jobs.update({"SHOP-1": "build"})), \
                mock.patch.object(fx, "keep_awake") as awake:
            res = self.ok("schedule", "watch")
        self.assertEqual((res["all_answered"], res["changed"], awake.called), (True, [], True))
        self.assertEqual(self.ok("schedule", "sleep")["may_still_ask"], [])
        self.ok("schedule", "park", "SHOP-1", "Which price?")
        self.states["SHOP-2"] = "closed"
        got = self.work()
        self.assertEqual((got["next"], got["night"]["asleep"], got["parked"][0]["question"]), ("wait", True, "Which price?"))
        got = self.ok("schedule", "morning")
        self.assertEqual((got["night_was"]["tickets"], got["parked"][0]["key"]), (["SHOP-1", "SHOP-2"], "SHOP-1"))
        self.assertNotIn("night", got)
        self.assertEqual(got["open"], ["SHOP-4"], "the day goes on with the next ticket")
        self.assertNotEqual(self.fx("schedule", "morning")[0], 0)
        self.assertNotEqual(self.fx("schedule", "sleep")[0], 0)


class ReviewOfTest(unittest.TestCase):
    def state(self, reviews, pr="u", sessions=(), host="gitlab", **more):
        job = {"id": "SHOP-1", **more, "repos": {n: {"pr_url": pr, "pushed_head": "new-" + n} for n in ("be", "fe")}}
        ctx = mock.Mock()
        ctx.load_exact.return_value = job
        hosts = host if isinstance(host, dict) else {"be": host, "fe": host}
        rows = [dict({"id": "r%d" % i, "issue_key": "SHOP-1", "updated_at": "2026-03-0%d" % (i + 1)}, **r)
                for i, r in enumerate(reviews)]
        with mock.patch.object(fx, "job_pr_names", return_value=["be", "fe"]), \
                mock.patch.object(fx, "remote_provider", lambda ctx, job, n: (hosts[n], "u")), \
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
        # opened by hand (pr.create off): fx learns of it from the review that read it
        self.assertEqual(self.state([be], pr=None), "open-first")
        self.assertEqual(self.state([be, fe], pr=None), "done")
        self.assertEqual(self.state([be, dict(fe, head="old")], pr=None), "needed")

    def test_what_no_review_can_read_is_not_waited_for(self):
        self.assertEqual(self.state([], host="github"), "none")
        self.assertEqual(self.state([], incomplete=True), "none")
        be = {"repo": "be", "stage": "done", "head": "new-be", "outcome": "closed"}
        self.assertEqual(self.state([be], host={"be": "gitlab", "fe": "github"}), "done")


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
