"""Tests for issues #90 to #93 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

#90: the partial checks runs of one job run one after another, and each has a log of its own.
#91: the coordinator: background sessions, answers given once, what a merge means for the other jobs, the learning turn.
#92: a review's findings go to the session that built the merge request, and the next review is a real next round.
#93: a job's part of the permission table is joined to the factory's rule by rule.
"""

import json
import os
import subprocess
import sys
import threading
import unittest
from unittest import mock

from test_issue_37_39_40 import STAGED
from test_permissions import NoJobBeforeTheTableTest
from test_project_gate import GateCase
from test_review import ReviewCase, URL
from test_project_repos import ProjectCase
from test_security import fx, load_json, sh, slurp, write

A, API, USERS = ({"prefix": "/admin/", "status": [404]}, {"prefix": "/api/", "status": [401]},
                 {"prefix": "/admin/users", "status": [403]})
ANY = {"status": [302], "location": "/login"}


def table(*rules, **more):
    return dict({"who": {"viewer": {"login": {"command": "x", "check": "/me"}, "deny": list(rules)}}}, **more)


class PermissionMergeTest(unittest.TestCase):
    def merge(self, base, ours, mine):
        res = fx.perm_merge(base, ours, mine)
        return res, res["table"]["who"]["viewer"]["deny"]

    def test_the_rules_of_a_job_merged_meanwhile_stay(self):
        new = {"prefix": "/api/v2/", "status": [403]}
        res, deny = self.merge(table(A, API, ANY), table(USERS, A, API, ANY), table(A, new, API, ANY))
        self.assertEqual(deny, [USERS, A, new, API, ANY])
        self.assertEqual((res["conflicts"], res["removed"]), ([], []))
        self.assertEqual(res["left_out"], ["who.viewer.deny: /admin/users"])
        self.assertEqual(res["added"], ["who.viewer.deny: /api/v2/ (before /api/)"])

    def test_a_job_may_write_only_its_own_rule_with_its_place(self):
        mine = {"who": {"viewer": {"deny": [dict(USERS, before="/admin/")]}}}
        res, deny = self.merge(table(A, API, ANY), table(A, API, ANY), mine)
        self.assertEqual(deny, [USERS, A, API, ANY])
        self.assertEqual(res["table"]["who"]["viewer"]["login"]["command"], "x")
        mine["who"]["viewer"]["deny"][0]["before"] = "/gone/"
        self.assertIn("/gone/", self.merge(table(A), table(A), mine)[0]["conflicts"][0]["why"])

    def test_a_rule_goes_only_when_the_job_names_it(self):
        base = table(A, API, ANY)
        self.assertEqual(self.merge(base, base, table(A, ANY))[1], [A, API, ANY])
        res, deny = self.merge(base, base, {"who": {"viewer": {"deny_remove": ["/api/"]}}})
        self.assertEqual((deny, res["removed"]), ([A, ANY], ["who.viewer.deny: /api/"]))

    def test_only_what_both_changed_is_a_conflict(self):
        a2, a3 = dict(A, status=[403]), dict(A, status=[401])
        self.assertEqual(self.merge(table(A, ANY), table(a2, ANY), table(A, ANY))[1], [a2, ANY])
        self.assertEqual(self.merge(table(A, ANY), table(A, ANY), table(a3, ANY))[1], [a3, ANY])
        res, deny = self.merge(table(A, ANY), table(a2, ANY), table(a3, ANY))
        self.assertEqual((deny, res["conflicts"][0]["job"], res["conflicts"][0]["factory"]), ([a2, ANY], a3, a2))
        # Nobody kept what the factory had when the job began: which of the two is newer cannot be told.
        self.assertEqual(len(self.merge(None, table(A, ANY), table(a3, ANY))[0]["conflicts"]), 1)

    def test_a_new_rule_is_never_put_where_it_cannot_be_reached(self):
        wide = {"prefix": "/shop/", "status": [404]}
        mine = {"who": {"viewer": {"deny": [{"prefix": "/shop/cart", "status": [403]}]}}}
        self.assertEqual([d.get("prefix") for d in self.merge(table(ANY), table(wide, ANY), mine)[1]],
                         ["/shop/cart", "/shop/", None])
        res, _ = self.merge(table(ANY), table({"prefix": "/shop/cart", "status": [403]}, ANY),
                            {"who": {"viewer": {"deny": [dict(wide, before="/shop/cart")]}}})
        self.assertIn("never be used", res["conflicts"][0]["why"])

    def test_requests_and_routes_out_of_scope_are_joined_one_by_one(self):
        base = table(ANY, requests={"GET /a": {"n": 1}}, out_of_scope={})
        ours = table(ANY, requests={"GET /a": {"n": 2}, "GET /b": {}}, out_of_scope={})
        res = fx.perm_merge(base, ours, {"requests": {"GET /a": {"n": 1}, "GET /c": {}}, "out_of_scope": {"* /x": "x"}})
        self.assertEqual(res["table"]["requests"], {"GET /a": {"n": 2}, "GET /b": {}, "GET /c": {}})
        self.assertEqual((res["table"]["out_of_scope"], res["newer"]), ({"* /x": "x"}, ["requests.GET /a"]))


