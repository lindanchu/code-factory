"""Tests for fx schedule (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

The person gives a time; fx finds their open tickets, an agent proposes a day for each, and fx checks the proposal
before it is shown. It never writes to Jira.
"""

import datetime
import json
import os
import unittest
from unittest import mock

from test_project_repos import ProjectCase
from test_security import fx, load_json, slurp, write

MONDAY = "2026-03-02"


def issue(key, links=(), **fields):
    f = {"summary": "Summary of %s" % key, "status": {"name": "To Do"}, "priority": {"name": "High"},
         "issuetype": {"name": "Story"}, "description": "Text of %s" % key, "issuelinks": list(links)}
    f.update(fields)
    return {"key": key, "fields": f}


def blocked_by(key, done=False):
    return {"type": {"inward": "is blocked by", "outward": "blocks"}, "inwardIssue": {
        "key": key, "fields": {"status": {"statusCategory": {"key": "done" if done else "new"}}}}}


def do(key, day, after=()):
    return {"key": key, "group": "do", "day": day, "after": list(after), "why": "because"}


class SpanTest(unittest.TestCase):
    def test_days_and_weeks(self):
        for text, n in (("3d", 3), ("5 days", 5), ("1w", 5), ("2 weeks", 10), ("3 ngày", 3), ("1 tuần", 5), ("week", 5),
                        ("1 tua\u0302\u0300n", 5)):
            self.assertEqual(fx.schedule_span(text, 5), n, text)
        self.assertEqual(fx.schedule_span("1w", 6), 6)
        for text in ("", "0d", "soon", "9w", "3d4", "-3d"):
            with self.assertRaises(fx.FxError, msg=text):
                fx.schedule_span(text, 5)

    def test_weekends_are_left_out(self):
        friday = datetime.date(2026, 3, 6)
        self.assertEqual([d.isoformat() for d in fx.schedule_dates(3, [1, 2, 3, 4, 5], friday)],
                         ["2026-03-06", "2026-03-09", "2026-03-10"])
        self.assertEqual(fx.schedule_dates(1, [1, 2, 3, 4, 5], datetime.date(2026, 3, 7))[0].isoformat(), "2026-03-09")

    def test_only_open_blockers_count(self):
        other_way = {"type": {"inward": "is blocked by", "outward": "blocks"}, "outwardIssue": {"key": "SHOP-8"}}
        f = issue("SHOP-1", [blocked_by("SHOP-2"), blocked_by("SHOP-3", done=True), other_way])["fields"]
        self.assertEqual(fx.issue_blockers(f), ["SHOP-2"])


class ScheduleCase(ProjectCase):
    top = {"jira": {"base_url": "https://team.example.test", "projects": ["SHOP"]}}

    def folder(self, res):
        return os.path.join(self.factory, "jobs", "_schedules", res["schedule"])

    def propose(self, res, tickets, **more):
        write(os.path.join(self.folder(res), "schedule.json"), json.dumps(dict({"tickets": tickets}, **more)))
        return self.fx("schedule", "check", res["schedule"])


