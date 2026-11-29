"""Tests for jobs on the factory's machine (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

Since 3.18 a job's commands, a candidate's, a package's and a review's run on the factory's machine by default, as
before the job box: no box, no stop for a missing sandbox, no waiver and no isolation note in the pull request.
factory.json "sandbox": {"jobs": "box"} brings the boxes back.
"""

import contextlib
import io
import json
import os
import unittest
from unittest import mock

from test_review_sandbox import SandboxCase
from test_security import FxTestCase, fx, load_json, slurp, write


class HostJobCase(FxTestCase):
    """FACTORY_TEST_JOB_BOX lifts the tests' own "always on this machine" (jobs_on_host_for_tests): what decides here is
    factory.json alone."""
    cfg = {"setup": "echo setup-ran"}

    def setUp(self):
        super().setUp()
        self.rundir = os.path.join(self.tmp, "stubrun")
        os.makedirs(self.rundir)
        p = mock.patch.dict(os.environ, {"FACTORY_TEST_JOB_BOX": "1", "STUB_RUN_DIR": self.rundir})
        p.start()
        self.addCleanup(p.stop)
        write(os.path.join(self.f.factory, "checks.sh"), "echo checks-ran\nexit 0\n")

    def raw(self, *argv):
        buf, code = io.StringIO(), 0
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            try:
                fx.main(["--repo", self.f.factory] + list(argv))
            except SystemExit as e:
                code = e.code or 0
        os.chdir(self.cwd)
        return code, buf.getvalue()

    def set_jobs(self, mode):
        path = os.path.join(self.f.factory, "factory.json")
        cfg = load_json(path)
        cfg.setdefault("sandbox", {})["jobs"] = mode
        write(path, json.dumps(cfg))


class JobsOnHostByDefaultTest(HostJobCase):
    def test_the_switch(self):
        ctx = self.f.ctx()
        self.assertFalse(fx.jobs_in_box(ctx))
        self.assertFalse(fx.jobs_in_box(fx.RepoCtx(ctx, ctx.repo_names()[0])))
        self.assertFalse(fx.jobs_in_box(None))
        self.set_jobs("box")
        self.assertTrue(fx.jobs_in_box(self.f.ctx()))
        self.set_jobs("host")
        self.assertFalse(fx.jobs_in_box(self.f.ctx()))

    def test_a_job_command_runs_here_without_a_box_or_a_vm(self):
        with mock.patch.dict(os.environ, {"STUB_LIMACTL": "none"}):  # no VM on this machine: nothing asks for one
            code, res = self.fx("setup", "T-1", "--force")
            self.assertEqual(code, 0, res)
            self.assertNotEqual(res.get("next"), "ask-no-sandbox")
            out_ = os.path.join(self.tmp, "ran-here")
            code, text = self.raw("run", "--job", "T-1", "--", "sh", "-c", "echo hello host > %s" % out_)
        self.assertEqual(code, 0, text)
        self.assertEqual(slurp(out_).strip(), "hello host")  # written by a process of this machine
        self.assertEqual(self.f.calls("box"), [])
        self.assertEqual(self.f.calls("boxvm"), [])
        self.assertEqual(fx.job_box_records(self.f.ctx(), "T-1"), [])
        self.assertIsNone(fx.job_box_of(self.f.ctx(), self.f.job()))

    def test_the_gate_runs_here(self):
        self.fx("setup", "T-1", "--force")
        self.f.commit({"app.py": "x = 1\n"})
        code, res = self.gate()
        self.assertEqual(self.f.calls("box"), [])
        self.assertIn("checks-ran", "".join(slurp(p) for p in self.round_logs()))

    def round_logs(self):
        d = os.path.join(self.f.jd, "round-1")
        return [os.path.join(d, n) for n in os.listdir(d) if n.endswith((".log", ".md"))]

    def test_no_isolation_note_and_nothing_to_waive(self):
        ctx = self.f.ctx()
        write(fx.box_state_path(ctx, "T-1", ".host.json"), json.dumps({"reason": "older waiver", "why": "x"}))
        self.assertEqual(fx.job_isolation_notes(ctx, self.f.job()), [])
        code, res = self.fx("sandbox", "host", "--job", "T-1", "--reason", "x", "--confirm", "x")
        self.assertEqual(code, 0, res)
        self.assertIn("nothing to waive", res["note"])
        code, res = self.fx("sandbox", "box", "--job", "T-1", "--recreate")
        self.assertEqual(code, 3, res)
        self.assertIn("run on this machine", res["error"])

    def test_a_waiting_job_touches_no_vm(self):
        self.fx("setup", "T-1", "--force")
        code, res = self.fx("stage", "T-1", "needs-info")
        self.assertEqual(code, 0, res)
        self.assertEqual(self.f.calls("limactl"), [])

    def test_sandbox_status_says_where_jobs_run(self):
        with mock.patch.dict(os.environ, {"STUB_LIMACTL": "none"}):
            code, res = self.fx("sandbox", "status")
        self.assertEqual(res["jobs"], "host")
        self.assertEqual(res["next"], "go on")
        self.assertIn("on this machine", res["jobs_note"])
        self.assertIn("full ZAP scan", res["jobs_note"])
        self.set_jobs("box")
        with mock.patch.dict(os.environ, {"STUB_LIMACTL": "none"}):
            code, res = self.fx("sandbox", "status")
        self.assertEqual((res["jobs"], res["next"]), ("box", "fx sandbox install"))
        self.assertIn("in boxes", res["jobs_note"])

    def test_doctor_says_where_jobs_run(self):
        code, res = self.fx("doctor")
        row = next(c for c in res["checks"] if c["check"] == "where this factory runs jobs")
        self.assertIn("on this machine", row["detail"])
        self.assertIn("full ZAP scan", row["detail"])