class PermissionApplyTest(NoJobBeforeTheTableTest):
    def factory(self, slug, ours, mine, base=None):
        f = self.factory_with_app(slug)
        jd = os.path.join(f, "jobs", "PERM-7")
        write(os.path.join(f, "stack", "permissions.json"), json.dumps(ours))
        write(os.path.join(jd, "job.json"), json.dumps({"id": "PERM-7", "issue_key": "PERM-7", "stage": "handed-off"}))
        write(os.path.join(jd, "permissions.json"), json.dumps(mine))
        if base:
            write(os.path.join(jd, "permissions-base", "permissions.json"), json.dumps(base))
        return f, jd

    def test_apply_says_what_it_did_and_a_rework_starts_from_there(self):
        f, jd = self.factory("perm7", table(USERS, A, ANY), table(API, A, ANY), table(A, ANY))
        code, res = self.box.fx(f, "permissions", "apply", "PERM-7")
        self.assertEqual(code, 0, res)
        done = res["changes"]["stack/permissions.json"]
        self.assertEqual((len(done["added"]), done["removed"]), (1, []))
        self.assertEqual(done["kept_as_the_factory_has"], ["who.viewer.deny: /admin/users"])
        got = load_json(os.path.join(f, "stack", "permissions.json"))
        self.assertEqual({d.get("prefix") for d in got["who"]["viewer"]["deny"]}, {"/api/", "/admin/", "/admin/users", None})
        self.assertEqual(load_json(os.path.join(jd, "permissions-base", "permissions.json")), got)

    def test_a_conflict_applies_nothing_until_the_job_s_file_is_brought_up_to_date(self):
        ours = table(dict(A, status=[403]), ANY, requests={"GET /a": {"n": 2}})
        f, jd = self.factory("perm8", ours, table(dict(A, status=[401]), ANY, requests={"GET /a": {"n": 1}, "GET /b": {}}),
                             table(A, ANY, requests={"GET /a": {"n": 1}}))
        code, res = self.box.fx(f, "permissions", "apply", "PERM-7")
        self.assertEqual((code, res["conflicts"][0]["what"]), (3, "who.viewer.deny: /admin/"), res)
        self.assertEqual(load_json(os.path.join(f, "stack", "permissions.json")), ours)
        code, res = self.box.fx(f, "permissions", "update", "PERM-7")
        self.assertEqual(code, 0, res)
        self.assertEqual(self.box.fx(f, "permissions", "apply", "PERM-7")[0], 0)
        got = load_json(os.path.join(f, "stack", "permissions.json"))
        self.assertEqual((got["who"]["viewer"]["deny"][0]["status"], got["requests"]),
                         ([401], {"GET /a": {"n": 2}, "GET /b": {}}))

    # what the parent class tests is tested there
    for _n in [n for n in dir(NoJobBeforeTheTableTest) if n.startswith("test_")]:
        locals()[_n] = None
    del _n


SLOW = STAGED + r'''if [[ ",${FACTORY_ONLY_STAGE:-}," == *",slow,"* ]]; then
  echo "::fx-stage slow $(date +%s)"
  echo "start ${TEST_ARGS[0]}" >> "$TRACE"; sleep 0.6; echo "end ${TEST_ARGS[0]}" >> "$TRACE"
  echo "output of ${TEST_ARGS[0]}"
fi
'''