class TokenTest(ScheduleCase):
    """With a Jira token fx searches and reads by itself."""

    def setUp(self):
        super().setUp()
        self.issues = [issue("SHOP-1", [blocked_by("SHOP-2")]), issue("SHOP-2", duedate="2026-03-02"), issue("SHOP-3")]
        self.calls = []

        def req(jira, method, path, body=None, **kw):
            self.calls.append((method, path, body))
            if path == "/rest/api/3/search/jql":
                at = int(body.get("nextPageToken") or 0)
                page = {"issues": [{"key": i["key"]} for i in self.issues[at:at + 2]]}
                if at + 2 < len(self.issues):
                    page["nextPageToken"] = str(at + 2)
                return page
            return next(i for i in self.issues if "/issue/%s?" % i["key"] in path)
        for p in (mock.patch.object(fx.Jira, "req", req),
                  mock.patch.dict(os.environ, {"JIRA_EMAIL": "me@example.test", "JIRA_API_TOKEN": "t"})):
            p.start()
            self.addCleanup(p.stop)

    def new(self, *more):
        return self.ok("schedule", "new", "3d", "--from", MONDAY, *more)

    def test_it_reads_every_page_of_my_open_tickets_and_only_reads(self):
        res = self.new()
        self.assertEqual((res["tickets"], res["next"], res["days"], res["to"]), (3, "agent", 3, "2026-03-04"))
        jql = self.calls[0][2]["jql"]
        self.assertIn("assignee = currentUser() AND statusCategory != Done", jql)
        self.assertIn('project in ("SHOP")', jql)
        self.assertTrue(all(m == "GET" or p == "/rest/api/3/search/jql" for m, p, _ in self.calls), self.calls)
        facts = load_json(os.path.join(self.folder(res), "facts.json"))
        self.assertEqual({t["key"]: t["blocked_by"] for t in facts["tickets"]},
                         {"SHOP-1": ["SHOP-2"], "SHOP-2": [], "SHOP-3": []})
        self.assertIn("Text of SHOP-3", slurp(facts["tickets"][2]["file"]))
        self.assertIn("do not call Jira", slurp(res["prompt_file"]))
        self.assertIn("a guess", res["per_day_from"])
        self.assertEqual(self.ctx().list_ids(), [], "a schedule is not a job")

    def test_nothing_open(self):
        self.issues = []
        self.assertEqual(self.new()["next"], "none")

    def test_a_good_proposal_is_shown_by_day_with_commands(self):
        res = self.new()
        code, got = self.propose(res, [do("SHOP-2", 1), do("SHOP-1", 2, ["SHOP-2"]), {
            "key": "SHOP-3", "group": "ask", "why": "unclear", "questions": ["Who may delete?"]}])
        self.assertEqual(code, 0, got)
        self.assertEqual([d["commands"] for d in got["days"]], [
            ["/auto-factory:code SHOP-2"], ["/auto-factory:code SHOP-1"], []])
        self.assertEqual(got["days"][0]["tickets"][0]["summary"], "Summary of SHOP-2")
        self.assertEqual(got["ask"][0]["questions"], ["Who may delete?"])
        self.assertEqual(got["late"], [])
        self.assertIn("Who may delete?", slurp(got["file"]))

    def test_what_does_not_hold_goes_back_to_the_agent(self):
        res = self.new()
        for tickets, says in (
                ([do("SHOP-2", 1), do("SHOP-1", 2, ["SHOP-2"])], "in no group: SHOP-3"),
                ([do("SHOP-2", 1), do("SHOP-1", 1, ["SHOP-2"]), do("SHOP-3", 2)], "must be later than day 1"),
                ([do("SHOP-2", 1), do("SHOP-1", 2), do("SHOP-3", 2)], "SHOP-2 blocks it"),
                ([do("SHOP-2", 4), do("SHOP-1", 2, ["SHOP-2"]), do("SHOP-3", 2)], "from 1 to 3"),
                ([{"key": "SHOP-2", "group": "wait", "why": "x"}, do("SHOP-1", 2, ["SHOP-2"]), do("SHOP-3", 2)],
                 "has no day here"),
                ([do("SHOP-2", 1), do("SHOP-1", 2, ["SHOP-2"]), do("SHOP-3", 2), do("SHOP-9", 3)], "not among"),
                ([do("SHOP-2", 1), do("SHOP-2", 1), do("SHOP-1", 2, ["SHOP-2"]), do("SHOP-3", 2)], "twice"),
                ([do("SHOP-2", 1), do("SHOP-1", 2, ["SHOP-2"]), {"key": "SHOP-3", "group": "ask", "why": "x"}],
                 "needs its `questions`")):
            code, got = self.propose(res, tickets)
            self.assertEqual((code, got.get("retry_agent")), (6, "schedule"), got)
            self.assertIn(says, " | ".join(got["problems"]))

    def test_too_many_on_a_day_and_a_due_date_that_is_missed(self):
        res = self.new("--per-day", "1")
        code, got = self.propose(res, [do("SHOP-2", 1), do("SHOP-3", 1), do("SHOP-1", 2, ["SHOP-2"])])
        self.assertIn("at most 1 fit", got["error"])
        code, got = self.propose(res, [do("SHOP-3", 1), do("SHOP-2", 2), do("SHOP-1", 3, ["SHOP-2"])])
        self.assertEqual(code, 0, got)
        self.assertEqual(got["late"], [{"key": "SHOP-2", "due": "2026-03-02", "planned": "2026-03-03"}])

    def test_a_missing_file_is_the_agents_to_write(self):
        code, got = self.fx("schedule", "check", self.new()["schedule"])
        self.assertEqual((code, got["retry_agent"]), (6, "schedule"))
        self.assertNotEqual(self.fx("schedule", "check", "../../x")[0], 0)