class SwitchFromBoxTest(HostJobCase):
    """A job that got a box before its factory ran jobs on this machine: the box goes, and the job goes on here."""
    cfg = {"setup": "echo setup-ran", "sandbox": {"jobs": "box"}}

    def setUp(self):
        super().setUp()
        code, res = self.fx("setup", "T-1", "--force")
        self.assertEqual(code, 0, res)
        self.assertEqual(len(fx.job_box_records(self.f.ctx(), "T-1")), 1)
        self.name = fx.job_box_records(self.f.ctx(), "T-1")[0][1]["name"]
        self.set_jobs("host")

    def destroyed(self):
        return [c for c in self.f.calls("boxvm") if c["what"] == "destroy" and c["name"] == self.name]

    def test_the_next_step_removes_the_box_and_says_to_set_up_here(self):
        code, res = self.fx("run", "--job", "T-1", "--", "true")
        self.assertEqual((code, res.get("next")), (3, "setup"), res)
        self.assertIn("setup T-1", res["command"])
        self.assertTrue(self.destroyed())
        self.assertEqual(fx.job_box_records(self.f.ctx(), "T-1"), [])
        job = json.loads(slurp(os.path.join(self.f.jd, "job.json")))
        self.assertFalse(any(e.get("setup_done") for e in job["repos"].values()))
        boxed = len(self.f.calls("box"))
        code, res = self.fx("setup", "T-1")  # no --force needed: the setup runs again, here
        self.assertEqual(code, 0, res)
        self.assertNotIn("skipped", res)
        self.assertEqual(len(self.f.calls("box")), boxed)  # not in a box
        out_ = os.path.join(self.tmp, "ran-here")
        code, text = self.raw("run", "--job", "T-1", "--", "sh", "-c", "echo here > %s" % out_)
        self.assertEqual(code, 0, text)
        self.assertEqual(slurp(out_).strip(), "here")

    def test_fx_setup_first_switches_by_itself(self):
        code, res = self.fx("setup", "T-1")
        self.assertEqual(code, 0, res)
        self.assertNotIn("skipped", res)
        self.assertTrue(self.destroyed())
        self.assertEqual(fx.job_box_records(self.f.ctx(), "T-1"), [])
        job = json.loads(slurp(os.path.join(self.f.jd, "job.json")))
        self.assertTrue(all(e.get("setup_done") for e in job["repos"].values()))


class JobsInBoxOptInTest(HostJobCase):
    cfg = {"setup": "echo setup-ran", "sandbox": {"jobs": "box"}}

    def test_a_job_command_still_runs_in_its_box(self):
        code, res = self.fx("setup", "T-1", "--force")
        self.assertEqual(code, 0, res)
        code, text = self.raw("run", "--job", "T-1", "--", "echo", "hello box")
        self.assertEqual(code, 0, text)
        self.assertTrue([c for c in self.f.calls("box") if c["cmd"] == "echo 'hello box'"], self.f.calls("box"))
        self.assertEqual(len(fx.job_box_records(self.f.ctx(), "T-1")), 1)

    def test_no_sandbox_still_stops_the_job_and_the_waiver_still_shows(self):
        with mock.patch.dict(os.environ, {"STUB_LIMACTL": "none"}):
            code, res = self.fx("setup", "T-1", "--force")
            self.assertEqual((code, res.get("next")), (3, "ask-no-sandbox"), res)
            code, r = self.fx("sandbox", "host", "--job", "T-1", "--reason", "no VM here", "--confirm", res["waive"])
            self.assertEqual(code, 0, r)
        notes = fx.job_isolation_notes(self.f.ctx(), self.f.job())
        self.assertTrue(any("no VM here" in n for n in notes), notes)


class ReviewOnHostTest(SandboxCase):
    jobs = None  # the default

    def test_the_review_runs_here_with_no_vm_and_no_waiver(self):
        with mock.patch.dict(os.environ, {"STUB_LIMACTL": "none"}):
            rid, res = self.up()
        job = self.job()
        self.assertIsNone(job["sandbox"].get("box"))
        self.assertFalse(job.get("on_host"))
        self.assertFalse([x for x in job.get("not_checked") or [] if "isolation" in x.lower()], job.get("not_checked"))
        self.assertEqual(self.f.calls("box"), [])
        code, res = self.call(rid, "normal")
        self.assertEqual(code, 0, res)

    def test_an_app_that_does_not_start_offers_no_run_here_instead(self):
        rid, _ = self.scanned()
        self.set_app(up="false", health="/health")
        with mock.patch.dict(os.environ, {"STUB_LIMACTL": "none"}):
            code, res = self.review("sandbox", rid)
        self.assertEqual((code, res.get("next")), (3, "ask-no-sandbox"), res)
        self.assertNotIn("or_on_host", res)
        self.assertIn("--skip", res["then"])


if __name__ == "__main__":
    unittest.main()
