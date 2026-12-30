"""Tests for issues #78 and #82 to #89 (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

#78: an install whose program is only in the checks script's container runs in its `install` stage.
#82: a reused checks run names the log with the real output, also after its round was put aside.
#83: `fx logic check --job` says what the gate's limits check would.
#84: a virtual phone a script left offline is online again before the next one.
#85, #86: jobs of one session never share a reading clone, and an open never deletes one in use.
#87: a UI script that uses another job's files is named before the gate.
#88: a permission mismatch the older results of the base branch cannot judge sends no builder.
#89: a staged part in a folder named like its repository is checked, and what is not read is never clean.
"""

import contextlib
import importlib.util
import io
import os
import subprocess
import threading
import time
import unittest
from unittest import mock

from test_issue_37_39_40 import MISSING, STAGED
from test_project_gate import GateCase
from test_project_repos import ProjectCase
from test_security import fx, sh, slurp, write
from test_speed import ChecksCase

_spec = importlib.util.spec_from_file_location("fx_mobile_84", os.path.join(os.path.dirname(fx.__file__), "mobile.py"))
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

INSTALL = STAGED + r'''if [[ ",${FACTORY_ONLY_STAGE:-}," == *",install,"* ]]; then
  echo "::fx-stage install $(date +%s)"
  printf '%s\n' "${TEST_ARGS[@]}" > installed.txt
  exit "${INSTALL_EXIT:-0}"
fi
'''


class InstallStageTest(GateCase):
    def setUp(self):
        super().setUp()
        self.job = self.job_for("be")

    def script(self, text):
        write(os.path.join(self.factory, "checks", "be.sh"), text)
        self.commit_factory()

    def install(self):
        buf, code = io.StringIO(), 0
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            try:
                fx.main(["--repo", self.factory, "run", "--job", self.job, "--install", "--", MISSING, "add", "a b"])
            except SystemExit as e:
                code = e.code or 0
        os.chdir(self.cwd)
        return code, buf.getvalue()

    def test_it_runs_in_the_stage_and_what_it_changed_is_in_the_clone(self):
        self.script(INSTALL)
        self.assertEqual(self.install()[0], 0)
        self.assertEqual(slurp(os.path.join(self.work(self.job, "be"), "installed.txt")).split("\n")[:3],
                         [MISSING, "add", "a b"])
        with mock.patch.dict(os.environ, {"INSTALL_EXIT": "9"}):
            self.assertEqual(self.install()[0], 9)

    def test_without_the_stage_the_builder_stops_and_is_not_sent_to_a_stage_with_no_network(self):
        self.script(STAGED + 'if [[ ",${FACTORY_ONLY_STAGE:-}," == *",run,"* ]]; then echo "::fx-stage run 1"; fi\n')
        code, res = self.fx("run", "--job", self.job, "--install", "--", MISSING, "add", "x")
        self.assertEqual((code, res["next"]), (127, "needs-install-stage"), res)
        self.assertIn("STATUS: BLOCKED", res["error"])
        self.assertNotIn("then", res)


class ReusedLogTest(ChecksCase):
    def test_the_log_named_is_the_one_with_the_output(self):
        jd = self.f.jd
        pointer = "checks/app.sh %s abc (run c1). Its log: x\n" % fx.CHECKS_REUSED
        write(os.path.join(jd, "round-1", "checks.log"), pointer)
        write(os.path.join(jd, "round-1-void-1", "checks.log"), "12 tests passed\n")
        write(os.path.join(jd, "round-1-void-2", "checks.log"), pointer)
        rec = {"log": "round-1/checks.log", "at": fx.now()}
        self.assertEqual(fx.checks_log(jd, rec), "round-1-void-1/checks.log")
        write(os.path.join(jd, "round-1", "checks.log"), "13 tests passed\n")
        self.assertEqual(fx.checks_log(jd, rec), "round-1/checks.log")
        self.assertEqual(fx.checks_log(jd, {"log": "checks/run-9.log"}), "checks/run-9.log")

    def test_a_round_put_aside_takes_the_log_of_its_run_along(self):
        with mock.patch.object(fx, "gate_clone_check", side_effect=lambda ctx, j, rn, rdir, place, at: fx.gate_void(
                ctx, j, rn, rdir, place, "something outside changed")):
            code, res = self.gate()
        self.assertEqual((code, res.get("void")), (3, True), res)
        self.assertEqual(self.runs()[-1]["log"], "round-1-void-1/checks.log")
        code, res = self.gate()
        self.assertEqual((res["gate"], res["checks"]["reused"]), ("PASS", True), res)
        said = slurp(os.path.join(self.f.jd, "round-1", "checks.log"))
        self.assertIn(os.path.join(self.f.jd, "round-1-void-1", "checks.log"), said)
        self.assertIn("every test passed", slurp(os.path.join(self.f.jd, "round-1-void-1", "checks.log")))