class OneProjectTest(ScheduleCase):
    top = {"jira": {"base_url": "https://team.example.test"}}

    def test_an_unknown_project_is_asked_never_all_of_them(self):
        code, got = self.fx("schedule", "new", "3d")
        self.assertEqual((code, got["next"]), (3, "ask-project"))
        res = self.ok("schedule", "new", "3d", "--projects", "shop")
        self.assertIn('project in ("SHOP") AND assignee = currentUser()', slurp(res["prompt_file"]))
        code, got = self.propose(res, [do("OTHER-1", 1)], found=["OTHER-1"])
        self.assertIn("not of this factory's project (SHOP): OTHER-1", got["error"])


class NoTokenTest(ScheduleCase):
    def test_the_agent_searches_and_says_what_it_found(self):
        res = self.ok("schedule", "new", "1", "tuần", "--from", MONDAY)
        self.assertEqual((res["days"], res["tickets"]), (5, None))
        prompt = slurp(res["prompt_file"])
        self.assertIn("site team.example.test, JQL: project in (\"SHOP\") AND assignee = currentUser()", prompt)
        code, got = self.propose(res, [do("SHOP-1", 1)])
        self.assertIn("`found` must list", got["error"])
        code, got = self.propose(res, [do("SHOP-1", 1)], found=["SHOP-1", "SHOP-2"])
        self.assertIn("in no group: SHOP-2", got["error"])
        code, got = self.propose(res, [do("SHOP-1", 1)], found=["SHOP-1"])
        self.assertEqual(code, 0, got)

    def test_tickets_a_day_come_from_the_finished_jobs(self):
        hist = {"finished": 6, "days_with_a_finish": 2, "median_finished_per_day": 3}
        self.assertEqual(fx.schedule_per_day(self.ctx(), None, hist)[0], 3)
        self.assertEqual(fx.schedule_per_day(self.ctx(), 1, hist)[0], 1)
        self.assertEqual(fx.schedule_per_day(self.ctx(), None, dict(hist, finished=2))[0], fx.SCHEDULE_PER_DAY)


class WorkThroughTest(ScheduleCase):
    """The schedule is saved, and gone through a few tickets at a time."""

    def setUp(self):
        super().setUp()
        res = self.ok("schedule", "new", "3d", "--from", MONDAY)
        code, got = self.propose(res, [do("SHOP-1", 1), do("SHOP-2", 1), do("SHOP-3", 2, ["SHOP-1"]), do("SHOP-4", 3)],
                                 found=["SHOP-1", "SHOP-2", "SHOP-3", "SHOP-4"])
        self.assertEqual(code, 0, got)
        self.states = {}
        real = fx.schedule_state
        p = mock.patch.object(fx, "schedule_state", lambda ctx, key, marks: (self.states[key], key, []) if key in self.states
                              and key not in marks else real(ctx, key, marks))
        p.start()
        self.addCleanup(p.stop)

    def test_next_goes_on_only_past_what_is_merged(self):
        got = self.ok("schedule", "next")
        self.assertEqual((got["next"], got["run"], got["command"]), (
            "run", ["SHOP-1", "SHOP-2"], "/auto-factory:code SHOP-1,SHOP-2"))
        self.states = {"SHOP-1": "review", "SHOP-2": "working"}
        self.assertEqual(self.ok("schedule", "next")["run"], ["SHOP-4"], "SHOP-3 waits for SHOP-1's merge")
        self.states["SHOP-4"] = "working"
        got = self.ok("schedule", "next")
        self.assertEqual((got["next"], got["run"]), ("waiting", []))
        self.assertIn({"key": "SHOP-3", "state": "todo", "waits_for": ["SHOP-1"]}, got["waiting"])
        self.states["SHOP-1"] = "merged"
        self.assertEqual(self.ok("schedule", "next")["run"], ["SHOP-3"])

    def test_show_done_and_finished(self):
        got = self.ok("schedule", "done", "shop-1,SHOP-2")
        self.assertEqual(got["finished"], 2)
        self.assertIn("2 of 4 tickets finished", slurp(got["file"]))
        self.assertIn("| 1 | 2026-03-02 | SHOP-1 |", slurp(got["file"]))
        self.assertEqual(self.ok("schedule", "show")["days"][1]["tickets"][0]["state"], "todo")
        self.assertNotEqual(self.fx("schedule", "done", "SHOP-9")[0], 0)
        self.ok("schedule", "done", "SHOP-3", "SHOP-4")
        self.assertEqual(self.ok("schedule", "next")["next"], "finished")

    def test_nothing_saved_asks_for_a_time(self):
        os.remove(os.path.join(self.factory, "jobs", "_schedules", "current.json"))
        code, got = self.fx("schedule", "next")
        self.assertEqual((code, got["next"]), (3, "ask-time"))

    def test_a_tickets_state_comes_from_its_job(self):
        base = {"issue_key": "SHOP-1", "created_at": "2026-03-02T10:00:00+07:00"}
        jobs = {"SHOP-1": dict(base, id="SHOP-1", stage="handed-off")}
        ctx = mock.Mock()
        ctx.list_ids.side_effect = lambda: list(jobs)
        ctx.load_exact.side_effect = lambda jid: jobs[jid]
        with mock.patch.object(fx, "job_repo_rows", return_value=[]):
            for merged, state in (("merged", "merged"), ("open", "review"), ("partial", "review"), ("closed", "closed")):
                with mock.patch.object(fx, "job_merged", return_value=merged):
                    self.assertEqual(fx.schedule_state(ctx, "SHOP-1", {})[0], state)
            jobs["SHOP-1-r2"] = dict(base, id="SHOP-1-r2", stage="build", created_at="2026-03-03T10:00:00+07:00")
            self.assertEqual(fx.schedule_state(ctx, "SHOP-1", {})[:2], ("working", "SHOP-1-r2"), "the latest attempt")