class PartialChecksTest(GateCase):
    def setUp(self):
        super().setUp()
        self.job = self.job_for("be")
        write(os.path.join(self.factory, "checks", "be.sh"), SLOW)
        self.commit_factory()

    def test_partial_runs_take_turns_and_keep_their_own_logs(self):
        trace = os.path.join(self.tmp, "trace")
        got, runs = {}, []
        with mock.patch.dict(os.environ, {"TRACE": trace}):
            env = dict(os.environ)
            for name in ("one", "two", "three"):
                runs.append((name, subprocess.Popen(
                    [sys.executable, "-I", fx.__file__, "--repo", self.factory, "checks", self.job, "--only", "slow",
                     "--", name], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)))
            for name, p in runs:
                out, err = p.communicate(timeout=120)
                self.assertEqual(p.returncode, 0, out + err)
                got[name] = json.loads(out)
        lines = slurp(trace).split("\n")[:-1]
        self.assertEqual(len(lines), 6)
        for a, b in zip(lines[::2], lines[1::2]):
            self.assertEqual((a.split()[0], b.split()[0], a.split()[1]), ("start", "end", b.split()[1]), lines)
        self.assertEqual(len({r["log"] for r in got.values()}), 3)
        for name, r in got.items():
            self.assertIn("output of %s" % name, slurp(r["log"]))

    def test_a_run_that_cannot_wait_longer_says_wait_and_not_fail(self):
        who = {"id": "X", "worktree": self.work(self.job, "be")}
        ctx = mock.Mock(c=lambda k, d=None: d)
        held, go = threading.Event(), threading.Event()

        def hold():
            with fx.checks_turn(ctx, who):
                held.set()
                go.wait(20)
        t = threading.Thread(target=hold)
        t.start()
        held.wait(20)
        try:
            with self.assertRaises(fx.FxError) as e:
                with fx.checks_turn(ctx, who, wait=0.2):
                    pass
        finally:
            go.set()
            t.join()
        self.assertEqual((e.exception.code, e.exception.extra["next"]), (75, "wait"))


class HandoverTest(ReviewCase):
    CODE = "VERDICT: CHANGES\n\n## Findings\n1. [blocking] app/new.py:2 the total is wrong\n2. [note] app/new.py:3 a long name\n" \
           "3. [note] app/new.py:4 not wanted\n"

    def built(self, stage="handed-off"):
        jd = os.path.join(self.f.factory, "jobs", "PROJ-9")
        write(os.path.join(jd, "job.json"), json.dumps({
            "id": "PROJ-9", "issue_key": "PROJ-9", "stage": stage, "summary": "Export", "round": 1, "max_rounds": 3,
            "repo_order": ["app"], "repos": {"app": {"role": "change", "branch": "feature/PROJ-9", "base_branch": "main",
                                                     "base_ref": "origin/main", "worktree": "", "pr_url": URL + "/"}}}))
        return jd

    def test_nothing_goes_to_jira_and_the_chosen_ones_wait_for_the_job(self):
        jd = self.built()
        rid, res = self.decided(code=self.CODE)
        self.assertEqual(res["built_by"], "PROJ-9")
        pick = lambda words: next(str(f["id"]) for f in res["findings"] if words in f["text"])
        wrong, long_, no = pick("the total is wrong"), pick("a long name"), pick("not wanted")
        code, res = self.review("handover", rid, "--select", wrong, "--later", long_)
        self.assertEqual(code, 0, res)
        self.assertEqual((res["job"], res["next"], res["later"], res["not_raised"]),
                         ("PROJ-9", "rework", ["later-1"], [no]))
        self.assertIn("the total is wrong", slurp(os.path.join(jd, "from-review-1.md")))
        self.assertNotIn("a long name", slurp(os.path.join(jd, "from-review-1.md")))
        job = self.job()
        self.assertEqual((job["stage"], job["outcome"], fx.pending(job)), ("done", "handed over", []))
        self.assertEqual([f["text"] for f in job["false_positives"]], ["app/new.py:4 not wanted"])
        self.assertEqual(len(job["posted_findings"]), 2)
        code, res = self.fx("status")
        self.assertIn("a long name", res["left_for_later"][0])

    def test_the_next_review_is_a_real_round_two_that_starts_with_the_accepted_ones(self):
        self.built()
        rid, res = self.decided(code=self.CODE)
        self.assertEqual(self.review("handover", rid, "--select", "1", "--later", "2")[0], 0)
        first = slurp(self.rfile("review.md"))
        self.head = self.push_mr({"app/new.py": "fixed\n"})
        self.set_mr()
        rid, res = self.scanned(2)
        self.assertEqual((self.job()["round"], slurp(self.rfile("review.md"))), (2, first))
        self.assertTrue(self.job()["delta"])
        said = slurp(os.path.join(self.jd, "previous.md"))
        self.assertIn("Given to the builder to fix", said)
        self.assertIn("Left for later by the user", said)
        job = self.job()
        self.assertEqual(job["previous"]["handed_to"], "PROJ-9")

    def test_it_refuses_what_it_cannot_hand_over(self):
        rid, _ = self.decided(code=self.CODE)
        self.assertIn("no job of this factory", self.review("handover", rid, "--select", "1")[1]["error"])
        self.assertEqual(self.review("handover", rid)[0] != 0, True)
        self.assertEqual(self.job()["stage"], "decide")
        code, res = self.review("handover", rid, "--later", "1,2,3")  # nothing to fix: no job is needed
        self.assertEqual((code, res["later"], res["next"]), (0, ["later-1", "later-2", "later-3"], "done"), res)
        code, res = self.review("later", "later-2", "--drop")
        self.assertEqual([r["id"] for r in res["later"]], ["later-1", "later-3"])

    def test_a_rework_without_a_note_takes_the_handed_findings(self):
        jd = self.built()
        code, res = self.fx("rework", "PROJ-9")
        self.assertIn("say what to change", res["error"])
        write(os.path.join(jd, "from-review-1.md"), "1. the total is wrong\n")
        ctx = self.f.ctx()
        self.assertEqual([os.path.basename(p) for p in fx.job_handovers(ctx, {"id": "PROJ-9"})], ["from-review-1.md"])

    def test_the_spec_writer_gets_them_and_the_hand_off_closes_the_ones_taken_in(self):
        jd = self.built()
        ctx = self.f.ctx()
        rows = [{"severity": "note", "reviewer": "code", "text": "app/%s.py:3 %s" % (n, n), "mr": URL} for n in "ab"]
        self.assertEqual(fx.later_add(ctx, "r", "PROJ-9", rows), ["later-1", "later-2"])
        self.assertEqual(fx.later_add(ctx, "r", "PROJ-9", rows[:1]), ["later-1"])
        write(os.path.join(jd, "issue.md"), "Change b.py\n")
        job = ctx.load_exact("PROJ-9")
        lines = fx.later_for_spec(ctx, job)
        self.assertIn("later-2", lines[1])  # the one whose file the issue names comes first
        write(os.path.join(jd, "spec.md"), "SPEC: READY\n\n## Acceptance criteria\n1. later-2: b is right\n")
        self.assertEqual(fx.later_take(ctx, job), ["later-2"])
        self.assertEqual([r["id"] for r in fx.later_rows(ctx)], ["later-1"])