class LimitsInTheLogicCheckTest(GateCase):
    def test_the_job_form_says_what_the_gate_would(self):
        job = self.job_for("be")
        with mock.patch.object(fx, "limits_own", return_value=["limits: a row cites the default"]):
            res = self.ok("logic", "check", "--job", job)  # nothing staged: the code alone can break a citation
            self.assertEqual((res["clean"], res["problems"]), (False, ["limits: a row cites the default"]))
            write(os.path.join(self.factory, "jobs", job, "logic", "billing", "credit.md"), "# Credit\n")
            res = self.ok("logic", "check", "--job", job)
        self.assertFalse(res["clean"])
        self.assertIn("limits: a row cites the default", res["problems"])

    def test_what_the_factory_already_gets_wrong_is_not_the_jobs(self):
        ctx, job = self.ctx(), self.raw(self.job_for("be"))
        words = iter([["old"], ["old", "new"]])
        with mock.patch.object(fx, "logic_ready", return_value=True), \
                mock.patch.object(fx, "limits_check", return_value={}), \
                mock.patch.object(fx, "limits_words", side_effect=lambda res: next(words)):
            self.assertEqual(sorted(fx.limits_own(ctx, job)), ["limits: new"])


class PhoneOnlineTest(unittest.TestCase):
    def phone(self, **radios):
        state = dict({"airplane_mode_on": "0", "wifi_on": "1", "mobile_data": "1"}, **radios)
        calls = []

        def run(cmd, **k):
            argv, out = cmd[4:], ""
            if argv[:3] == ["settings", "get", "global"]:
                out = state[argv[3]]
            elif argv[0] == "dumpsys":
                out = "Active default network: 101"
            else:
                calls.append(" ".join(argv))
            return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n")
        with mock.patch.object(M, "_run", run):
            return M.network_back(type("H", (), {"adb": "adb"})(), "emulator-5556"), calls

    def test_only_a_phone_left_offline_is_touched(self):
        self.assertEqual(self.phone(), (False, []))
        self.assertEqual(self.phone(wifi_on="null", mobile_data="null"), (False, []))
        self.assertEqual(self.phone(wifi_on="0", mobile_data="0"), (True, ["svc wifi enable", "svc data enable"]))
        did, calls = self.phone(airplane_mode_on="1")
        self.assertEqual((did, calls[0]), (True, "cmd connectivity airplane-mode disable"))

    def test_every_start_of_a_phone_looks(self):
        with mock.patch.object(M, "_run"), mock.patch.object(M, "repair_agent"), \
                mock.patch.object(M, "network_back") as back:
            M.settle_android(type("H", (), {"adb": "adb"})(), "emulator-5556")
        back.assert_called_once()