class LearnApplyTest(ProjectCase):
    """learning.apply: what learning proposes is applied without asking, unless factory.json says "ask"."""

    def set(self, value):
        cfg = self.config()
        cfg["learning"]["apply"] = value
        self.write_config(cfg)
        self.commit_factory()

    def test_auto_is_the_default_and_ask_brings_the_questions_back(self):
        self.assertEqual(self.ok("lessons", "collect")["apply"], "auto")
        res = self.ok("logic", "pending")
        self.assertEqual(res["apply"], "auto")
        self.assertIn("without asking", res["next"])
        self.assertIn("A partial job", res["next"])
        self.set("ask")
        self.assertEqual(self.ok("lessons", "collect")["apply"], "ask")
        self.assertIn("ask about it", self.ok("logic", "pending")["next"])

    def test_another_value_is_refused(self):
        self.set("yes")
        code, res = self.fx("lessons", "collect")
        self.assertEqual(code, 3)
        self.assertIn("learning.apply", res["error"])


class SessionOpenTest(ProjectCase):
    """fx session open: the tickets past 3 go to a new session, which fx opens; nothing is really opened here."""

    def setUp(self):
        super().setUp()
        self.ran, self.fails = [], None
        claude = os.path.join(self.bin, "claude")
        write(claude, "#!/bin/sh\n")
        os.chmod(claude, 0o755)

        def launch(argv):
            self.ran.append(argv)
            return self.fails
        for p in (mock.patch.object(fx, "session_launch", launch), mock.patch.object(fx.time, "sleep"),
                  mock.patch.object(fx.platform, "system", return_value="Darwin"),
                  mock.patch.dict(os.environ, {"CLAUDE_CODE_ENTRYPOINT": "claude-vscode", "CLAUDE_CODE_EXECPATH": claude,
                                               "__CFBundleIdentifier": "com.microsoft.VSCode"})):
            p.start()
            self.addCleanup(p.stop)

    def test_a_tab_in_the_factorys_own_window_with_the_command_filled_in(self):
        res = self.ok("session", "open", "shop-4,SHOP-5", "SHOP-6", "--yes")
        self.assertEqual((res["opened"], res["next"]), ("tab", "press-enter"))
        self.assertEqual(res["command"], "/auto-factory:code SHOP-4,SHOP-5,SHOP-6")
        self.assertEqual(self.ran, [["open", "-b", "com.microsoft.VSCode", self.factory], [
            "open", "vscode://anthropic.claude-code/open?prompt=%2Fauto-factory%3Acode%20SHOP-4%2CSHOP-5%2CSHOP-6"]])

    def test_remote_starts_at_once_in_a_terminal_and_stays_remote(self):
        res = self.ok("session", "open", "SHOP-4", "--remote", "--yes")
        self.assertEqual((res["opened"], res["next"], res["name"]), ("remote", "started", "shop SHOP-4"))
        self.assertEqual(self.ran[0][:3], ["open", "-a", "Terminal"])
        text = slurp(self.ran[0][3])
        self.assertIn("--remote-control 'shop SHOP-4' '/auto-factory:code SHOP-4 --remote'", text)
        self.assertIn("cd %s" % self.factory, text)
        self.assertIn("unset", text)
        self.assertEqual(self.ctx().list_ids(), [])

    def test_the_command_to_paste_when_nothing_opens(self):
        self.fails = "no such app"
        res = self.ok("session", "open", "SHOP-4", "--yes")
        self.assertEqual((res["opened"], res["next"], res["why_not"]), (None, "paste", "no such app"))
        self.write_config(dict(self.config(), sessions={"open": "print"}))
        self.ran.clear()
        self.assertEqual(self.ok("session", "open", "SHOP-4")["next"], "paste")
        self.assertEqual(self.ran, [])

    def test_nothing_opens_without_the_persons_yes(self):
        for more, suggest in (((), "tab"), (("--remote",), "remote")):
            res = self.ok("session", "open", "SHOP-4,SHOP-5", *more)
            self.assertEqual((res["next"], res["opened"], res["suggest"]), ("ask", None, suggest))
            self.assertTrue(res["tab"].endswith("session open SHOP-4 SHOP-5 --yes --tab"), res["tab"])
            self.assertTrue(res["remote"].endswith("session open SHOP-4 SHOP-5 --yes --remote"), res["remote"])
        self.write_config(dict(self.config(), sessions={"open": "remote"}))
        self.assertEqual(self.ok("session", "open", "SHOP-4")["next"], "ask")
        self.assertEqual(self.ran, [])
        self.assertEqual(self.ok("session", "open", "SHOP-4", "--yes", "--tab")["opened"], "tab")

    def test_a_review_has_a_session_of_its_own(self):
        link = "https://git.example.test/shop/api/-/merge_requests/7"
        res = self.ok("session", "open", link, "--review")
        self.assertEqual((res["next"], res["command"]), ("ask", "/auto-factory:review " + link))
        self.assertTrue(res["tab"].endswith("session open %s --review --yes --tab" % link), res["tab"])
        self.assertEqual(self.ran, [])
        res = self.ok("session", "open", "SHOP-4", "--review", "--yes", "--remote")
        self.assertEqual(res["name"], "shop review SHOP-4")
        self.assertIn("'/auto-factory:review SHOP-4'\n", slurp(self.ran[0][3]))
        self.assertEqual(self.ok("session", "open", "--review")["command"], "/auto-factory:review")
        for argv in (("SHOP-4", "SHOP-5", "--review"), ("SHOP-4", "--review", "--best-of", "2")):
            self.assertNotEqual(self.fx("session", "open", *argv)[0], 0, argv)

    def test_a_review_is_offered_after_each_job(self):
        def offer(urls, provider="gitlab", draft=False, **job):
            job = dict({"issue_key": "SHOP-1", "jira_base": "https://team.example.test",
                        "repos": {n: {"pr_url": u} for n, u in urls.items()}}, **job)
            with mock.patch.object(fx, "remote_provider", return_value=(provider, None)):
                return fx.review_offer(self.ctx(), job, list(urls), draft)
        self.assertEqual(offer({"be": "u"}), {
            "ask": True, "ticket": "SHOP-1", "open_first": [], "command": "/auto-factory:review SHOP-1"})
        got = offer({"be": "u", "fe": None})
        self.assertEqual((got["ask"], got["open_first"]), (True, ["fe"]), "asked too, naming the one to open first")
        self.assertIsNone(offer({"be": "u"}, provider="github"))
        self.assertIsNone(offer({"be": "u"}, draft=True))
        self.assertIsNone(offer({"be": "u"}, jira_base=None))

    def test_an_empty_session(self):
        res = self.ok("session", "open", "--yes")
        self.assertEqual((res["opened"], res["next"]), ("tab", "started"))
        self.assertEqual(self.ran[-1], ["open", "vscode://anthropic.claude-code/open"])
        self.ok("session", "open", "--yes", "--remote")
        self.assertTrue(slurp(self.ran[-1][3]).endswith("--remote-control shop\n"))

    def test_only_tickets_reach_the_command(self):
        for ref in ("SHOP-4;rm", "$(id)", "https://x.test/browse/A-1`id`", "status"):
            self.assertNotEqual(self.fx("session", "open", ref)[0], 0, ref)
        self.assertEqual(self.ran, [])