CLAUDE = r"""#!%s
import json, os, sys
log = os.environ["STUB_LOG"]
rows = [json.loads(l) for l in open(log)] if os.path.exists(log) else []
if sys.argv[1] == "agents":
    print(json.dumps([{"name": r["argv"][2], "id": "ab%%06x" %% i, "sessionId": "s%%d" %% i} for i, r in enumerate(rows)]
                     + [{"name": "Talk", "sessionId": os.environ.get("CLAUDE_CODE_SESSION_ID", "?")}]))
else:
    open(log, "a").write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(),
                                     "env": [k for k in os.environ if k.startswith("CLAUDE")]}) + "\n")
    print("Started ab%%06x. claude attach ab%%06x" %% (len(rows), len(rows)))
""" % sys.executable


class BackgroundTest(ProjectCase):
    """fx session open --background; a stub stands for the claude program, so no session is ever started here."""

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

    def started(self):
        return [json.loads(x) for x in slurp(self.log).splitlines()] if os.path.exists(self.log) else []

    def test_it_stops_until_the_person_allows_writing_in_the_factory(self):
        code, res = self.fx("session", "open", "SHOP-4", "--background", "--yes")
        self.assertEqual((code, res["next"]), (3, "ask-background"), res)
        res = self.ok("session", "allow-background")
        self.assertEqual((res["next"], res["changed"]), ("ask", False))
        path = os.path.join(self.factory, ".claude", "settings.local.json")
        before = load_json(path) if os.path.exists(path) else {}
        self.assertNotIn("worktree", before)
        self.assertTrue(self.ok("session", "allow-background", "--yes")["changed"])
        after = load_json(path)
        self.assertEqual(after.pop("worktree"), {"bgIsolation": "none"})
        self.assertEqual(after, before)
        self.assertEqual(self.started(), [])

    def test_a_session_per_ticket_up_to_the_limit_that_knows_its_coordinator(self):
        self.ok("session", "allow-background", "--yes")
        self.write_config(dict(self.config(), sessions={"side_by_side": 2}))
        res = self.ok("session", "open", "SHOP-4,SHOP-5,SHOP-6", "--background")
        self.assertEqual((res["next"], res["coordinator"], self.started()), ("ask", "Talk", []))
        res = self.ok("session", "open", "SHOP-4,SHOP-5,SHOP-6", "--background", "--yes")
        self.assertEqual(([r["ref"] for r in res["sessions"]], res["not_opened"]), (["SHOP-4", "SHOP-5"], ["SHOP-6"]))
        self.assertTrue(res["sessions"][0]["attach"].endswith(" attach ab000000"), res)
        first = self.started()[0]
        self.assertEqual(first["argv"][:5], ["--bg", "-n", "shop SHOP-4", "--permission-mode", "auto"])
        self.assertTrue(first["argv"][5].startswith("/auto-factory:code SHOP-4 --coordinator Talk\n"), first)
        self.assertEqual((os.path.realpath(first["cwd"]), first["env"]), (os.path.realpath(self.factory), ["CLAUDE_CONFIG_DIR"]))
        res = self.ok("session", "open", "SHOP-4", "--background", "--yes")  # never a second one for the same ticket
        self.assertEqual((res["next"], len(res["already_open"]), len(self.started())), ("wait", 1, 2))
        res = self.ok("session", "open", "SHOP-4", "--review", "--background", "--yes")  # a review is no job: no limit
        self.assertEqual(res["sessions"][0]["name"], "shop review SHOP-4")
        self.assertEqual(self.ok("session", "list")["running"], 2)

    def test_no_other_ticket_while_the_machine_is_short_of_room(self):
        self.ok("session", "allow-background", "--yes")
        self.ok("session", "open", "SHOP-4", "--background", "--yes")
        self.full.return_value = "the system says memory is short"
        res = self.ok("session", "open", "SHOP-4,SHOP-5", "--background", "--yes")
        self.assertEqual((res["next"], res["not_opened"], len(res["already_open"])), ("wait", ["SHOP-5"], 1))
        self.assertIn("memory is short", res["why_not"])
        self.assertTrue(res["wait_room"].endswith("session wait-room"))
        res = self.ok("session", "open", "SHOP-4", "--review", "--background", "--yes")  # it is what makes room
        self.assertEqual((res["next"], len(self.started())), ("started", 2))
        self.assertEqual(self.ok("session", "open", "SHOP-5", "--background", "--yes", "--anyway")["next"], "started")
        waits = []
        with mock.patch.object(fx.time, "sleep", lambda s: waits.append(s) or len(waits) < 2 or
                               setattr(self.full, "return_value", None)):
            self.assertTrue(self.ok("session", "wait-room")["room"])
        self.assertEqual(waits, [fx.SCHEDULE_WATCH_SEC] * 2)

    def test_a_mode_that_checks_nothing_is_refused(self):
        self.ok("session", "allow-background", "--yes")
        self.write_config(dict(self.config(), sessions={"background_mode": "bypassPermissions"}))
        self.assertNotEqual(self.fx("session", "open", "SHOP-4", "--background", "--yes")[0], 0)
        self.assertEqual(self.started(), [])

    def test_answers_given_once_are_not_asked_again(self):
        job = {"issue_key": "SHOP-1", "jira_base": "https://team.example.test", "repos": {"be": {"pr_url": "u"}}}
        self.write_config(dict(self.config(), sessions={"review": "auto"}, pr={"target": "develop"}))
        with mock.patch.object(fx, "remote_provider", return_value=("gitlab", None)):
            got = fx.review_offer(self.ctx(), job, ["be"], False)
            self.assertEqual((got["ask"], got["open"].endswith("session open SHOP-1 --review --yes")), (False, True))
            job["repos"]["be"]["pr_url"] = None  # nothing to review yet: the person opens it first
            self.assertTrue(fx.review_offer(self.ctx(), job, ["be"], False)["ask"])
        self.assertEqual(fx.pr_target_set(self.ctx(), "be"), "develop")

    def test_the_learning_turn_goes_back_when_the_session_does_something_else(self):
        ctx, other = self.ctx(), {"session": "other", "pid": os.getpid(), "pid_start": fx.proc_me()["pid_start"]}
        mine = dict(other, session="me")
        path = os.path.join(fx.learn_dir(ctx), "session.json")
        with mock.patch.object(fx, "session_me", return_value=mine):
            self.assertIsNone(fx.learn_claim(ctx))
            fx.learn_turn_note(ctx, fx.cmd_rework, None)
            self.assertFalse(os.path.exists(path))
            write(path, json.dumps(dict(other, at=fx.time.time(), since="x")))
            self.assertEqual(fx.learn_claim(ctx)["session"], "other")
            self.assertEqual(fx.learn_holder(ctx)["session"], "other")
            fx.learn_turn_note(ctx, fx.cmd_rework, None)  # another session's turn is not this one's to give back
            self.assertTrue(os.path.exists(path))
            write(path, json.dumps(dict(other, at=fx.time.time() - 1500, since="x")))
            self.assertIsNone(fx.learn_claim(ctx))