class ReadingCloneTest(GateCase):
    def test_each_job_has_its_own_and_closing_one_leaves_the_other(self):
        a, b = self.job_for("be"), self.job_for("fe")
        one = self.ok("code", "open", "--job", a, "--repo", "be")
        two = self.ok("code", "open", "--job", b, "--repo", "be")
        plain = self.ok("code", "open", "--repo", "be")
        self.assertEqual(len({one["path"], two["path"], plain["path"]}), 3)
        self.assertIn("--job %s" % a, one["note"])
        self.ok("code", "close", "--job", a, "--repo", "be")
        self.assertFalse(os.path.exists(one["path"]))
        self.ok("code", "close")  # the session's own: no job's
        self.assertFalse(os.path.exists(plain["path"]))
        self.assertTrue(os.path.isfile(os.path.join(two["path"], ".git", "HEAD")))

    def test_an_open_takes_the_whole_clone_that_is_there_and_a_new_base_a_new_one(self):
        ctx = self.ctx()
        d = fx.code_open(ctx, "be")
        with mock.patch.object(fx, "clone_project", side_effect=AssertionError("cloned over a clone in use")):
            self.assertEqual(fx.code_open(ctx, "be"), d)
        with mock.patch.object(fx, "remote_heads", side_effect=fx.FxError("no network")):
            self.assertEqual(fx.code_open(ctx, "be"), d)
        self.assertTrue(os.path.isfile(os.path.join(d, ".git", "HEAD")))
        self.push_base("be", {"later.txt": "x\n"})
        self.assertEqual(fx.code_open(ctx, "be"), d)
        self.assertTrue(os.path.exists(os.path.join(d, "later.txt")))

    def test_two_opens_at_once_make_one_clone(self):
        real, running, most, made = fx.clone_project, [], [], []

        def slow(*a, **k):
            running.append(1)
            most.append(len(running))
            time.sleep(0.3)
            try:
                return real(*a, **k)
            finally:
                made.append(1)
                running.pop()
        got, ctx = [], self.ctx()
        with mock.patch.object(fx, "clone_project", side_effect=slow):
            ts = [threading.Thread(target=lambda: got.append(fx.code_open(ctx, "be"))) for _ in range(2)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual((len(got), len(set(got)), max(most), len(made)), (2, 1, 1, 1))

    def test_a_clone_nobody_closed_goes_after_three_days(self):
        work = os.path.join(self.tmp, "w")
        old = time.time() - 4 * 86400
        for n in ("_read-my-app-1a2b3c4d-job-PROJ-7", "_read-be"):
            os.makedirs(os.path.join(work, n))
            os.utime(os.path.join(work, n), (old, old))
        os.makedirs(os.path.join(work, "_read-fe-job-PROJ-8"))
        fx.remove_stale_temp(work)
        self.assertEqual(os.listdir(work), ["_read-fe-job-PROJ-8"])


class UiScriptsTest(GateCase):
    def test_a_script_that_uses_another_jobs_files_is_named_before_the_gate(self):
        job = self.job_for("be")
        jobs = os.path.join(self.factory, "jobs")
        os.makedirs(os.path.join(jobs, "PROJ-70", "ui"))
        ui = os.path.join(jobs, job, "ui")
        write(os.path.join(ui, "check.js"), "// as jobs/PROJ-70/ui/check.js does\nrequire('./data.js');\n")
        write(os.path.join(ui, "seed.sh"), "bash \"$(dirname \"$0\")/data.sh\"\ncat jobs/%s/ui/x\n" % job)
        ctx, j = self.ctx(), self.raw(job)
        self.assertEqual(fx.ui_foreign_files(ctx, j, ui), [])
        write(os.path.join(ui, "seed.sh"), "set -e\nbash \"$F/jobs/PROJ-70/ui/seed.sh\"\n")
        with mock.patch.object(fx, "app_start", side_effect=AssertionError("the app was started")):
            res = self.ok("ui", job, "--seed")
        self.assertFalse(res["pass"])
        self.assertEqual(len(res["blocking"]), 1)
        self.assertIn("seed.sh:2", res["blocking"][0])


class OldPermissionBaselineTest(GateCase):
    BAD = {"route": "POST /projects", "who": "viewer", "data": "any", "want": "deny", "ok": False, "why": "answered 500"}

    def judge(self, commit, touched=False):
        ctx = self.ctx()
        job = ctx.load(self.job)
        rctx, view = fx.one_app(ctx, job, "be")
        res = {"cells": [self.BAD], "mismatches": [self.BAD], "routes": {"POST /projects": ""}, "unrowed": [],
               "stale": [], "calls": 1, "seconds": 0}
        with mock.patch.object(fx, "perm_matrix", return_value=res), \
                mock.patch.object(fx, "perm_state", return_value={"confirmed": True}), \
                mock.patch.object(fx, "perm_needed", return_value=True), \
                mock.patch.object(fx, "perm_tech", return_value=({"who": {}}, [])), \
                mock.patch.object(fx, "perm_scope", return_value=None), \
                mock.patch.object(fx, "perm_touched", return_value=lambda route: touched), \
                mock.patch.object(fx, "perm_tables", return_value={"rows": {}, "problems": [], "whos": set()}), \
                mock.patch.object(fx, "baseline_of", return_value={
                    "commit": commit, "permissions": {"at": "2026-01-02T03:04:05Z", "routes": {}, "mismatches": []}}):
            return fx.permissions_gate(ctx, job, view, rctx, "http://127.0.0.1:1", self.tmp)

    def base_head(self):
        return sh(["git", "ls-remote", self.origin["be"], "refs/heads/main"], self.tmp).split()[0]

    def test_older_results_judge_no_route_the_job_leaves_alone(self):
        before = self.base_head()
        self.push_base("be", {"src/app.py": "x = 1\n"})
        self.job_for("be")
        o = self.judge(before)
        self.assertEqual((o["problems"], len(o["stale"])), ([], 1), o)
        self.assertIn("2026-01-02", o["stale"][0])
        self.assertIn("1 commit(s) older than this job's base", o["stale"][0])
        o = self.judge(before, touched=True)  # the job's own route: the builder's, told how old the results are
        self.assertEqual((len(o["problems"]), o["stale"]), (1, []))
        self.assertIn("older than this job's base", o["problems"][0])
        o = self.judge(self.base_head())  # results of the job's own base: the job's
        self.assertEqual((len(o["problems"]), o["stale"]), (1, []))
        self.assertNotIn("older", o["problems"][0])

    def test_documents_alone_make_no_results_old(self):
        before = self.base_head()
        self.push_base("be", {"docs/a.md": "x\n"})
        self.job_for("be")
        self.assertEqual(len(self.judge(before)["problems"]), 1)

    def test_no_builder_is_sent_for_it_alone(self):
        job = {"id": "T-1", "skipped_checks": []}
        with mock.patch.object(fx, "gate_void", side_effect=fx.FxError("void")) as void:
            with self.assertRaises(fx.FxError):
                fx.perm_gate_take(None, job, 1, "/r", None, {"be": {"stale": ["s"]}, "fe": {}})
            self.assertEqual(void.call_args[1]["next_step"], "selftest")
            self.assertIn("fx selftest --repo be", void.call_args[0][5])
            void.reset_mock()
            self.assertEqual(fx.perm_gate_take(None, job, 1, "/r", None, {"": {"stale": ["s"], "problems": ["p"]}}),
                             ["p", "s"])
            void.assert_not_called()


class StagedPartsTest(ProjectCase):
    def test_a_split_file_named_like_its_repository(self):
        ctx = self.ctx()
        stage = os.path.join(self.tmp, "stage")
        os.makedirs(os.path.join(self.factory, "knowledge", "be", "be"))
        write(os.path.join(self.factory, "knowledge", "be", "be", "README.md"), "# be\n")
        write(os.path.join(stage, "be", "be", "endpoint.md"), "## Endpoint\nnew\n")
        with mock.patch.object(fx, "is_parts_dir", side_effect=lambda d: d.endswith(os.path.join("be", "be"))):
            names = fx.staged_knowledge(ctx, stage, "be")
        self.assertIn("be/be/endpoint.md", names)
        self.assertEqual(fx.staged_unread(stage, names), [])

    def test_a_file_that_was_not_read_is_never_clean(self):
        stage = os.path.join(self.tmp, "stage")
        for f in ("changes.md", "be/style.md", "be/odd/x.md", "logic/billing/credit.md"):
            write(os.path.join(stage, f), "# x\n")
        self.assertEqual(fx.staged_unread(stage, fx.staged_knowledge(self.ctx(), stage, "be")), ["be/odd/x.md"])
        res = self.ok("knowledge", "check", "--stage", stage)
        self.assertFalse(res["clean"])
        self.assertTrue(any(p.startswith("be/odd/x.md: not checked") for p in res["problems"]), res["problems"])


if __name__ == "__main__":
    unittest.main()