class ShortDescriptionTest(ProjectCase):
    """A merge request's description is short; everything else stays in the job folder."""

    def job(self):
        jd = os.path.join(self.factory, "jobs", "SHOP-1")
        criteria = "\n".join("%d. When a form is sent, then %s" % (i, "it is saved. " * 30) for i in range(1, 25))
        write(os.path.join(jd, "spec.md"), "# Spec\n\n## Goal\n\nReset a password.\n\n## Acceptance criteria\n\n" + criteria)
        write(os.path.join(jd, "decision.md"), "ESCALATE\n\n## Why\n\nLong reasons.\n\n## For the human\n\n" + "\n".join(
            "%d. **Point %d:** `app/a_%d.py` %s" % (i, i, i, "needs a look. " * 40) for i in range(1, 9)))
        write(os.path.join(jd, "logic-changes.md"), "# Logic\n\n- `account/login.md`: old, new\n")
        return {"id": "SHOP-1", "issue_key": "SHOP-1", "summary": "Reset", "base_branch": "main", "round": 1, "gate": "PASS",
                "round_start": 0, "max_rounds": 3, "models": {}, "decision": "ESCALATE", "needs_human": True,
                "handoff_reason": "it touches logins", "risk": "high", "reviews": {"code": "PASS", "security": "PASS"},
                "security_skipped": ["zap: a very long reason why it did not run"], "flags": ["app/auth.py"]}

    def test_short_by_default_and_full_when_asked(self):
        ctx, job = self.ctx(), self.job()
        text = fx.pr_description(ctx, job)
        self.assertLess(len(text), 2500)
        for has in ("Reset a password.", "it touches logins", "**Point 1:** `app/a_1.py`", "…and 3 more", "reviews: code PASS",
                    "Not run, or not in full: zap", "`app/auth.py`", "`account/login.md`", "jobs/SHOP-1/pr-full.md"):
            self.assertIn(has, text)
        for gone in ("When a form is sent", "Long reasons", "a very long reason"):
            self.assertNotIn(gone, text)
            if gone != "a very long reason":
                self.assertIn(gone, fx.pr_body(ctx, job))
        ctx.cfg["pr"] = {"description": "full"}
        self.assertIn("When a form is sent", fx.pr_description(ctx, job))

    def test_jira_comments_are_short_too(self):
        ctx, job = self.ctx(), dict(self.job(), branch="factory/SHOP-1")
        spec = slurp(os.path.join(self.factory, "jobs", "SHOP-1", "spec.md"))
        text = fx.started_comment(ctx, job, spec)
        self.assertLess(len(text), 400)
        self.assertIn("Reset a password.", text)
        self.assertIn("24 acceptance criteria", text)
        table = "# Conflicts\n\n| # | File | Now | Issue |\n|---|---|---|---|\n| LC-1 | `a.md` | %s | new |\n" % ("old " * 90)
        short = fx.logic_conflicts_short(ctx, job, table)
        self.assertIn("- LC-1 · `a.md` · old", short)
        self.assertNotIn("| File", short)
        self.assertLess(len(short), 350)
        ctx.cfg["jira"] = {"comments": "full"}
        self.assertIn("When a form is sent", fx.started_comment(ctx, job, spec))

    def test_a_finding_keeps_what_settles_it(self):
        text = "app/a.py:3: counts twice. %sRepro: call 7\nRequirement: R2\nAccept: it counts once" % ("Because. " * 60)
        mr = {"url": "https://git.example.test/shop/api/-/merge_requests/7"}
        f = {"severity": "blocking", "text": text, "path": "app/a.py", "line": 3}
        alone = "\n".join(fx.review_finding_lines(mr, "abc", 1, f, False))
        self.assertIn("1. [blocking] app/a.py:3: counts twice.", alone)
        self.assertIn("Repro: call 7", alone)
        self.assertIn("Accept: it counts once", alone)
        self.assertIn("/-/blob/abc/app/a.py#L3", alone)
        self.assertNotIn("Requirement", alone)
        self.assertLess(len(alone), 520)
        self.assertNotIn("Repro", "\n".join(fx.review_finding_lines(mr, "abc", 1, f, True)), "the follow-up ticket has it")
        self.assertIn(text, "\n".join(fx.review_finding_lines(mr, "abc", 1, f)))

    def test_a_cut_never_breaks_the_markdown(self):
        self.assertEqual(fx.brief("short", 50), "short")
        self.assertEqual(fx.brief("One sentence that is long. Then another one", 30), "One sentence that is long.")
        self.assertEqual(fx.brief("see `a/very/long/path here.py` now", 20), "see…")
        self.assertEqual(fx.brief("see [the page](https://x.test/abc def) now", 30), "see…")
        self.assertEqual(fx.brief("a **bold text that goes on** here", 16), "a **bold text**…")


if __name__ == "__main__":
    unittest.main()