class NewBaseTest(GateCase):
    """Another job was merged: which running jobs meet it, and taking the new base."""

    def setUp(self):
        super().setUp()
        self.job = self.job_for("be")
        self.wt = self.work(self.job, "be")

    def edit(self, **fields):
        path = os.path.join(self.factory, "jobs", self.job, "job.json")
        write(path, json.dumps(dict(load_json(path), **fields)))

    def commit(self, name, text):
        write(os.path.join(self.wt, name), text)
        sh(["git", "add", "--", name], self.wt)
        sh(["git", "commit", "-q", "-m", name], self.wt)

    def push_base(self, name, text):
        """Another job's merge: a commit on the base branch of the remote."""
        url = load_json(os.path.join(self.factory, "factory.json"))["repos"]
        url = next(r["url"] for r in url if r["name"] == "be")
        d = os.path.join(self.tmp, "other-%s" % name.replace("/", "-"))
        sh(["git", "clone", "-q", url, d], self.tmp)
        branch = load_json(os.path.join(self.factory, "jobs", self.job, "job.json"))["repos"]["be"]["base_branch"]
        sh(["git", "checkout", "-q", branch], d)
        write(os.path.join(d, name), text)
        sh(["git", "add", "--", name], d)
        sh(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-q", "-m", "merged"], d)
        sh(["git", "push", "-q", "origin", "HEAD"], d)
        return branch

    def test_the_running_job_is_named_with_the_files_both_changed(self):
        self.commit("both.txt", "mine\n")
        branch = self.push_base("both.txt", "theirs\n")
        write(os.path.join(self.factory, "jobs", "SHOP-90", "job.json"), json.dumps({
            "id": "SHOP-90", "issue_key": "SHOP-90", "stage": "handed-off", "repo_order": ["be"],
            "repos": {"be": {"role": "change", "branch": "x", "base_branch": branch, "base_ref": "origin/" + branch,
                             "target_branch": branch, "worktree": ""}}}))
        with mock.patch.object(fx, "repo_merged", side_effect=lambda c, j, n: "merged" if j["id"] == "SHOP-90" else "open"):
            res = self.ok("merged", "SHOP-90")
        row = next(r for r in res["running"] if r["job"] == self.job)
        self.assertEqual(row["repos"]["be"], {"behind": 1, "both_changed": ["both.txt"]})
        self.assertTrue(row["command"].endswith("take-base %s" % self.job))

    def test_the_base_is_taken_and_the_gate_runs_again_on_a_round_given_back(self):
        self.commit("mine.txt", "mine\n")
        self.push_base("theirs.txt", "theirs\n")
        self.edit(stage="review", round=1)
        write(os.path.join(self.wt, "mine.txt"), "being written\n")
        self.assertEqual(self.fx("take-base", self.job)[0], 75)  # the builder is at work
        sh(["git", "checkout", "-q", "--", "mine.txt"], self.wt)
        res = self.ok("take-base", self.job)
        self.assertEqual((res["next"], res["stage"], list(res["took"])), ("gate", "build", ["be"]))
        self.assertTrue(os.path.exists(os.path.join(self.wt, "theirs.txt")))
        job = load_json(os.path.join(self.factory, "jobs", self.job, "job.json"))
        self.assertEqual(fx.rounds_used(job), 0)
        self.assertIn("nothing new", self.ok("take-base", self.job)["next"])

    def test_a_conflict_leaves_the_branch_alone_and_goes_to_the_builder(self):
        self.commit("both.txt", "mine\n")
        self.push_base("both.txt", "theirs\n")
        self.edit(stage="build")
        code, res = self.fx("take-base", self.job)
        self.assertEqual((code, res["next"], res["conflicts"]), (1, "builder", {"be": ["both.txt"]}), res)
        self.assertEqual(slurp(os.path.join(self.wt, "both.txt")), "mine\n")


if __name__ == "__main__":
    unittest.main()
